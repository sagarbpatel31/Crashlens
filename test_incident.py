"""Synthetic incident fixtures and analyzer/CLI tests; not Docker measurements."""
import copy
import hashlib
import io
import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from pydantic import ValidationError

from crashlens import IncidentBundle, Verdict, analyze
from crashlens.__main__ import load_bundle
from crashlens.timebase import epoch_ns
from crashlens.workload import EXPECTED_OUTPUT

ROOT = Path(__file__).resolve().parent
PROTOCOL = "96x1MiB-byte-index-v1"
START = "2026-12-14T20:00:00.000000000Z"
EXPIRY = "2026-12-14T12:00:02.000000001-08:00"
FINISH = "2026-12-14T20:00:02.000000003Z"
ACK = "2026-12-14T20:00:03Z"


def synthetic(exit_code=137, oom=None):
    return {"version": 1, "run_id": "synthetic-run", "container_id": "synthetic-container",
            "image": "synthetic-image", "input": PROTOCOL, "memory_mb": 48, "deadline_s": 2,
            "scenario": "synthetic-test-only", "runtime": {"ExitCode": exit_code, "OOMKilled": oom,
            "StartedAt": START, "FinishedAt": FINISH}, "worker": [
                {"kind": "warning", "at": START, "message": "storage timeout, retry succeeded"}]}


def synthetic_deadline(oom=False):
    bundle = synthetic(oom=oom)
    bundle.update(supervisor=[{"kind": "deadline_expired", "at": EXPIRY},
                              {"kind": "stop_acknowledged", "at": ACK}],
                  signals=[{"signal": "9", "time_ns": epoch_ns(EXPIRY) + 1}])
    return bundle


def synthetic_healthy():
    bundle = synthetic(exit_code=0, oom=False)
    expected = EXPECTED_OUTPUT[PROTOCOL]
    bundle["worker"].append({"kind": "complete", "at": FINISH, "records": expected.records,
                             "checksum": expected.checksum})
    return bundle


def investigate(raw):
    return analyze(IncidentBundle.model_validate(raw))


