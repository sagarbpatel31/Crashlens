"""Opt-in real Docker calibration. Never substitutes synthetic results."""
import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent


@unittest.skipUnless(os.getenv("CRASHLENS_DOCKER_TEST") == "1", "set CRASHLENS_DOCKER_TEST=1 to run Docker")
class DockerIntegrationTests(unittest.TestCase):
    def test_capture_calibrate_and_analyze(self):
        try:
            info = json.loads(subprocess.check_output(["docker", "info", "--format", "{{json .}}"],
                                                     stderr=subprocess.STDOUT, timeout=20))
        except (OSError, subprocess.SubprocessError):
            self.skipTest("Docker engine unavailable")
        if info.get("OSType") != "linux" or not all(info.get(key) is True for key in ("MemoryLimit", "SwapLimit")):
            self.skipTest("Linux Docker memory and swap controls required")
        run_root = ROOT / "runs"
        run_root.mkdir(exist_ok=True)
        temp = Path(tempfile.mkdtemp(prefix="docker-integration-", dir=run_root))
        keep = True
        try:
            shutil.copytree(ROOT / "worker", temp / "worker", ignore=shutil.ignore_patterns("__pycache__"))
            capture = subprocess.run([sys.executable, str(ROOT / "lab.py")], cwd=temp,
                                     capture_output=True, text=True, timeout=850)
            self.assertEqual(capture.returncode, 0, capture.stdout + capture.stderr)
            run = temp / capture.stdout.splitlines()[0]
            calibration = subprocess.run([sys.executable, str(ROOT / "verify.py"), str(run)],
                                         cwd=ROOT, capture_output=True, text=True, timeout=10)
            checks = calibration.stdout.splitlines()
            # A live CHECK is valid calibration evidence, not a test failure. Only the
            # deadline check may abstain, and only for the documented clock-skew case.
            deadline_check = [line for line in checks if line.endswith(" deadline attribution")]
            self.assertEqual(len(deadline_check), 1, calibration.stdout + calibration.stderr)
            self.assertTrue(all(line.startswith("PASS") for line in checks if not line.endswith(" deadline attribution")),
                            calibration.stdout + calibration.stderr)
            self.assertIn(deadline_check[0], ("PASS deadline attribution", "CHECK deadline attribution"),
                          calibration.stdout + calibration.stderr)
            reports = {}
            for name in ("control", "memory", "deadline", "retry"):
                path = run / f"{name}.json"
                report = subprocess.check_output([sys.executable, "-m", "crashlens", str(path)],
                                                 cwd=ROOT, text=True, timeout=10)
                reports[name] = json.loads(report)
            self.assertEqual(reports["control"]["verdict"], "healthy", reports["control"])
            self.assertEqual(reports["memory"]["verdict"], "oom", reports["memory"])
            self.assertEqual(reports["retry"]["verdict"], "healthy", reports["retry"])
            memory_bundle = json.loads((run / "memory.json").read_text())
            self.assertTrue(memory_bundle["provenance"]["capture_sha256"])
            if memory_bundle["oom_events"]:
                self.assertIn("/oom_events/0",
                              [citation["pointer"] for citation in reports["memory"]["citations"]])
            if deadline_check[0].startswith("PASS"):
                self.assertEqual(reports["deadline"]["verdict"], "deadline", reports["deadline"])
            else:
                self.assertEqual(reports["deadline"]["verdict"], "insufficient_evidence", reports["deadline"])
                self.assertIn("clock skew", reports["deadline"]["reason"])
                self.assertTrue(reports["deadline"]["limitations"])
            self.assertEqual(calibration.returncode, 0 if deadline_check[0].startswith("PASS") else 1)
            keep = False
        finally:
            if keep:
                print(f"\nPreserved failed integration capture: {temp}", file=sys.stderr)
            else:
                shutil.rmtree(temp)
