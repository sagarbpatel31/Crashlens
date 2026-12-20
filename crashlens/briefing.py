"""Grounded Fireworks AI operator briefings over deterministic evidence."""
import json
import os
import time

import httpx
from pydantic import BaseModel, ConfigDict, Field, ValidationError

from .provenance import bundle_sha256
from .schemas import AiUsage, IncidentBundle, Investigation, OperatorBriefing

DEFAULT_BASE_URL = "https://api.fireworks.ai/inference/v1"
DEFAULT_MODEL = "accounts/fireworks/models/glm-5p3-flash"
DEFAULT_REASONING_EFFORT = "low"
MAX_OUTPUT_TOKENS = 1500
MAX_TIMELINE_EVENTS = 60
MAX_PROMPT_CHARS = 32_000


class BriefingUnavailable(RuntimeError):
    """Fireworks is not configured for this deployment."""


class BriefingError(RuntimeError):
    """Fireworks returned an unusable or ungrounded briefing."""


class _Draft(BaseModel):
    model_config = ConfigDict(strict=True, extra="forbid")
    summary: str = Field(min_length=1, max_length=2000)
    impact: str = Field(min_length=1, max_length=1200)
    remediation_steps: list[str] = Field(min_length=1, max_length=10)
    caveats: list[str] = Field(max_length=10)
    cited_pointers: list[str] = Field(max_length=20)


_DRAFT_SCHEMA = {
    "type": "object",
    "properties": {
        "summary": {"type": "string"},
        "impact": {"type": "string"},
        "remediation_steps": {"type": "array", "items": {"type": "string"}},
        "caveats": {"type": "array", "items": {"type": "string"}},
        "cited_pointers": {"type": "array", "items": {"type": "string"}},
    },
    "required": ["summary", "impact", "remediation_steps", "caveats", "cited_pointers"],
    "additionalProperties": False,
}

_SYSTEM_PROMPT = """You are CrashLens's operator briefing assistant. The deterministic analysis
has already decided the verdict. You must not change, dispute, or invent a verdict.
Use only the supplied report and evidence. Never infer causes from filenames,
scenario labels, resource settings, or warning text. Every factual claim must be
grounded in the supplied JSON pointers. cited_pointers must contain only exact
strings copied verbatim from citations[].pointer, limitations[].pointer, or
timeline[].pointer. Never construct, modify, or cite subfields or pointers absent
from those lists. If evidence is incomplete, say so in caveats. Return JSON only
matching the requested schema. Keep the summary and impact concise and make
remediation_steps concrete, safe, and ordered."""


def _evidence_package(report: Investigation) -> dict:
    timeline = report.timeline
    truncated = len(timeline) > MAX_TIMELINE_EVENTS
    if truncated:
        half = MAX_TIMELINE_EVENTS // 2
        timeline = timeline[:half] + timeline[-half:]
    return {
        "verdict": report.verdict.value,
        "reason": report.reason,
        "next_check": report.next_check,
        "citations": [c.model_dump() for c in report.citations],
        "limitations": [c.model_dump() for c in report.limitations],
        "timeline_total": len(report.timeline),
        "timeline_truncated": truncated,
        "timeline": [entry.model_dump() for entry in timeline],
    }


def _allowed_pointers(report: Investigation) -> set[str]:
    return ({c.pointer for c in report.citations}
            | {c.pointer for c in report.limitations}
            | {entry.pointer for entry in report.timeline})


def _usage(body: dict) -> AiUsage | None:
    raw = body.get("usage")
    if not isinstance(raw, dict):
        return None
    values = {key: raw.get(key) for key in ("prompt_tokens", "completion_tokens", "total_tokens")}
    if not all(value is None or isinstance(value, int) and value >= 0 for value in values.values()):
        return None
    return AiUsage(**values)


