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


class CollectionIssue(ScopedEvidence):
    source: Literal["signals", "worker", "supervisor"]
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
    collection_issues: list[CollectionIssue] = Field(default_factory=list, max_length=10_000)

    @model_validator(mode="after")
    def single_execution(self):
        sources = (("runtime", [self.runtime]), ("worker", self.worker),
                   ("supervisor", self.supervisor), ("signals", self.signals),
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
