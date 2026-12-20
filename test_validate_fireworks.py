"""Tests for the live Fireworks validation CLI helper."""
import contextlib
import importlib.util
import io
import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from crashlens import OperatorBriefing, analyze
from crashlens.__main__ import load_bundle
from crashlens.briefing import BriefingError, DEFAULT_BASE_URL
from crashlens.provenance import bundle_sha256

ROOT = Path(__file__).resolve().parent
SPEC = importlib.util.spec_from_file_location("validate_fireworks", ROOT / "scripts/validate_fireworks.py")
validate_fireworks = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(validate_fireworks)


class ValidateFireworksTests(unittest.TestCase):
    def setUp(self):
        self.bundle_path = ROOT / "frontend/sample-deadline.json"
        with self.bundle_path.open("rb") as stream:
            self.bundle = load_bundle(stream)
        self.report = analyze(self.bundle)
        self.secret = "fw_super_secret_validation_key"

    def _briefing(self, report, *, summary="Grounded summary.", cited=None, served_model=None):
        return OperatorBriefing(
            model="test-model",
            served_model=served_model,
            verdict=report.verdict,
            bundle_sha256=bundle_sha256(self.bundle),
            summary=summary,
            impact="Grounded impact.",
            remediation_steps=["Check the deadline chain."],
            caveats=[],
            cited_pointers=cited if cited is not None else [report.citations[0].pointer],
            latency_ms=42,
            usage={"prompt_tokens": 10, "completion_tokens": 5, "total_tokens": 15},
        )

    def _run(self, argv, env):
        out, err = io.StringIO(), io.StringIO()
        with patch.dict(os.environ, env, clear=False):
            with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
                code = validate_fireworks.main(argv)
        return code, out.getvalue(), err.getvalue()

    def test_missing_key_explains_both_official_key_locations(self):
        code, out, err = self._run([str(self.bundle_path)], {"FIREWORKS_API_KEY": ""})
        self.assertEqual(code, 2)
        self.assertEqual(out, "")
        self.assertIn("app.fireworks.ai/settings/users/api-keys", err)
        self.assertIn("nexus.fireworks.ai/settings/api-keys", err)
        self.assertIn("read -rs", err)
        self.assertIn("--key-file", err)

    def test_success_reports_official_live_validation_without_secret(self):
        captured = {}

        def fake(bundle, report, **kwargs):
            captured.update(bundle=bundle, report=report, **kwargs)
            return self._briefing(
                report,
                served_model="accounts/fireworks/models/glm-5p3-flash",
            )

        env = {
            "FIREWORKS_API_KEY": self.secret,
            "FIREWORKS_MODEL": "test-model",
            "FIREWORKS_BASE_URL": DEFAULT_BASE_URL,
        }
        with patch.object(validate_fireworks, "generate_briefing", side_effect=fake):
            code, out, err = self._run([str(self.bundle_path)], env)

        self.assertEqual(code, 0, err)
        self.assertEqual(err, "")
        self.assertEqual(captured["api_key"], self.secret)
        self.assertEqual(captured["model"], "test-model")
        self.assertEqual(captured["base_url"], DEFAULT_BASE_URL)
        self.assertEqual(captured["removed_pointers"], [])
        result = json.loads(out)
        self.assertEqual(result["validation"], "passed")
        self.assertIs(result["live_fireworks_endpoint"], True)
        self.assertEqual(result["bundle_kind"], "synthetic_fixture")
        self.assertEqual(result["provider"], "fireworks")
        self.assertEqual(result["requested_model"], "test-model")
        self.assertEqual(result["served_model"], "accounts/fireworks/models/glm-5p3-flash")
        self.assertEqual(result["verdict"], "deadline")
        self.assertEqual(result["deterministic_verdict"], "deadline")
        self.assertEqual(result["latency_ms"], 42)
        self.assertEqual(result["usage"]["total_tokens"], 15)
        self.assertEqual(result["cited_pointers"], [self.report.citations[0].pointer])
        self.assertNotIn(self.secret, out)
        self.assertNotIn(self.secret, err)

    def test_custom_gateway_is_not_labeled_as_live_fireworks(self):
        def fake(bundle, report, **_kwargs):
            return self._briefing(report)

        env = {
            "FIREWORKS_API_KEY": self.secret,
            "FIREWORKS_MODEL": "test-model",
            "FIREWORKS_BASE_URL": "http://127.0.0.1:9999/v1",
        }
        with patch.object(validate_fireworks, "generate_briefing", side_effect=fake):
            code, out, err = self._run([str(self.bundle_path)], env)

        self.assertEqual(code, 0, err)
        result = json.loads(out)
        self.assertEqual(result["validation"], "passed_custom_gateway")
        self.assertIs(result["live_fireworks_endpoint"], False)
        self.assertIn("does not validate live Fireworks", result["note"])

    def test_error_and_model_output_redact_the_api_key(self):
        def failing(*_args, **_kwargs):
            raise BriefingError(f"upstream echoed {self.secret}")

        env = {"FIREWORKS_API_KEY": self.secret, "FIREWORKS_BASE_URL": DEFAULT_BASE_URL}
        with patch.object(validate_fireworks, "generate_briefing", side_effect=failing):
            code, out, err = self._run([str(self.bundle_path)], env)
        self.assertEqual(code, 1)
        self.assertEqual(out, "")
        self.assertIn("[REDACTED]", err)
        self.assertNotIn(self.secret, err)

        def leaking(bundle, report, **_kwargs):
            return self._briefing(report, summary=f"accidentally echoed {self.secret}")

        with patch.object(validate_fireworks, "generate_briefing", side_effect=leaking):
            code, out, err = self._run([str(self.bundle_path)], env)
        self.assertEqual(code, 0, err)
        self.assertIn("[REDACTED]", out)
        self.assertNotIn(self.secret, out)
        self.assertNotIn(self.secret, err)

    def test_counterfactual_removal_is_forwarded_and_changes_verdict(self):
        captured = {}

        def fake(bundle, report, **kwargs):
            captured.update(bundle=bundle, report=report, **kwargs)
            return self._briefing(report)

        env = {"FIREWORKS_API_KEY": self.secret, "FIREWORKS_BASE_URL": DEFAULT_BASE_URL}
        with patch.object(validate_fireworks, "generate_briefing", side_effect=fake):
            code, out, err = self._run(
                [str(self.bundle_path), "--without", "/signals/0"],
                env,
            )

        self.assertEqual(code, 0, err)
        self.assertEqual(captured["removed_pointers"], ["/signals/0"])
        self.assertEqual(captured["bundle"].signals, [])
        self.assertEqual(captured["report"].verdict.value, "insufficient_evidence")
        result = json.loads(out)
        self.assertEqual(result["verdict"], "insufficient_evidence")
        self.assertEqual(result["deterministic_verdict"], "insufficient_evidence")

    def test_empty_briefing_citations_are_rejected(self):
        def fake(bundle, report, **_kwargs):
            return self._briefing(report, cited=[])

        env = {"FIREWORKS_API_KEY": self.secret, "FIREWORKS_BASE_URL": DEFAULT_BASE_URL}
        with patch.object(validate_fireworks, "generate_briefing", side_effect=fake):
            code, out, err = self._run([str(self.bundle_path)], env)
        self.assertEqual(code, 1)
        self.assertEqual(out, "")
        self.assertIn("did not cite", err)

    def test_private_key_file_is_supported_and_open_permissions_are_refused(self):
        captured = {}

        def fake(bundle, report, **kwargs):
            captured.update(kwargs)
            return self._briefing(report)

        with tempfile.TemporaryDirectory() as tmp:
            key_path = Path(tmp) / "fireworks.key"
            env = {
                "FIREWORKS_API_KEY": "",
                "FIREWORKS_MODEL": "test-model",
                "FIREWORKS_BASE_URL": DEFAULT_BASE_URL,
            }
            for contents in (
                self.secret + "\n",
                f'FIREWORKS_API_KEY="{self.secret}"\n',
                f"export FIREWORKS_API_KEY='{self.secret}'\n",
            ):
                with self.subTest(contents=contents.split("=", 1)[0]):
                    key_path.write_text(contents, encoding="utf-8")
                    key_path.chmod(0o600)
                    captured.clear()
                    with patch.object(validate_fireworks, "generate_briefing", side_effect=fake):
                        code, _out, err = self._run(
                            [str(self.bundle_path), "--key-file", str(key_path)],
                            env,
                        )
                    self.assertEqual(code, 0, err)
                    self.assertEqual(captured["api_key"], self.secret)

            key_path.write_text(f"{self.secret}\nextra-line\n", encoding="utf-8")
            key_path.chmod(0o600)
            with patch.object(validate_fireworks, "generate_briefing", side_effect=fake):
                code, out, err = self._run(
                    [str(self.bundle_path), "--key-file", str(key_path)],
                    env,
                )
            self.assertEqual(code, 2)
            self.assertEqual(out, "")
            self.assertIn("exactly one credential line", err)
            self.assertNotIn(self.secret, err)

            key_path.chmod(0o644)
            with patch.object(validate_fireworks, "generate_briefing", side_effect=fake):
                code, out, err = self._run(
                    [str(self.bundle_path), "--key-file", str(key_path)],
                    env,
                )
            self.assertEqual(code, 2)
            self.assertEqual(out, "")
            self.assertIn("too open", err)
            self.assertNotIn(self.secret, err)


if __name__ == "__main__":
    unittest.main()
