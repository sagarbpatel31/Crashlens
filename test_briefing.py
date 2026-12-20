"""Grounded Fireworks briefing tests using a local mock transport."""
import json
import os
import unittest
from unittest.mock import patch

import httpx

from crashlens import IncidentBundle, analyze
from crashlens.briefing import BriefingError, BriefingUnavailable, generate_briefing
from crashlens.provenance import bundle_sha256
from test_incident import synthetic_deadline


class BriefingTests(unittest.TestCase):
    def setUp(self):
        self.bundle = IncidentBundle.model_validate(synthetic_deadline())
        self.report = analyze(self.bundle)
        self.valid = {
            "summary": "The deadline chain is complete and the worker was stopped at the limit.",
            "impact": "The execution ended without a completed output.",
            "remediation_steps": ["Check startup and workload timing.", "Increase the deadline only after measuring the required runtime."],
            "caveats": ["Supervisor and Docker timestamps use separate clocks."],
            "cited_pointers": ["/runtime/ExitCode", "/signals/0"],
        }

    def test_missing_key_is_unavailable(self):
        with patch.dict(os.environ, {"FIREWORKS_API_KEY": ""}, clear=False):
            with self.assertRaises(BriefingUnavailable):
                generate_briefing(self.bundle, self.report)

    def test_request_is_grounded_and_verdict_cannot_change(self):
        seen = {}

        def handler(request):
            seen["url"] = str(request.url)
            seen["auth"] = request.headers.get("authorization")
            body = json.loads(request.content)
            seen["body"] = body
            return httpx.Response(200, json={
                "choices": [{"message": {"content": json.dumps(self.valid)}}],
                "usage": {"prompt_tokens": 100, "completion_tokens": 40, "total_tokens": 140},
            })

        result = generate_briefing(
            self.bundle, self.report, api_key="test-key", model="test-model",
            transport=httpx.MockTransport(handler),
        )
        self.assertEqual(seen["url"], "https://api.fireworks.ai/inference/v1/chat/completions")
        self.assertEqual(seen["auth"], "Bearer test-key")
        self.assertEqual(seen["body"]["model"], "test-model")
        self.assertEqual(seen["body"]["response_format"]["type"], "json_schema")
        self.assertEqual(seen["body"]["max_tokens"], 1500)
        self.assertEqual(seen["body"]["reasoning_effort"], "low")
        self.assertEqual(seen["body"]["temperature"], 0.0)
        user = json.loads(seen["body"]["messages"][1]["content"])
        self.assertEqual(user["verdict"], "deadline")
        self.assertNotIn("scenario", user)
        self.assertNotIn("memory_mb", user)
        self.assertNotIn("storage timeout", seen["body"]["messages"][1]["content"])
        self.assertEqual(result.verdict, self.report.verdict)
        self.assertEqual(result.bundle_sha256, bundle_sha256(self.bundle))
        self.assertEqual(result.model, "test-model")
        self.assertIsNone(result.served_model)
        self.assertEqual(result.cited_pointers, self.valid["cited_pointers"])
        self.assertEqual(result.usage.total_tokens, 140)
        self.assertGreaterEqual(result.latency_ms, 0)

    def test_response_model_and_trimmed_environment_are_recorded(self):
        seen = {}

        def handler(request):
            seen["url"] = str(request.url)
            seen["auth"] = request.headers.get("authorization")
            seen["body"] = json.loads(request.content)
            return httpx.Response(200, json={
                "model": "accounts/fireworks/models/glm-5p3-flash",
                "choices": [{"message": {"content": json.dumps(self.valid)}}],
            })

        with patch.dict(os.environ, {
            "FIREWORKS_API_KEY": "  test-key  ",
            "FIREWORKS_MODEL": "",
            "FIREWORKS_BASE_URL": "",
        }, clear=False):
            result = generate_briefing(
                self.bundle, self.report, transport=httpx.MockTransport(handler),
            )
        self.assertEqual(seen["url"], "https://api.fireworks.ai/inference/v1/chat/completions")
        self.assertEqual(seen["auth"], "Bearer test-key")
        self.assertEqual(seen["body"]["model"], "accounts/fireworks/models/glm-5p3-flash")
        self.assertEqual(result.served_model, "accounts/fireworks/models/glm-5p3-flash")

    def test_empty_citations_are_rejected_when_evidence_exists(self):
        empty = {**self.valid, "cited_pointers": []}

        def handler(_request):
            return httpx.Response(200, json={"choices": [{"message": {"content": json.dumps(empty)}}]})

        with self.assertRaisesRegex(BriefingError, "did not cite"):
            generate_briefing(self.bundle, self.report, api_key="key",
                              transport=httpx.MockTransport(handler))

    def test_unknown_citation_pointer_is_rejected(self):
        bad = {**self.valid, "cited_pointers": ["/runtime/Imaginary"]}

        def handler(_request):
            return httpx.Response(200, json={"choices": [{"message": {"content": json.dumps(bad)}}]})

        with self.assertRaisesRegex(BriefingError, "not present"):
            generate_briefing(self.bundle, self.report, api_key="key",
                              transport=httpx.MockTransport(handler))

    def test_invalid_payload_and_http_error_are_reported(self):
        for response in (
            httpx.Response(200, json={"choices": [{"message": {"content": "not json"}}]}),
            httpx.Response(200, json={"choices": []}),
            httpx.Response(500, json={"error": "upstream"}),
        ):
            with self.subTest(status=response.status_code, body=response.text):
                with self.assertRaises(BriefingError):
                    generate_briefing(self.bundle, self.report, api_key="key",
                                      transport=httpx.MockTransport(lambda _r, r=response: r))

    def test_truncated_reasoning_response_is_reported(self):
        response = httpx.Response(200, json={"choices": [{
            "finish_reason": "length",
            "message": {"content": None, "reasoning_content": "thinking used the budget"},
        }]})
        with self.assertRaisesRegex(BriefingError, "truncated"):
            generate_briefing(self.bundle, self.report, api_key="key",
                              transport=httpx.MockTransport(lambda _r: response))

    def test_reasoning_effort_can_be_omitted_for_custom_gateways(self):
        seen = {}

        def handler(request):
            seen["body"] = json.loads(request.content)
            return httpx.Response(200, json={"choices": [{"message": {"content": json.dumps(self.valid)}}]})

        generate_briefing(self.bundle, self.report, api_key="key",
                          transport=httpx.MockTransport(handler), reasoning_effort="")
        self.assertNotIn("reasoning_effort", seen["body"])
