"""Deterministic execution comparison tests."""
import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from crashlens import CompareReport, IncidentBundle, compare_bundles
from test_incident import synthetic, synthetic_deadline, synthetic_healthy

ROOT = Path(__file__).resolve().parent


def bundle(raw):
    return IncidentBundle.model_validate(raw)


class CompareTests(unittest.TestCase):
    def test_oom_and_deadline_share_exit_and_warning_but_differ_in_evidence(self):
        oom = synthetic(oom=True)
        oom["oom_events"] = [{"time_ns": 1797278401000000000}]
        result = compare_bundles(bundle(oom), bundle(synthetic_deadline()))
        self.assertFalse(result.same_verdict)
        self.assertTrue(result.same_exit_code)
        self.assertTrue(result.same_warning)
        self.assertIn("Both executions exited 137 with the same worker warning", result.summary)
        self.assertIn("left is oom and right is deadline", result.summary)
        fields = {item.field: item for item in result.differences}
        self.assertIn("verdict", fields)
        self.assertIn("oom_killed", fields)
        self.assertEqual(fields["oom_killed"].left, "true")
        self.assertEqual(fields["oom_killed"].right, "false")
        self.assertEqual(fields["signal_count"].left, "0")
        self.assertEqual(fields["signal_count"].right, "1")
        self.assertEqual(fields["oom_event_count"].left, "1")
        self.assertEqual(fields["supervisor_kinds"].right, "deadline_expired, stop_acknowledged")
        self.assertNotEqual(result.left.bundle_sha256, result.right.bundle_sha256)

    def test_healthy_comparison_has_no_differences(self):
        result = compare_bundles(bundle(synthetic_healthy()), bundle(synthetic_healthy()))
        self.assertTrue(result.same_verdict)
        self.assertTrue(result.same_warning)
        self.assertEqual(result.differences, [])
        self.assertEqual(result.summary, "Both executions classify as healthy.")

    def test_cli_compare(self):
        with tempfile.TemporaryDirectory() as directory:
            left = Path(directory) / "left.json"
            right = Path(directory) / "right.json"
            left.write_text(json.dumps(synthetic(oom=True)), encoding="utf-8")
            right.write_text(json.dumps(synthetic_deadline()), encoding="utf-8")
            proc = subprocess.run([sys.executable, "-m", "crashlens", str(left), "--compare-with", str(right)],
                                  cwd=ROOT, capture_output=True, text=True, timeout=15)
            self.assertEqual(proc.returncode, 0, proc.stderr)
            report = CompareReport.model_validate_json(proc.stdout)
            self.assertEqual(report.left.verdict.value, "oom")
            self.assertEqual(report.right.verdict.value, "deadline")
            bad = subprocess.run([sys.executable, "-m", "crashlens", str(left), "--without", "/signals/0",
                                  "--compare-with", str(right)], cwd=ROOT, capture_output=True, text=True, timeout=15)
            self.assertEqual(bad.returncode, 2)