class EngineTests(unittest.TestCase):
    def test_all_verdicts(self):
        for bundle, verdict in ((synthetic(oom=True), Verdict.OOM),
                                (synthetic_deadline(), Verdict.DEADLINE),
                                (synthetic_deadline(True), Verdict.CONFLICTING),
                                (synthetic(), Verdict.INSUFFICIENT),
                                (synthetic_healthy(), Verdict.HEALTHY)):
            with self.subTest(verdict=verdict):
                result = investigate(bundle)
                self.assertIs(result.verdict, verdict)
                self.assertTrue(result.next_check)
                self.assertNotIn("warning", [c.observation for c in result.citations])

    def test_removing_decisive_streams_independently_or_together(self):
        original = synthetic_deadline()
        for removed in (("supervisor",), ("signals",), ("supervisor", "signals")):
            reduced = copy.deepcopy(original)
            for key in removed:
                del reduced[key]
            with self.subTest(removed=removed):
                self.assertIs(investigate(reduced).verdict, Verdict.INSUFFICIENT)
        self.assertIs(investigate(original).verdict, Verdict.DEADLINE)

    def test_each_deadline_link_required(self):
        for i in (0, 1):
            bundle = synthetic_deadline()
            del bundle["supervisor"][i]
            self.assertIs(investigate(bundle).verdict, Verdict.INSUFFICIENT)
        for signal in (15, None):
            bundle = synthetic_deadline()
            bundle["signals"][0]["signal"] = signal
            self.assertIs(investigate(bundle).verdict, Verdict.INSUFFICIENT)
        bundle = synthetic_deadline()
        bundle["runtime"]["ExitCode"] = 143
        self.assertIs(investigate(bundle).verdict, Verdict.INSUFFICIENT)

    def test_missing_oom_value_is_not_assumed_false(self):
        bundle = synthetic_deadline(None)
        result = investigate(bundle)
        self.assertIs(result.verdict, Verdict.DEADLINE)
        self.assertNotIn("/runtime/OOMKilled", [c.pointer for c in result.citations])
        self.assertIn("/runtime/OOMKilled", [c.pointer for c in result.limitations])

    def test_oom_with_unexplained_kill_abstains(self):
        bundle = synthetic_deadline(True)
        del bundle["supervisor"]
        self.assertIs(investigate(bundle).verdict, Verdict.INSUFFICIENT)

    def test_oom_requires_exit_137(self):
        self.assertIs(investigate(synthetic(oom=True, exit_code=1)).verdict, Verdict.INSUFFICIENT)
        self.assertIs(investigate(synthetic(oom=True, exit_code=0)).verdict, Verdict.CONFLICTING)

    def test_decisive_oom_does_not_need_a_window(self):
        bundle = synthetic(oom=True)
        del bundle["runtime"]["StartedAt"]
        del bundle["runtime"]["FinishedAt"]
        result = investigate(bundle)
        self.assertIs(result.verdict, Verdict.OOM)
        self.assertTrue(any(c.pointer == "/runtime" for c in result.limitations))

    def test_oom_and_deadline_request_are_never_silently_ranked(self):
        bundle = synthetic(oom=True)
        bundle["supervisor"] = [{"kind": "deadline_expired", "at": EXPIRY}]
        self.assertIs(investigate(bundle).verdict, Verdict.CONFLICTING)
        bundle["supervisor"] = [{"kind": "stop_acknowledged", "at": ACK}]
        self.assertIs(investigate(bundle).verdict, Verdict.INSUFFICIENT)
        bundle["supervisor"] = []

    def test_success_with_any_stop_evidence_conflicts(self):
        for source, row in (("signals", {"signal": "9", "time_ns": epoch_ns(EXPIRY)}),
                            ("supervisor", {"kind": "deadline_expired", "at": EXPIRY}),
                            ("supervisor", {"kind": "stop_acknowledged", "at": ACK})):
            bundle = synthetic_healthy()
            bundle.setdefault(source, []).append(row)
            with self.subTest(source=source, kind=row.get("kind", "signal")):
                self.assertIs(investigate(bundle).verdict, Verdict.CONFLICTING)

    def test_clock_boundaries_at_nanosecond_precision(self):
        for ns, verdict in ((epoch_ns(EXPIRY) - 1, Verdict.INSUFFICIENT),
                            (epoch_ns(EXPIRY), Verdict.DEADLINE),
                            (epoch_ns(FINISH) - 1, Verdict.DEADLINE),
                            (epoch_ns(FINISH), Verdict.INSUFFICIENT)):
            bundle = synthetic_deadline()
            bundle["signals"][0].update(time_ns=ns, signal=9)
            with self.subTest(ns=ns):
                self.assertIs(investigate(bundle).verdict, verdict)

    def test_clock_disagreement_is_not_sorted_into_a_cause(self):
        for section, key, value in (("runtime", "FinishedAt", START),
                                    ("supervisor", "at", START)):
            bundle = synthetic_deadline()
            target = bundle[section] if section == "runtime" else bundle[section][1]
            target[key] = value
            result = investigate(bundle)
            self.assertIs(result.verdict, Verdict.INSUFFICIENT)
            self.assertTrue(result.limitations)

    def test_measured_host_daemon_skew_pattern_abstains(self):
        bundle = synthetic_deadline()
        bundle["signals"][0]["time_ns"] = epoch_ns(FINISH) - 1
        bundle["supervisor"][0]["at"] = "2026-12-14T20:00:02.001003000Z"
        result = investigate(bundle)
        self.assertIs(result.verdict, Verdict.INSUFFICIENT)
        self.assertIn("clock skew", result.reason)
        self.assertTrue(result.limitations)

    def test_duplicates_are_not_arbitrarily_paired(self):
        bundle = synthetic_deadline()
        bundle["signals"].append(copy.deepcopy(bundle["signals"][0]))
        self.assertIn("unambiguously", investigate(bundle).reason)

    def test_missing_runtime_or_exit_abstains(self):
        for field in ("runtime", "StartedAt", "FinishedAt", "ExitCode"):
            bundle = synthetic_deadline()
            del (bundle if field == "runtime" else bundle["runtime"])[field]
            self.assertIs(investigate(bundle).verdict, Verdict.INSUFFICIENT)

    def test_healthy_requires_correct_count_checksum_and_input(self):
        for field, value in (("records", 95), ("checksum", "0" * 64)):
            bundle = synthetic_healthy()
            bundle["worker"][-1][field] = value
            self.assertIs(investigate(bundle).verdict, Verdict.INSUFFICIENT)
        bundle = synthetic_healthy()
        bundle["input"] = "unregistered"
        self.assertIs(investigate(bundle).verdict, Verdict.INSUFFICIENT)
        self.assertIs(investigate(synthetic(exit_code=0)).verdict, Verdict.INSUFFICIENT)
        bundle = synthetic_healthy()
        del bundle["runtime"]["StartedAt"]
        del bundle["runtime"]["FinishedAt"]
        self.assertIs(investigate(bundle).verdict, Verdict.HEALTHY)

    def test_worker_time_outside_window_is_a_limitation_not_a_cause(self):
        bundle = synthetic_healthy()
        bundle["worker"][-1]["at"] = FINISH
        result = investigate(bundle)
        self.assertIs(result.verdict, Verdict.HEALTHY)
        self.assertTrue(any(c.pointer == "/worker/1/at" for c in result.limitations))

    def test_conflicting_completions(self):
        bundle = synthetic_healthy()
        bundle["worker"].append({**bundle["worker"][-1], "checksum": "0" * 64})
        self.assertIs(investigate(bundle).verdict, Verdict.CONFLICTING)

    def test_expected_output_matches_independent_digest(self):
        digest = hashlib.sha256()
        for i in range(96):
            digest.update(bytes([i]) * (1 << 20))
        self.assertEqual(digest.hexdigest(), EXPECTED_OUTPUT[PROTOCOL].checksum)

    def test_warning_settings_and_label_are_not_used(self):
        bundle = synthetic(oom=True)
        original = investigate(bundle)
        bundle.update(scenario="healthy", memory_mb=8192, deadline_s=0.1, image="other")
        bundle["worker"][0]["message"] = "It was a deadline!"
        self.assertEqual(investigate(bundle), original)

    def test_citations_resolve_and_timeline_keeps_original_indices(self):
        bundle = synthetic_deadline()
        bundle["supervisor"].reverse()
        bundle["collection_issues"] = [{"source": "worker", "code": "unavailable"}]
        pristine = copy.deepcopy(bundle)
        result = investigate(bundle)
        self.assertEqual(bundle, pristine)
        self.assertEqual(result, investigate(bundle))
        self.assertEqual([e.kind for e in result.timeline],
                         ["started", "warning", "deadline_expired", "signal_9", "finished", "stop_acknowledged"])
        self.assertEqual(result.timeline[2].pointer, "/supervisor/1/at")
        self.assertEqual(result.timeline[3].at, "2026-12-14T20:00:02.000000002Z")
        self.assertEqual(result.timeline[2].clock, "supervisor_host")
        for cited in result.citations + result.timeline + result.limitations:
            node = bundle
            for part in cited.pointer.split("/")[1:]:
                node = node[int(part)] if isinstance(node, list) else node[part]
            self.assertIsNotNone(node)


