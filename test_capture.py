"""Mocked Docker command transcripts integrating collector and analyzer."""
import contextlib
import io
import json
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import lab
import verify
from crashlens import IncidentBundle, Verdict, analyze
from crashlens.provenance import bundle_sha256
from crashlens.timebase import epoch_ns
from test_incident import (FINISH, START, synthetic, synthetic_deadline, synthetic_healthy)


class CaptureIntegrationTests(unittest.TestCase):
    def test_partial_capture_keeps_valid_rows_and_flags_failed_events(self):
        state = {"StartedAt": START, "FinishedAt": FINISH, "ExitCode": 137, "OOMKilled": True}

        def docker(*args, **kwargs):
            if args[0] == "events":
                raise subprocess.TimeoutExpired(args, 20)
            if args[0] == "logs":
                return f'{START} {{"kind":"warning","message":"warning"}}\nmalformed row'
            return "mock-container" if args[0] == "create" else ""

        with patch("lab.docker", side_effect=docker) as cli, patch(
            "lab.inspect", side_effect=[dict(Memory=48 << 20, MemorySwap=48 << 20), False, state]
        ):
            capture = lab.capture("synthetic-image", 48, 15)
        self.assertEqual(cli.call_args.args, ("rm", "-f", "mock-container"))
        self.assertEqual(len(capture["worker"]), 1)
        self.assertEqual(capture["worker"][0]["run_id"], capture["run_id"])
        self.assertEqual(capture["worker"][0]["container_id"], capture["container_id"])
        self.assertEqual([(issue["source"], issue["code"]) for issue in capture["collection_issues"]],
                         [("signals", "unavailable"), ("oom_events", "unavailable"), ("worker", "malformed")])
        report = analyze(IncidentBundle.model_validate(capture))
        self.assertIs(report.verdict, Verdict.OOM)
        self.assertEqual(len(report.limitations), 3)

    def test_failed_kill_never_fabricates_acknowledgement(self):
        state = {"StartedAt": START, "FinishedAt": FINISH, "ExitCode": 137, "OOMKilled": False}

        def docker(*args, **kwargs):
            if args[0] == "kill":
                raise subprocess.CalledProcessError(1, args)
            if args[0] == "events":
                return json.dumps({"Actor": {"ID": "other-container", "Attributes": {"signal": "9"}},
                                   "timeNano": 1})
            return "mock-container" if args[0] == "create" else ""

        with patch("lab.docker", side_effect=docker), patch("lab.inspect", side_effect=[
            dict(Memory=192 << 20, MemorySwap=192 << 20), True, state
        ]), patch("lab.time.monotonic", side_effect=[0, 2]):
            capture = lab.capture("synthetic-image", 192, 2)
        self.assertEqual([row["kind"] for row in capture["supervisor"]], ["deadline_expired"])
        self.assertEqual(capture["signals"], [])
        self.assertEqual([(issue["source"], issue["code"]) for issue in capture["collection_issues"]],
                         [("supervisor", "stop_unconfirmed"), ("signals", "malformed"), ("oom_events", "malformed")])
        self.assertIs(analyze(IncidentBundle.model_validate(capture)).verdict, Verdict.INSUFFICIENT)

    def test_clock_probes_oom_events_and_provenance_are_captured(self):
        state = {"StartedAt": START, "FinishedAt": FINISH, "ExitCode": 137, "OOMKilled": True}
        oom = {"Actor": {"ID": "mock-container", "Attributes": {}}, "Action": "oom",
               "timeNano": epoch_ns(START) + 1_000_000}
        def probes(scope, phase, endpoint):
            return {**scope, "phase": phase, "host_before_ns": 100 if phase == "before_start" else 300,
                    "daemon_time_ns": 50 if phase == "before_start" else 250,
                    "host_after_ns": 200 if phase == "before_start" else 400}
        environment = {"engine_version": "test", "ostype": "linux", "architecture": "test",
                       "cgroup_version": "2", "memory_limit": True, "swap_limit": True,
                       "cpus": 2, "memory_bytes": 1 << 30}

        def docker(*args, **kwargs):
            if args[0] == "events":
                return json.dumps(oom) if "event=oom" in args else ""
            if args[0] == "logs":
                return f'{START} {{"kind":"warning","message":"warning"}}'
            return "mock-container" if args[0] == "create" else ""

        with patch("lab.docker", side_effect=docker), patch("lab.inspect", side_effect=[
            dict(Memory=192 << 20, MemorySwap=192 << 20), False, state
        ]), patch("lab.measure_clock_probe", side_effect=probes) as probe:
            capture = lab.capture("sha256:" + "a" * 64, 192, 15, environment=environment,
                                  endpoint="unix:///mock.sock", image_id="sha256:" + "a" * 64)
        self.assertEqual(probe.call_count, 2)
        self.assertEqual([p["phase"] for p in capture["clock_probes"]], ["before_start", "after_finish"])
        self.assertEqual(len(capture["oom_events"]), 1)
        self.assertEqual(capture["oom_events"][0]["action"], "oom")
        model = IncidentBundle.model_validate(capture)
        self.assertEqual(model.provenance.capture_sha256, bundle_sha256(model))
        report = analyze(model)
        self.assertIs(report.verdict, Verdict.OOM)
        self.assertIn("/oom_events/0", [c.pointer for c in report.citations])

    def test_calibration_uses_clock_bounds_for_inverted_host_timestamps(self):
        bundle = synthetic_deadline()
        bundle["signals"][0]["time_ns"] = epoch_ns(FINISH) - 2_000_000
        bundle["supervisor"][0]["at"] = "2026-12-14T20:00:02.001600000Z"
        bundle["supervisor"][1]["at"] = "2026-12-14T20:00:02.021600000Z"
        before = epoch_ns(START) - 10_000_000
        bundle["clock_probes"] = [
            {"phase": "before_start", "host_before_ns": before,
             "daemon_time_ns": before + 2_000_000 - 17_000_000, "host_after_ns": before + 4_000_000},
        ]
        self.assertTrue(verify.ordered_stop(bundle))

    def test_environment_extraction_rejects_incomplete_info(self):
        self.assertIsNone(lab.environment_from_info({"ServerVersion": "x"}))
        env = lab.environment_from_info({"ServerVersion": "x", "OSType": "linux", "Architecture": "test",
                                         "CgroupVersion": "2", "MemoryLimit": True, "SwapLimit": True,
                                         "NCPU": 2, "MemTotal": 1 << 30})
        self.assertEqual(env["engine_version"], "x")
        self.assertEqual(env["cpus"], 2)

    def test_verifier_checks_expected_output_not_just_matching_checksums(self):
        control, memory, deadline, retry = synthetic_healthy(), synthetic(oom=True), synthetic_deadline(), synthetic_healthy()
        with tempfile.TemporaryDirectory() as directory, contextlib.redirect_stdout(io.StringIO()):
            path = Path(directory)
            bundles = dict(control=control, memory=memory, deadline=deadline, retry=retry)
            for name, bundle in bundles.items():
                bundle.update(run_id=f"synthetic-{name}", container_id=f"synthetic-container-{name}",
                              memory_mb=48 if name == "memory" else 192,
                              deadline_s=2 if name == "deadline" else 15)

            def write():
                for name, bundle in bundles.items():
                    (path / f"{name}.json").write_text(json.dumps(bundle), encoding="utf-8")

            write()
            self.assertTrue(verify.verify(path))
            for bundle in (control, retry):
                bundle["worker"][-1]["checksum"] = "0" * 64
            write()
            self.assertFalse(verify.verify(path))
