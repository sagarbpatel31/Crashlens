"""Deterministic side-by-side comparison of two incident executions."""
from enum import Enum
from .engine import analyze
from .provenance import bundle_sha256
from .schemas import (CompareDifference, CompareReport, CompareSide, IncidentBundle,
                      WorkerComplete, WorkerWarning)
from .timebase import epoch_ns


def _text(value) -> str:
    if isinstance(value, Enum):
        return str(value.value)
    if value is None:
        return "unavailable"
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, list):
        return ", ".join(str(item) for item in value) if value else "none"
    return str(value)


def _side(bundle: IncidentBundle, report) -> CompareSide:
    runtime = bundle.runtime
    duration = None
    if runtime and runtime.StartedAt and runtime.FinishedAt:
        start, end = epoch_ns(runtime.StartedAt), epoch_ns(runtime.FinishedAt)
        if end >= start:
            duration = (end - start) // 1_000_000
    completions = [event for event in bundle.worker if isinstance(event, WorkerComplete)]
    warnings = [event.message for event in bundle.worker if isinstance(event, WorkerWarning)]
    provenance = bundle.provenance
    return CompareSide(
        bundle_sha256=bundle_sha256(bundle),
        run_id=bundle.run_id,
        container_id=bundle.container_id,
        verdict=report.verdict,
        reason=report.reason,
        next_check=report.next_check,
        duration_ms=duration,
        exit_code=runtime.ExitCode if runtime else None,
        oom_killed=runtime.OOMKilled if runtime else None,
        signal_count=len(bundle.signals),
        supervisor_kinds=[event.kind for event in bundle.supervisor],
        oom_event_count=len(bundle.oom_events),
        completion_records=completions[-1].records if completions else None,
        warning_messages=warnings,
        timeline_count=len(report.timeline),
        collection_issue_count=len(bundle.collection_issues),
        image_id=provenance.image_id if provenance else None,
        capture_sha256=provenance.capture_sha256 if provenance else None,
        citations=report.citations,
        limitations=report.limitations,
    )


def compare_bundles(left: IncidentBundle, right: IncidentBundle) -> CompareReport:
    left_report, right_report = analyze(left), analyze(right)
    left_side, right_side = _side(left, left_report), _side(right, right_report)
    differences = []
    for field in ("verdict", "exit_code", "oom_killed", "duration_ms", "signal_count",
                  "supervisor_kinds", "oom_event_count", "completion_records",
                  "warning_messages", "collection_issue_count", "image_id", "capture_sha256"):
        left_value, right_value = getattr(left_side, field), getattr(right_side, field)
        if left_value != right_value:
            differences.append(CompareDifference(field=field, left=_text(left_value), right=_text(right_value)))
    same_verdict = left_side.verdict is right_side.verdict
    same_warning = bool(left_side.warning_messages) and left_side.warning_messages == right_side.warning_messages
    same_exit_code = left_side.exit_code is not None and left_side.exit_code == right_side.exit_code
    if same_verdict:
        summary = f"Both executions classify as {left_side.verdict.value}."
    elif same_exit_code and same_warning:
        summary = (f"Both executions exited {left_side.exit_code} with the same worker warning, "
                   f"but classify differently: left is {left_side.verdict.value} and right is {right_side.verdict.value}.")
    elif same_exit_code:
        summary = (f"Both executions exited {left_side.exit_code}, but classify differently: "
                   f"left is {left_side.verdict.value} and right is {right_side.verdict.value}.")
    else:
        summary = (f"Left is {left_side.verdict.value} (exit {_text(left_side.exit_code)}) and "
                   f"right is {right_side.verdict.value} (exit {_text(right_side.exit_code)}).")
    return CompareReport(
        left=left_side, right=right_side, same_verdict=same_verdict,
        same_warning=same_warning, same_exit_code=same_exit_code,
        differences=differences, summary=summary,
    )