class SchemaTests(unittest.TestCase):
    def test_wrong_types_do_not_coerce(self):
        for field, value in (("ExitCode", "137"), ("ExitCode", True), ("OOMKilled", 1),
                             ("ExitCode", -1), ("StartedAt", "2026-12-14T20:00:00"),
                             ("StartedAt", "2026-02-31T20:00:00Z")):
            bundle = synthetic_deadline()
            bundle["runtime"][field] = value
            with self.subTest(field=field, value=value), self.assertRaises(ValidationError):
                investigate(bundle)

    def test_version_and_unknown_field_validation(self):
        for updated in ({"version": 2}, {"version": True}, {"surprise": True}, {"signals": None}):
            with self.subTest(updated=updated), self.assertRaises(ValidationError):
                investigate({**synthetic_deadline(), **updated})

    def test_mixed_executions_rejected_in_every_stream(self):
        for source in ("runtime", "worker", "signals", "supervisor", "collection_issues"):
            for field in ("run_id", "container_id"):
                bundle = synthetic_deadline()
                bundle["collection_issues"] = [{"source": "worker", "code": "unavailable"}]
                record = bundle[source] if source == "runtime" else bundle[source][0]
                record[field] = bundle[field]
                self.assertIs(investigate(bundle).verdict, Verdict.DEADLINE)
                record[field] = "other"
                with self.subTest(source=source, field=field), self.assertRaisesRegex(ValidationError, "mixed execution"):
                    investigate(bundle)

    def test_bad_event_payloads_rejected(self):
        for source, field, value in (("signals", "time_ns", "100"), ("signals", "signal", True),
                                     ("signals", "time_ns", 10**40), ("supervisor", "kind", "guessed"),
                                     ("worker", "kind", "unrecognized")):
            bundle = synthetic_deadline()
            bundle[source][0][field] = value
            with self.subTest(source=source, field=field), self.assertRaises(ValidationError):
                investigate(bundle)

    def test_json_duplicate_keys_nonfinite_and_size_limits(self):
        for data in (b'{"runtime": {"ExitCode": 0, "ExitCode": 137}}', b'{"x": NaN}', b'\xff'):
            with self.subTest(data=data), self.assertRaises(ValueError):
                load_bundle(io.BytesIO(data))
        with patch("crashlens.__main__.MAX_BUNDLE_BYTES", 3), self.assertRaisesRegex(ValueError, "limit"):
            load_bundle(io.BytesIO(b"1234"))


class CommandTests(unittest.TestCase):
    def cli(self, path, data=None):
        return subprocess.run([sys.executable, "-m", "crashlens", str(path)], cwd=ROOT,
                              input=data, capture_output=True, text=True, timeout=10)

    def test_filenames_do_not_change_verdict_and_capture_is_immutable(self):
        payload = json.dumps(synthetic_deadline())
        with tempfile.TemporaryDirectory() as directory:
            outputs = []
            for filename in ("memory.json", "control.json", "deadline.json"):
                path = Path(directory) / filename
                path.write_text(payload, encoding="utf-8")
                proc = self.cli(path)
                self.assertEqual(proc.returncode, 0, proc.stderr)
                self.assertEqual(path.read_bytes(), payload.encode())
                outputs.append(json.loads(proc.stdout))
            self.assertEqual(outputs[0], outputs[1])
            self.assertEqual(outputs[0], outputs[2])
            self.assertEqual(outputs[0]["verdict"], "deadline")

    def test_stdin_reports_insufficient_with_successful_cli_exit(self):
        proc = self.cli("-", json.dumps(synthetic()))
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertEqual(json.loads(proc.stdout)["verdict"], "insufficient_evidence")

    def test_cli_returns_error_without_report_for_invalid_inputs(self):
        for data in ("{", "{}", '{"version":1,"version":1}'):
            proc = self.cli("-", data)
            self.assertEqual(proc.returncode, 2)
            self.assertEqual(proc.stdout, "")
            self.assertTrue(proc.stderr.startswith("crashlens:"))
