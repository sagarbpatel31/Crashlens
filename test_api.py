"""API and SQLite history tests using labeled synthetic bundles."""
import json
import tempfile
import warnings
import unittest
from pathlib import Path
from unittest.mock import patch


from crashlens import IncidentBundle
from crashlens.api import create_app
from crashlens.provenance import bundle_sha256
from test_incident import synthetic_deadline, synthetic_healthy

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
        sample = self.client.get("/sample-deadline.json")
        self.assertEqual(sample.status_code, 200)
        self.assertIn("synthetic", sample.json()["scenario"])
        analyzed = self.client.post("/api/v1/analyze", content=sample.content)
        self.assertEqual(analyzed.status_code, 200)
        self.assertEqual(analyzed.json()["verdict"], "deadline")

    def test_health_and_schemas(self):
        self.assertEqual(self.client.get("/healthz").json(), {"status": "ok", "report_version": 1, "auth_required": False})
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

    def test_optional_api_key_protects_api_but_not_static_frontend(self):
        import os
        from unittest.mock import patch
        with patch.dict(os.environ, {"CRASHLENS_API_KEY": "test-secret"}):
            app = create_app(Path(self.temp.name) / "secured.sqlite3")
            with TestClient(app) as client:
                self.assertEqual(client.get("/healthz").json()["auth_required"], True)
                self.assertEqual(client.get("/").status_code, 200)
                payload = json.dumps(synthetic_deadline())
                self.assertEqual(client.post("/api/v1/analyze", content=payload).status_code, 401)
                self.assertEqual(client.post("/api/v1/analyze", content=payload,
                                             headers={"X-API-Key": "wrong"}).status_code, 401)
                self.assertEqual(client.post("/api/v1/analyze", content=payload,
                                             headers={"X-API-Key": "test-secret"}).status_code, 200)
                self.assertEqual(client.get("/api/v1/runs").status_code, 401)
                self.assertEqual(client.get("/api/v1/runs", headers={"X-API-Key": "test-secret"}).status_code, 200)

    def test_cors_allows_local_frontend_origin(self):
        response = self.client.get("/healthz", headers={"Origin": "http://localhost:3000"})
        self.assertEqual(response.headers.get("access-control-allow-origin"), "http://localhost:3000")
