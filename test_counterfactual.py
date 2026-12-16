"""Counterfactual evidence-removal tests on labeled synthetic captures."""
import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from crashlens import (CounterfactualReport, EvidenceRemovalError, IncidentBundle, Verdict,
                       evaluate_counterfactual, remove_evidence)
from crashlens.provenance import bundle_sha256
from crashlens.timebase import epoch_ns
from test_incident import START, synthetic, synthetic_deadline, synthetic_healthy

ROOT = Path(__file__).resolve().parent


def bundle(raw):
    return IncidentBundle.model_validate(raw)


class CounterfactualTests(unittest.TestCase):
    def test_removing_deadline_evidence_changes_the_verdict_without_mutating_source(self):
        original = bundle(synthetic_deadline())
        pristine = original.model_dump()
        result = evaluate_counterfactual(original, ["/signals/0"])
        self.assertIsInstance(result, CounterfactualReport)
        self.assertIs(result.original_verdict, Verdict.DEADLINE)
        self.assertIs(result.counterfactual_verdict, Verdict.INSUFFICIENT)
        self.assertTrue(result.verdict_changed)
        self.assertIn("deadline to insufficient_evidence", result.summary)
        self.assertEqual(original.model_dump(), pristine)
        self.assertNotEqual(result.source_sha256, result.counterfactual_sha256)
        self.assertEqual(result.source_sha256, bundle_sha256(original))

    def test_counterfactual_changes_each_decisive_signal(self):
        cases = [
            (synthetic_deadline(), "/supervisor/0"),
            (synthetic_deadline(), "/supervisor/1"),
            (synthetic(oom=True), "/runtime/OOMKilled"),
            (synthetic_healthy(), "/worker/1"),
            (synthetic_healthy(), "/input"),
        ]
        for raw, pointer in cases:
            with self.subTest(pointer=pointer):
                result = evaluate_counterfactual(bundle(raw), [pointer])
                self.assertTrue(result.verdict_changed)
                self.assertIs(result.counterfactual_verdict, Verdict.INSUFFICIENT)

    def test_removing_the_only_oom_event_changes_event_based_oom(self):
        raw = synthetic(oom=None)
        raw["oom_events"] = [{"time_ns": epoch_ns(START) + 100}]
        self.assertIs(evaluate_counterfactual(bundle(raw), []).counterfactual_verdict, Verdict.OOM)
        result = evaluate_counterfactual(bundle(raw), ["/oom_events/0"])
        self.assertTrue(result.verdict_changed)
        self.assertIs(result.counterfactual_verdict, Verdict.INSUFFICIENT)

    def test_non_decisive_removals_keep_the_verdict(self):
        result = evaluate_counterfactual(bundle(synthetic(oom=True)), ["/scenario", "/memory_mb", "/worker/0"])
        self.assertFalse(result.verdict_changed)
        self.assertIs(result.counterfactual_verdict, Verdict.OOM)

    def test_multiple_pointers_use_original_indices_and_deduplicate(self):
        raw = synthetic_deadline()
        derived = remove_evidence(bundle(raw), ["/supervisor/1", "/supervisor/0", "/signals/0", "/supervisor/0"])
        self.assertEqual(derived.supervisor, [])
        self.assertEqual(derived.signals, [])
        result = evaluate_counterfactual(bundle(raw), ["/signals/0", "/signals/0"])
        self.assertEqual(result.removed_pointers, ["/signals/0"])
        self.assertNotIn("/signals/0/time_ns", [e.pointer for e in result.counterfactual.timeline])

    def test_removing_runtime_makes_oom_insufficient(self):
        derived = remove_evidence(bundle(synthetic(oom=True)), ["/runtime"])
        self.assertIsNone(derived.runtime)
        from crashlens import analyze
        report = analyze(derived)
        self.assertIs(report.verdict, Verdict.INSUFFICIENT)

    def test_invalid_pointers_are_rejected(self):
        original = bundle(synthetic_deadline())
        invalid = ["", "/", "signals/0", "/run_id", "/worker/99", "/worker/-1", "/worker/01",
                   "/worker/0/kind", "/signals/x", "/runtime/ExitCode/extra", "/runtime/run_id",
                   "/signals/0/time_ns", "/worker/~2", "/worker/"]
        for pointer in invalid:
            with self.subTest(pointer=pointer), self.assertRaises(EvidenceRemovalError):
                remove_evidence(original, [pointer])

    def test_cli_counterfactual_is_immutable_and_machine_readable(self):
        payload = json.dumps(synthetic_deadline())
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "deadline.json"
            path.write_text(payload, encoding="utf-8")
            proc = subprocess.run([sys.executable, "-m", "crashlens", str(path), "--without", "/signals/0"],
                                  cwd=ROOT, capture_output=True, text=True, timeout=10)
            self.assertEqual(proc.returncode, 0, proc.stderr)
            report = CounterfactualReport.model_validate_json(proc.stdout)
            self.assertTrue(report.verdict_changed)
            self.assertEqual(path.read_text(encoding="utf-8"), payload)
            bad = subprocess.run([sys.executable, "-m", "crashlens", str(path), "--without", "/run_id"],
                                 cwd=ROOT, capture_output=True, text=True, timeout=10)
            self.assertEqual(bad.returncode, 2)
            self.assertEqual(bad.stdout, "")
            self.assertIn("invalid removal pointer", bad.stderr)
