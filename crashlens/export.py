"""Deterministic Markdown export for on-call incident handoff."""
from .schemas import IncidentBundle, Investigation, OperatorBriefing


def _cell(value) -> str:
    return str(value).replace("|", "\\|").replace("\r", "").replace("\n", "<br>")


def render_markdown(
    report: Investigation,
    bundle: IncidentBundle | None = None,
    briefing: OperatorBriefing | None = None,
) -> str:
    lines = [
        "# CrashLens Incident Report",
        "",
        f"**Verdict:** `{report.verdict.value}`  ",
        f"**Run:** `{report.run_id}`  ",
        f"**Container:** `{report.container_id}`",
        "",
        "## Decision",
        "",
        report.reason,
        "",
        f"**Next check:** {report.next_check}",
        "",
        "## Evidence citations",
        "",
    ]
    if report.citations:
        lines += ["| JSON Pointer | Observation |", "| --- | --- |"]
        lines += [f"| `{_cell(c.pointer)}` | {_cell(c.observation)} |" for c in report.citations]
    else:
        lines.append("No citations were produced.")
    lines += ["", "## Investigation timeline", ""]
    if report.timeline:
        lines += ["| Time (UTC) | Clock | Event | JSON Pointer |", "| --- | --- | --- | --- |"]
        lines += [
            f"| {_cell(entry.at)} | {_cell(entry.clock)} | {_cell(entry.kind)} | `{_cell(entry.pointer)}` |"
            for entry in report.timeline
        ]
    else:
        lines.append("No timestamped events were captured.")
    lines += ["", "## Limitations", ""]
    if report.limitations:
        lines += [f"- `{c.pointer}` — {c.observation}" for c in report.limitations]
    else:
        lines.append("No limitations were reported.")

    if bundle is not None and bundle.provenance is not None:
        provenance = bundle.provenance
        lines += ["", "## Capture provenance", ""]
        if provenance.image_id:
            lines.append(f"- Image ID: `{provenance.image_id}`")
        if provenance.capture_sha256:
            lines.append(f"- Capture SHA-256: `{provenance.capture_sha256}`")
        if provenance.environment is not None:
            env = provenance.environment
            lines.append(f"- Engine: `{env.engine_version}` ({env.ostype}/{env.architecture}, cgroup {env.cgroup_version})")
            lines.append(f"- Controls: memory_limit={env.memory_limit}, swap_limit={env.swap_limit}, cpus={env.cpus}, memory_bytes={env.memory_bytes}")

    if briefing is not None:
        lines += [
            "", "## Fireworks operator briefing", "",
            "> AI-generated explanation. The deterministic verdict, citations, and limitations above remain authoritative.",
            "",
            f"**Model:** `{briefing.model}` · **Latency:** {briefing.latency_ms} ms",
            "",
            "### Summary", "", briefing.summary,
            "", "### Operational impact", "", briefing.impact,
            "", "### Remediation checklist", "",
        ]
        lines += [f"{index}. {step}" for index, step in enumerate(briefing.remediation_steps, 1)]
        lines += ["", "### Caveats", ""]
        lines += [f"- {caveat}" for caveat in briefing.caveats] if briefing.caveats else ["- None reported."]
        if briefing.cited_pointers:
            lines += ["", "**Grounded pointers:** " + ", ".join(f"`{p}`" for p in briefing.cited_pointers)]
    return "\n".join(lines).rstrip() + "\n"
