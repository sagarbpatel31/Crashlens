"""In-memory evidence removal for reproducible what-if investigations."""
from collections import defaultdict
from typing import Sequence

from .engine import analyze
from .provenance import bundle_sha256
from .schemas import CounterfactualReport, IncidentBundle

_RUNTIME_FIELDS = frozenset({"StartedAt", "FinishedAt", "ExitCode", "OOMKilled"})
_TOP_LEVEL_FIELDS = frozenset({"input", "image", "memory_mb", "deadline_s", "scenario"})
_RECORD_ARRAYS = frozenset({"worker", "supervisor", "signals", "oom_events", "clock_probes", "collection_issues"})


class EvidenceRemovalError(ValueError):
    """The requested evidence pointer cannot be removed safely."""


def _tokens(pointer: str) -> list[str]:
    if not isinstance(pointer, str) or not pointer.startswith("/") or pointer == "/":
        raise EvidenceRemovalError("pointer must start with / and identify one evidence item")
    tokens = pointer[1:].split("/")
    if any(token == "" for token in tokens):
        raise EvidenceRemovalError("pointer contains an empty token")
    decoded = []
    for token in tokens:
        out, i = [], 0
        while i < len(token):
            if token[i] != "~":
                out.append(token[i])
                i += 1
            elif i + 1 < len(token) and token[i + 1] in "01":
                out.append("/" if token[i + 1] == "1" else "~")
                i += 2
            else:
                raise EvidenceRemovalError("pointer contains an invalid JSON Pointer escape")
        decoded.append("".join(out))
    return decoded


def _index(token: str, size: int, pointer: str) -> int:
    if not token.isdigit() or (len(token) > 1 and token.startswith("0")):
        raise EvidenceRemovalError(f"invalid array index in {pointer}")
    index = int(token)
    if not 0 <= index < size:
        raise EvidenceRemovalError(f"array index out of range in {pointer}")
    return index


def remove_evidence(bundle: IncidentBundle, pointers: Sequence[str]) -> IncidentBundle:
    """Return a validated copy with only the explicitly named evidence removed."""
    if not pointers:
        return bundle.model_copy(deep=True)
    data = bundle.model_dump(mode="json")
    removals: dict[str, set[int]] = defaultdict(set)
    seen = set()
    for pointer in pointers:
        if pointer in seen:
            continue
        seen.add(pointer)
        tokens = _tokens(pointer)
        if len(tokens) == 1 and tokens[0] in _TOP_LEVEL_FIELDS:
            data[tokens[0]] = None
            continue
        if tokens == ["runtime"]:
            data["runtime"] = None
            continue
        if tokens == ["provenance"]:
            data["provenance"] = None
            continue
        if len(tokens) == 2 and tokens[0] == "runtime" and tokens[1] in _RUNTIME_FIELDS:
            if data.get("runtime") is None:
                raise EvidenceRemovalError("runtime is absent; its fields cannot be removed")
            data["runtime"][tokens[1]] = None
            continue
        if len(tokens) == 2 and tokens[0] in _RECORD_ARRAYS:
            source = tokens[0]
            removals[source].add(_index(tokens[1], len(data[source]), pointer))
            continue
        if len(tokens) == 2 and tokens[0] == "provenance" and tokens[1] in {"capture_sha256", "image_id", "environment"}:
            if data.get("provenance") is None:
                raise EvidenceRemovalError("provenance is absent; its fields cannot be removed")
            data["provenance"][tokens[1]] = None
            continue
        raise EvidenceRemovalError(f"unsupported evidence pointer: {pointer}")
    for source, indices in removals.items():
        for index in sorted(indices, reverse=True):
            del data[source][index]
    # Provenance fields only describe the original capture, not the derived copy.
    if data.get("provenance") is not None:
        data["provenance"]["capture_sha256"] = None
    return IncidentBundle.model_validate(data)


def evaluate_counterfactual(bundle: IncidentBundle, pointers: Sequence[str]) -> CounterfactualReport:
    """Re-run analysis after removing evidence in memory; never touch the source."""
    removed = list(dict.fromkeys(pointers))
    derived = remove_evidence(bundle, removed)
    original = analyze(bundle)
    counterfactual = analyze(derived)
    changed = original.verdict is not counterfactual.verdict
    listed = ", ".join(removed) if removed else "nothing"
    if changed:
        summary = (f"Removing {listed} changes the verdict from "
                   f"{original.verdict.value} to {counterfactual.verdict.value}.")
    else:
        summary = f"Removing {listed} does not change the verdict ({original.verdict.value})."
    return CounterfactualReport(
        removed_pointers=removed,
        source_sha256=bundle_sha256(bundle),
        counterfactual_sha256=bundle_sha256(derived),
        verdict_changed=changed,
        original_verdict=original.verdict,
        counterfactual_verdict=counterfactual.verdict,
        summary=summary,
        original=original,
        counterfactual=counterfactual,
    )
