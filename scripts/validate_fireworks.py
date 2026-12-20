#!/usr/bin/env python3
"""Validate a live Fireworks briefing without printing the API key."""
import argparse
import json
import os
import stat
import sys
from pathlib import Path
from urllib.parse import urlsplit

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from crashlens import EvidenceRemovalError, analyze, remove_evidence  # noqa: E402
from crashlens.__main__ import load_bundle  # noqa: E402
from crashlens.briefing import (  # noqa: E402
    BriefingError,
    BriefingUnavailable,
    DEFAULT_BASE_URL,
    DEFAULT_MODEL,
    generate_briefing,
)

KEY_HELP = """FIREWORKS_API_KEY is not set.
1. Create a key in Fireworks Platform (https://app.fireworks.ai/settings/users/api-keys)
   or Nexus (https://nexus.fireworks.ai/settings/api-keys).
2. Load it without putting it in shell history:
   read -rs "FIREWORKS_API_KEY?Fireworks API key: "; echo; export FIREWORKS_API_KEY
3. Rerun: make validate-fireworks
Alternatively, save it to a chmod 600 file and pass --key-file PATH."""


def _redact(text: str, secret: str) -> str:
    return text.replace(secret, "[REDACTED]") if secret else text


def _redact_value(value, secret: str):
    if isinstance(value, str):
        return _redact(value, secret)
    if isinstance(value, list):
        return [_redact_value(item, secret) for item in value]
    if isinstance(value, dict):
        return {key: _redact_value(item, secret) for key, item in value.items()}
    return value


def _parse_credential(raw: str) -> str:
    lines = raw.strip().splitlines()
    if len(lines) != 1:
        raise ValueError("key file must contain exactly one credential line")
    value = lines[0].strip()
    for prefix in ("FIREWORKS_API_KEY=", "export FIREWORKS_API_KEY="):
        if value.startswith(prefix):
            value = value[len(prefix):].strip()
            break
    if len(value) >= 2 and value[0] == value[-1] and value[0] in "\"'":
        value = value[1:-1]
    if not value or any(char.isspace() for char in value):
        raise ValueError(
            "key file must contain one credential (raw fw_... or FIREWORKS_API_KEY=...)"
        )
    return value


def _read_key_file(path: Path) -> str:
    mode = stat.S_IMODE(path.stat().st_mode)
    if mode & 0o077:
        raise ValueError(f"key file permissions are too open ({mode:04o}); run chmod 600")
    return _parse_credential(path.read_text(encoding="utf-8"))


def _api_key(key_file: Path | None) -> str:
    if key_file is not None:
        return _read_key_file(key_file)
    return os.getenv("FIREWORKS_API_KEY", "").strip()


def _is_official_fireworks(base_url: str) -> bool:
    expected = urlsplit(DEFAULT_BASE_URL)
    actual = urlsplit(base_url.rstrip("/"))
    return (
        actual.scheme == expected.scheme
        and actual.netloc.lower() == expected.netloc.lower()
        and actual.path.rstrip("/") == expected.path.rstrip("/")
    )


def _bundle_kind(bundle) -> str:
    scenario = (bundle.scenario or "").lower()
    return "synthetic_fixture" if "synthetic" in scenario else "captured_or_external"


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "bundle",
        nargs="?",
        default=str(ROOT / "frontend/sample-deadline.json"),
        help="bundle to analyze (default: labeled synthetic deadline demo)",
    )
    parser.add_argument(
        "--without",
        action="append",
        default=[],
        metavar="POINTER",
        help="optional counterfactual evidence removal (repeatable)",
    )
    parser.add_argument(
        "--key-file",
        type=Path,
        metavar="PATH",
        help="read the API key from a chmod 600 file instead of FIREWORKS_API_KEY",
    )
    args = parser.parse_args(argv)

    try:
        key = _api_key(args.key_file)
    except (OSError, ValueError) as exc:
        print(f"Fireworks key unavailable: {exc}", file=sys.stderr)
        return 2
    if not key:
        print(KEY_HELP, file=sys.stderr)
        return 2

    model_name = os.getenv("FIREWORKS_MODEL") or DEFAULT_MODEL
    endpoint = (os.getenv("FIREWORKS_BASE_URL") or DEFAULT_BASE_URL).rstrip("/")
    try:
        with Path(args.bundle).open("rb") as stream:
            bundle = load_bundle(stream)
        derived = remove_evidence(bundle, args.without) if args.without else bundle
        report = analyze(derived)
        briefing = generate_briefing(
            derived,
            report,
            api_key=key,
            model=model_name,
            base_url=endpoint,
            removed_pointers=args.without,
        )
        if report.citations and not briefing.cited_pointers:
            raise BriefingError("Fireworks briefing did not cite any evidence pointers")
    except (OSError, ValueError, RecursionError, EvidenceRemovalError,
            BriefingUnavailable, BriefingError) as exc:
        message = _redact(str(exc), key).replace("\n", "\\n")
        print(f"Fireworks validation failed: {message}", file=sys.stderr)
        return 1

    official = _is_official_fireworks(endpoint)
    output = {
        "validation": "passed" if official else "passed_custom_gateway",
        "live_fireworks_endpoint": official,
        "endpoint": endpoint,
        "bundle": str(args.bundle),
        "bundle_kind": _bundle_kind(bundle),
        "bundle_sha256": briefing.bundle_sha256,
        "provider": briefing.provider,
        "requested_model": model_name,
        "served_model": briefing.served_model,
        "verdict": briefing.verdict.value,
        "deterministic_verdict": report.verdict.value,
        "latency_ms": briefing.latency_ms,
        "usage": briefing.usage.model_dump() if briefing.usage else None,
        "cited_pointers": briefing.cited_pointers,
        "summary": briefing.summary,
        "remediation_steps": briefing.remediation_steps,
    }
    if not official:
        output["note"] = (
            "FIREWORKS_BASE_URL is not the official Fireworks inference endpoint; "
            "this run does not validate live Fireworks inference."
        )
    print(json.dumps(_redact_value(output, key), indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
