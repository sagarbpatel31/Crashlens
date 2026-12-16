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
                         [("signals", "unavailable"), ("worker", "malformed")])
        report = analyze(IncidentBundle.model_validate(capture))
        self.assertIs(report.verdict, Verdict.OOM)
        self.assertEqual(len(report.limitations), 2)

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
                         [("supervisor", "stop_unconfirmed"), ("signals", "malformed")])
        self.assertIs(analyze(IncidentBundle.model_validate(capture)).verdict, Verdict.INSUFFICIENT)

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
