"""API and SQLite history tests using labeled synthetic bundles."""
import json
import tempfile
import warnings
import unittest
from pathlib import Path
from unittest.mock import patch


from crashlens import IncidentBundle
from crashlens.api import create_app
from crashlens.briefing import BriefingError
from crashlens.provenance import bundle_sha256 as _bundle_sha256
from crashlens.schemas import AiUsage, OperatorBriefing, Verdict
from crashlens.provenance import bundle_sha256
from test_incident import synthetic, synthetic_deadline, synthetic_healthy

warnings.filterwarnings("ignore", message="Using `httpx` with `starlette.testclient` is deprecated")

from fastapi.testclient import TestClient  # noqa: E402


class ApiTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.app = create_app(Path(self.temp.name) / "runs.sqlite3")
        self.client = TestClient(self.app)

    def tearDown(self):
        self.client.close()
        self.temp.cleanup()

    def test_frontend_is_served(self):
        page = self.client.get("/")
        self.assertEqual(page.status_code, 200)
        self.assertIn("CrashLens", page.text)
        self.assertEqual(self.client.get("/app.js").status_code, 200)
        for name, verdict in (("deadline", "deadline"), ("oom", "oom"),
                              ("healthy", "healthy"), ("insufficient", "insufficient_evidence")):
            with self.subTest(sample=name):
                sample = self.client.get(f"/sample-{name}.json")
                self.assertEqual(sample.status_code, 200)
                self.assertIn("synthetic", sample.json()["scenario"])
                analyzed = self.client.post("/api/v1/analyze", content=sample.content)
                self.assertEqual(analyzed.status_code, 200)
                self.assertEqual(analyzed.json()["verdict"], verdict)

    def test_health_and_schemas(self):
        self.assertEqual(self.client.get("/healthz").json(), {"status": "ok", "report_version": 1, "auth_required": False, "ai_briefing": False, "rate_limit_per_minute": 0})
        bundle = self.client.get("/api/v1/schema/bundle").json()
        self.assertIn("IncidentBundle", bundle["title"])
        self.assertIn("clock_probes", bundle["properties"])
        self.assertEqual(self.client.get("/api/v1/schema/investigation").status_code, 200)
        self.assertEqual(self.client.get("/api/v1/schema/counterfactual").status_code, 200)

    def test_analyze_returns_strict_report(self):
        response = self.client.post("/api/v1/analyze", content=json.dumps(synthetic_deadline()))
        self.assertEqual(response.status_code, 200, response.text)
        report = response.json()
        self.assertEqual(report["verdict"], "deadline")
        self.assertIn("/signals/0", [c["pointer"] for c in report["citations"]])

    def test_analyze_rejects_malformed_mixed_and_oversized_inputs(self):
        bad = [
            b"{",
            b'{"version":1,"version":1}',
            b'{"x": NaN}',
            json.dumps({**synthetic_deadline(), "run_id": "a", "worker": [
                {"run_id": "b", "kind": "warning", "at": "2026-12-14T20:00:00Z", "message": "x"}]}).encode(),
        ]
        for body in bad:
            with self.subTest(body=body[:30]):
                self.assertEqual(self.client.post("/api/v1/analyze", content=body).status_code, 422)
        with patch("crashlens.api.MAX_BUNDLE_BYTES", 10):
            self.assertEqual(self.client.post("/api/v1/analyze", content=b"x" * 11).status_code, 413)

    def test_tampered_capture_digest_is_rejected(self):
        raw = synthetic_healthy()
        raw["provenance"] = {"image_id": "sha256:" + "0" * 64}
        model = IncidentBundle.model_validate(raw)
        model.provenance.capture_sha256 = bundle_sha256(model)
        payload = model.model_dump(mode="json")
        self.assertEqual(self.client.post("/api/v1/analyze", json=payload).status_code, 200)
        payload["worker"][-1]["records"] = 95
        response = self.client.post("/api/v1/analyze", json=payload)
        self.assertEqual(response.status_code, 422)
        self.assertIn("capture digest", response.json()["detail"])

    def test_counterfactual_endpoint(self):
        response = self.client.post("/api/v1/counterfactual?without=/signals/0",
                                    content=json.dumps(synthetic_deadline()))
        self.assertEqual(response.status_code, 200, response.text)
        report = response.json()
        self.assertTrue(report["verdict_changed"])
        self.assertEqual(report["counterfactual_verdict"], "insufficient_evidence")
        multiple = self.client.post(
            "/api/v1/counterfactual?without=/supervisor/0&without=/supervisor/1",
            content=json.dumps(synthetic_deadline()),
        )
        self.assertEqual(multiple.status_code, 200)
        self.assertEqual(len(multiple.json()["removed_pointers"]), 2)
        self.assertEqual(self.client.post("/api/v1/counterfactual",
                                          content=json.dumps(synthetic_deadline())).status_code, 422)
        self.assertEqual(self.client.post("/api/v1/counterfactual?without=/run_id",
                                          content=json.dumps(synthetic_deadline())).status_code, 422)

    def test_compare_endpoint_and_saved_run_comparison(self):
        left, right = synthetic(oom=True), synthetic_deadline()
        response = self.client.post("/api/v1/compare", content=json.dumps({"left": left, "right": right}))
        self.assertEqual(response.status_code, 200, response.text)
        report = response.json()
        self.assertEqual(report["left"]["verdict"], "oom")
        self.assertEqual(report["right"]["verdict"], "deadline")
        self.assertTrue(report["same_warning"])
        self.assertIn("Both executions exited 137 with the same worker warning", report["summary"])
        self.assertEqual(self.client.post("/api/v1/compare", content=json.dumps({"left": left})).status_code, 422)
        self.assertEqual(self.client.get("/api/v1/compare").status_code, 422)
        self.assertEqual(self.client.get("/api/v1/compare?left=" + "0" * 64 + "&right=" + "1" * 64).status_code, 404)
        saved_left = self.client.post("/api/v1/runs", content=json.dumps(left)).json()["summary"]["bundle_sha256"]
        saved_right = self.client.post("/api/v1/runs", content=json.dumps(right)).json()["summary"]["bundle_sha256"]
        saved = self.client.get(f"/api/v1/compare?left={saved_left}&right={saved_right}")
        self.assertEqual(saved.status_code, 200, saved.text)
        self.assertEqual(saved.json()["right"]["verdict"], "deadline")

    def test_markdown_export_and_counterfactual(self):
        payload = json.dumps(synthetic_deadline())
        response = self.client.post("/api/v1/export", content=payload)
        self.assertEqual(response.status_code, 200, response.text)
        self.assertTrue(response.headers["content-type"].startswith("text/markdown"))
        self.assertIn("attachment; filename=", response.headers["content-disposition"])
        self.assertIn("# CrashLens Incident Report", response.text)
        self.assertIn("`deadline`", response.text)
        self.assertIn("`/signals/0`", response.text)
        self.assertIn("## Investigation timeline", response.text)
        cf = self.client.post("/api/v1/export?without=/signals/0", content=payload)
        self.assertEqual(cf.status_code, 200)
        self.assertIn("`insufficient_evidence`", cf.text)
        self.assertEqual(self.client.post("/api/v1/export?format=pdf", content=payload).status_code, 422)
        self.assertEqual(self.client.post("/api/v1/export?without=/run_id", content=payload).status_code, 422)

    def test_run_history_is_idempotent_by_bundle_hash(self):
        self.assertEqual(self.client.get("/api/v1/runs").json(), [])
        payload = synthetic_deadline()
        created = self.client.post("/api/v1/runs", content=json.dumps(payload))
        self.assertEqual(created.status_code, 201, created.text)
        stored = created.json()
        digest = stored["summary"]["bundle_sha256"]
        self.assertEqual(self.client.post("/api/v1/runs", content=json.dumps(payload)).status_code, 201)
        listing = self.client.get("/api/v1/runs").json()
        self.assertEqual(len(listing), 1)
        self.assertEqual(listing[0]["bundle_sha256"], digest)
        fetched = self.client.get(f"/api/v1/runs/{digest}")
        self.assertEqual(fetched.status_code, 200)
        self.assertEqual(fetched.json()["report"]["verdict"], "deadline")
        raw = self.client.get(f"/api/v1/runs/{digest}/bundle")
        self.assertEqual(raw.status_code, 200)
        self.assertEqual(raw.json()["signals"][0]["time_ns"], payload["signals"][0]["time_ns"])
        self.assertEqual(self.client.get("/api/v1/runs/" + "0" * 64).status_code, 404)

    def test_briefing_endpoint_reports_unavailable_and_error_states(self):
        import os
        from unittest.mock import patch
        payload = json.dumps(synthetic_deadline())
        with patch.dict(os.environ, {"FIREWORKS_API_KEY": ""}, clear=False):
            response = self.client.post("/api/v1/briefing", content=payload)
            self.assertEqual(response.status_code, 503)
            self.assertIn("FIREWORKS_API_KEY", response.json()["detail"])
        with patch("crashlens.api.generate_briefing", side_effect=BriefingError("upstream failure")):
            response = self.client.post("/api/v1/briefing", content=payload)
            self.assertEqual(response.status_code, 502)
        self.assertEqual(self.client.post("/api/v1/briefing?without=/run_id", content=payload).status_code, 422)

    def test_briefing_endpoint_preserves_verdict_and_counterfactual(self):
        from unittest.mock import patch
        payload = json.dumps(synthetic_deadline())
        captured = {}

        def fake(bundle, report, removed_pointers=None):
            captured["bundle"] = bundle
            captured["report"] = report
            captured["removed"] = removed_pointers
            return OperatorBriefing(
                model="test-model", verdict=report.verdict, bundle_sha256=_bundle_sha256(bundle),
                removed_pointers=removed_pointers or [], summary="Grounded summary.",
                impact="Grounded impact.", remediation_steps=["Check timing."],
                caveats=[], cited_pointers=[report.citations[0].pointer], latency_ms=1,
                usage=AiUsage(total_tokens=10),
            )

        with patch("crashlens.api.generate_briefing", side_effect=fake):
            response = self.client.post("/api/v1/briefing?without=/signals/0", content=payload)
        self.assertEqual(response.status_code, 200, response.text)
        self.assertEqual(response.json()["verdict"], "insufficient_evidence")
        self.assertEqual(captured["removed"], ["/signals/0"])
        self.assertIs(captured["report"].verdict, Verdict.INSUFFICIENT)
        self.assertNotIn("signal", [e.kind for e in captured["report"].timeline])

    def test_optional_api_key_protects_api_but_not_static_frontend(self):
        import os
        from unittest.mock import patch
        with patch.dict(os.environ, {"CRASHLENS_API_KEY": "test-secret"}):
            app = create_app(Path(self.temp.name) / "secured.sqlite3")
            with TestClient(app) as client:
                health = client.get("/healthz").json()
                self.assertEqual(health["auth_required"], True)
                self.assertEqual(health["ai_briefing"], False)
                self.assertEqual(health["rate_limit_per_minute"], 0)
                self.assertEqual(client.get("/").status_code, 200)
                payload = json.dumps(synthetic_deadline())
                self.assertEqual(client.post("/api/v1/analyze", content=payload).status_code, 401)
                self.assertEqual(client.post("/api/v1/analyze", content=payload,
                                             headers={"X-API-Key": "wrong"}).status_code, 401)
                self.assertEqual(client.post("/api/v1/analyze", content=payload,
                                             headers={"X-API-Key": "test-secret"}).status_code, 200)
                self.assertEqual(client.get("/api/v1/runs").status_code, 401)
                self.assertEqual(client.get("/api/v1/runs", headers={"X-API-Key": "test-secret"}).status_code, 200)

    def test_rate_limit_returns_429_and_retry_after(self):
        import os
        from unittest.mock import patch
        with patch.dict(os.environ, {"CRASHLENS_RATE_LIMIT_PER_MINUTE": "2"}, clear=False):
            app = create_app(Path(self.temp.name) / "limited.sqlite3")
            with TestClient(app) as client:
                self.assertEqual(client.get("/healthz").json()["rate_limit_per_minute"], 2)
                payload = json.dumps(synthetic_deadline())
                self.assertEqual(client.post("/api/v1/analyze", content=payload).status_code, 200)
                self.assertEqual(client.post("/api/v1/analyze", content=payload).status_code, 200)
                limited = client.post("/api/v1/analyze", content=payload)
                self.assertEqual(limited.status_code, 429)
                self.assertIn("retry-after", limited.headers)
                self.assertEqual(client.get("/healthz").status_code, 200)

    def test_cors_allows_local_frontend_origin(self):
        response = self.client.get("/healthz", headers={"Origin": "http://localhost:3000"})
        self.assertEqual(response.headers.get("access-control-allow-origin"), "http://localhost:3000")
