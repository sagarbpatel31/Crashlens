"""Strict v1 capture and report contracts, with no implied default observations."""
from enum import Enum
from typing import Annotated, Literal

from pydantic import AfterValidator, BaseModel, ConfigDict, Field, model_validator

from .timebase import MAX_EPOCH_NS, epoch_ns


def _timestamp(value: str) -> str:
    epoch_ns(value)
    return value


Stamp = Annotated[str, AfterValidator(_timestamp)]
Identifier = Annotated[str, Field(pattern=r"^[A-Za-z0-9][A-Za-z0-9_.:-]{0,255}$")]
Count = Annotated[int, Field(ge=0)]
HexDigest = Annotated[str, Field(pattern=r"^[0-9a-fA-F]{64}$")]


class StrictModel(BaseModel):
    model_config = ConfigDict(strict=True, extra="forbid")


class ScopedEvidence(StrictModel):
    run_id: Identifier | None = None
    container_id: Identifier | None = None


class Runtime(ScopedEvidence):
    StartedAt: Stamp | None = None
    FinishedAt: Stamp | None = None
    ExitCode: Annotated[int, Field(ge=0, le=255)] | None = None
    OOMKilled: bool | None = None


class WorkerWarning(ScopedEvidence):
    kind: Literal["warning"]
    at: Stamp
    message: str


class WorkerProgress(ScopedEvidence):
    kind: Literal["progress"]
    at: Stamp
    records: Count


class WorkerComplete(ScopedEvidence):
    kind: Literal["complete"]
    at: Stamp
    records: Count
    checksum: HexDigest


WorkerEvent = Annotated[WorkerWarning | WorkerProgress | WorkerComplete, Field(discriminator="kind")]


class SupervisorEvent(ScopedEvidence):
    kind: Literal["deadline_expired", "stop_acknowledged"]
    at: Stamp


class SignalEvent(ScopedEvidence):
    time_ns: Annotated[int, Field(ge=0, le=MAX_EPOCH_NS)]
    signal: (
        Annotated[int, Field(ge=1, le=64)]
        | Annotated[str, Field(pattern=r"^(?:[1-9]|[1-5][0-9]|6[0-4])$")]
        | None
    ) = None


class OomEvent(ScopedEvidence):
    time_ns: Annotated[int, Field(ge=0, le=MAX_EPOCH_NS)]
    action: Literal["oom"] = "oom"


class ClockProbe(ScopedEvidence):
    phase: Literal["before_start", "after_finish"]
    host_before_ns: Annotated[int, Field(ge=0, le=MAX_EPOCH_NS)]
    daemon_time_ns: Annotated[int, Field(ge=0, le=MAX_EPOCH_NS)]
    host_after_ns: Annotated[int, Field(ge=0, le=MAX_EPOCH_NS)]

    @model_validator(mode="after")
    def ordered_probe(self):
        if self.host_before_ns > self.host_after_ns:
            raise ValueError("clock probe host timestamps are reversed")
        return self


class CaptureEnvironment(StrictModel):
    engine_version: str
    ostype: str
    architecture: str
    cgroup_version: str | None = None
    memory_limit: bool | None = None
    swap_limit: bool | None = None
    cpus: Annotated[int, Field(gt=0)] | None = None
    memory_bytes: Annotated[int, Field(gt=0)] | None = None


class Provenance(StrictModel):
    environment: CaptureEnvironment | None = None
    image_id: Annotated[str, Field(pattern=r"^sha256:[0-9a-f]{64}$")] | None = None
    capture_sha256: HexDigest | None = None


class CollectionIssue(ScopedEvidence):
    source: Literal["signals", "oom_events", "clock_probes", "worker", "supervisor"]
    code: Literal["unavailable", "malformed", "stop_unconfirmed"]


class IncidentBundle(StrictModel):
    version: Annotated[int, Field(ge=1, le=1)]
    run_id: Identifier
    container_id: Identifier
    image: str | None = None
    input: str | None = None
    memory_mb: Annotated[int, Field(gt=0)] | None = None
    deadline_s: Annotated[float, Field(gt=0, allow_inf_nan=False)] | None = None
    scenario: str | None = None  # metadata only
    runtime: Runtime | None = None
    worker: list[WorkerEvent] = Field(default_factory=list, max_length=10_000)
    supervisor: list[SupervisorEvent] = Field(default_factory=list, max_length=10_000)
    signals: list[SignalEvent] = Field(default_factory=list, max_length=10_000)
    oom_events: list[OomEvent] = Field(default_factory=list, max_length=10_000)
    clock_probes: list[ClockProbe] = Field(default_factory=list, max_length=64)
    collection_issues: list[CollectionIssue] = Field(default_factory=list, max_length=10_000)
    provenance: Provenance | None = None

    @model_validator(mode="after")
    def single_execution(self):
        sources = (("runtime", [self.runtime]), ("worker", self.worker),
                   ("supervisor", self.supervisor), ("signals", self.signals),
                   ("oom_events", self.oom_events), ("clock_probes", self.clock_probes),
                   ("collection_issues", self.collection_issues))
        for source, records in sources:
            for i, record in enumerate(records):
                if record is None:
                    continue
                for field in ("run_id", "container_id"):
                    observed = getattr(record, field)
                    if observed is not None and observed != getattr(self, field):
                        path = f"/{source}" if source == "runtime" else f"/{source}/{i}"
                        raise ValueError(f"mixed execution identity at {path}/{field}")
        return self