def generate_briefing(
    bundle: IncidentBundle,
    report: Investigation,
    *,
    api_key: str | None = None,
    model: str | None = None,
    base_url: str | None = None,
    timeout: float = 30.0,
    transport: httpx.BaseTransport | None = None,
    removed_pointers: list[str] | None = None,
    reasoning_effort: str | None = None,
) -> OperatorBriefing:
    """Ask Fireworks to explain an existing report without altering its verdict."""
    key = (api_key if api_key is not None else os.getenv("FIREWORKS_API_KEY", "")).strip()
    if not key:
        raise BriefingUnavailable("FIREWORKS_API_KEY is not configured on this server")
    model_name = model or os.getenv("FIREWORKS_MODEL") or DEFAULT_MODEL
    endpoint = (base_url or os.getenv("FIREWORKS_BASE_URL") or DEFAULT_BASE_URL).rstrip("/")
    evidence = _evidence_package(report)
    user_content = json.dumps(evidence, separators=(",", ":"), ensure_ascii=False)
    if len(user_content) > MAX_PROMPT_CHARS:
        raise BriefingError("evidence package exceeds the briefing size limit")
    payload = {
        "model": model_name,
        "messages": [
            {"role": "system", "content": _SYSTEM_PROMPT},
            {"role": "user", "content": user_content},
        ],
        "temperature": 0.0,
        "max_tokens": MAX_OUTPUT_TOKENS,
        "response_format": {
            "type": "json_schema",
            "json_schema": {"name": "OperatorBriefing", "schema": _DRAFT_SCHEMA},
        },
    }
    effort = (reasoning_effort if reasoning_effort is not None
              else os.getenv("FIREWORKS_REASONING_EFFORT", DEFAULT_REASONING_EFFORT)).strip()
    if effort:
        payload["reasoning_effort"] = effort
    started = time.perf_counter()
    try:
        with httpx.Client(timeout=timeout, transport=transport) as client:
            response = client.post(
                f"{endpoint}/chat/completions",
                headers={"Authorization": f"Bearer {key}", "Content-Type": "application/json"},
                json=payload,
            )
    except httpx.HTTPError as exc:
        raise BriefingError(f"Fireworks request failed: {type(exc).__name__}") from None
    if response.status_code != 200:
        raise BriefingError(f"Fireworks returned HTTP {response.status_code}")
    try:
        body = response.json()
        choice = body["choices"][0]
        if choice.get("finish_reason") == "length":
            raise BriefingError("Fireworks response was truncated before producing briefing JSON")
        content = choice["message"]["content"]
        draft = _Draft.model_validate(json.loads(content) if isinstance(content, str) else content)
    except BriefingError:
        raise
    except (ValueError, KeyError, TypeError, IndexError, ValidationError):
        raise BriefingError("Fireworks returned an invalid briefing payload") from None
    allowed = _allowed_pointers(report)
    unknown = [pointer for pointer in draft.cited_pointers if pointer not in allowed]
    if unknown:
        raise BriefingError(
            f"Fireworks cited {len(unknown)} evidence pointer(s) not present in the report"
        )
    if allowed and not draft.cited_pointers:
        raise BriefingError("Fireworks briefing did not cite any evidence pointers")
    response_model = body.get("model")
    served_model = (response_model.strip()
                    if isinstance(response_model, str) and response_model.strip() else None)
    if served_model is not None and len(served_model) > 256:
        raise BriefingError("Fireworks returned an invalid model identifier")
    return OperatorBriefing(
        provider="fireworks",
        model=model_name,
        served_model=served_model,
        verdict=report.verdict,
        bundle_sha256=bundle_sha256(bundle),
        removed_pointers=list(removed_pointers or []),
        summary=draft.summary,
        impact=draft.impact,
        remediation_steps=draft.remediation_steps,
        caveats=draft.caveats,
        cited_pointers=draft.cited_pointers,
        latency_ms=max(0, round((time.perf_counter() - started) * 1000)),
        usage=_usage(body),
    )
