"""Deterministic Markdown export tests."""
import unittest

from crashlens import IncidentBundle, OperatorBriefing, analyze
from crashlens.export import render_markdown
from test_incident import synthetic_deadline, synthetic_healthy


class ExportTests(unittest.TestCase):
    def test_deadline_markdown_contains_verdict_citations_and_timeline(self):
        bundle = IncidentBundle.model_validate(synthetic_deadline())
        report = analyze(bundle)
        markdown = render_markdown(report, bundle)
        self.assertIn("# CrashLens Incident Report", markdown)
        self.assertIn("`deadline`", markdown)
        self.assertIn("## Evidence citations", markdown)
        self.assertIn("`/signals/0`", markdown)
        self.assertIn("## Investigation timeline", markdown)
        self.assertIn("supervisor_host", markdown)
        self.assertIn("No limitations were reported.", markdown)

    def test_briefing_and_provenance_are_labeled_and_escaped(self):
        raw = synthetic_healthy()
        raw["provenance"] = {"image_id": "sha256:" + "a" * 64, "capture_sha256": "b" * 64,
                             "environment": {"engine_version": "test", "ostype": "linux",
                                             "architecture": "arm64", "cgroup_version": "2",
                                             "memory_limit": True, "swap_limit": True,
                                             "cpus": 2, "memory_bytes": 1024}}
        bundle = IncidentBundle.model_validate(raw)
        report = analyze(bundle)
        briefing = OperatorBriefing(model="test-model", verdict=report.verdict,
                                    bundle_sha256="c" * 64, summary="Summary | with pipe\nand newline",
                                    impact="Impact.", remediation_steps=["Check timing."],
                                    caveats=["AI caveat."], cited_pointers=["/input"], latency_ms=4)
        markdown = render_markdown(report, bundle, briefing)
        self.assertIn("AI-generated explanation", markdown)
        self.assertIn("**Model:** `test-model`", markdown)
        self.assertIn("Capture SHA-256: `" + "b" * 64 + "`", markdown)
        self.assertIn("AI caveat.", markdown)
        self.assertIn("Grounded pointers", markdown)

    def test_table_cells_escape_pipes_and_newlines(self):
        bundle = IncidentBundle.model_validate(synthetic_deadline())
        report = analyze(bundle)
        report.citations[0].observation = "left | right\nnext"
        markdown = render_markdown(report, bundle)
        self.assertIn("left \\| right<br>next", markdown)