class Verdict(str, Enum):
    OOM = "oom"
    DEADLINE = "deadline"
    CONFLICTING = "conflicting_evidence"
    INSUFFICIENT = "insufficient_evidence"
    HEALTHY = "healthy"


class Citation(StrictModel):
    pointer: str
    observation: str


class TimelineEntry(StrictModel):
    at: str
    clock: Literal["docker_daemon", "supervisor_host"]
    kind: str
    pointer: str


class DecisionCheck(StrictModel):
    name: str
    label: str
    status: Literal["pass", "fail", "missing", "conflict", "uncertain"]
    observation: str
    pointers: list[str] = Field(default_factory=list)


class Investigation(StrictModel):
    report_version: Literal[1] = 1
    run_id: Identifier
    container_id: Identifier
    verdict: Verdict
    reason: str
    next_check: str
    citations: list[Citation]
    timeline: list[TimelineEntry]
    limitations: list[Citation]
    checks: list[DecisionCheck] = Field(default_factory=list)


class CounterfactualReport(StrictModel):
    report_version: Literal[1] = 1
    removed_pointers: list[str]
    source_sha256: HexDigest
    counterfactual_sha256: HexDigest
    verdict_changed: bool
    original_verdict: Verdict
    counterfactual_verdict: Verdict
    summary: str
    original: Investigation
    counterfactual: Investigation


class RunSummary(StrictModel):
    bundle_sha256: HexDigest
    run_id: Identifier
    container_id: Identifier
    verdict: Verdict
    created_at: str


class StoredRun(StrictModel):
    summary: RunSummary
    bundle: IncidentBundle
    report: Investigation


class AiUsage(StrictModel):
    prompt_tokens: Annotated[int, Field(ge=0)] | None = None
    completion_tokens: Annotated[int, Field(ge=0)] | None = None
    total_tokens: Annotated[int, Field(ge=0)] | None = None


class OperatorBriefing(StrictModel):
    briefing_version: Literal[1] = 1
    provider: Literal["fireworks"] = "fireworks"
    model: str
    served_model: Annotated[str, Field(min_length=1, max_length=256)] | None = None
    verdict: Verdict
    bundle_sha256: HexDigest
    removed_pointers: list[str] = Field(default_factory=list)
    summary: str
    impact: str
    remediation_steps: list[str] = Field(min_length=1, max_length=10)
    caveats: list[str] = Field(max_length=10)
    cited_pointers: list[str] = Field(max_length=20)
    latency_ms: Annotated[int, Field(ge=0)]
    usage: AiUsage | None = None


class CompareSide(StrictModel):
    bundle_sha256: HexDigest
    run_id: Identifier
    container_id: Identifier
    verdict: Verdict
    reason: str
    next_check: str
    duration_ms: Annotated[int, Field(ge=0)] | None = None
    exit_code: Annotated[int, Field(ge=0, le=255)] | None = None
    oom_killed: bool | None = None
    signal_count: Annotated[int, Field(ge=0)]
    supervisor_kinds: list[str]
    oom_event_count: Annotated[int, Field(ge=0)]
    completion_records: Annotated[int, Field(ge=0)] | None = None
    warning_messages: list[str]
    timeline_count: Annotated[int, Field(ge=0)]
    collection_issue_count: Annotated[int, Field(ge=0)]
    image_id: str | None = None
    capture_sha256: HexDigest | None = None
    citations: list[Citation]
    limitations: list[Citation]


class CompareDifference(StrictModel):
    field: str
    left: str
    right: str


class CompareReport(StrictModel):
    compare_version: Literal[1] = 1
    left: CompareSide
    right: CompareSide
    same_verdict: bool
    same_warning: bool
    same_exit_code: bool
    differences: list[CompareDifference]
    summary: str


class CompareRequest(StrictModel):
    left: IncidentBundle
    right: IncidentBundle
