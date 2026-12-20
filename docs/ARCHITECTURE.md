# CrashLens Architecture

CrashLens separates **deterministic evidence analysis** from **AI explanation**. An
operator can always reproduce why a verdict was reached without an LLM, and the
AI layer can never change that verdict.

```mermaid
flowchart LR
    A[Docker lab capture] --> B[Strict IncidentBundle validation]
    B --> C[Deterministic engine]
    C --> D[Verdict + citations + timeline + limitations]
    D --> E[Counterfactual re-analysis]
    D --> F[Run comparison]
    D --> G[Markdown export]
    D --> H[Fireworks operator briefing]
    H --> I[Validated OperatorBriefing]
    E --> J[FastAPI / SQLite]
    F --> J
    G --> J
    I --> J
    J --> K[Dashboard]
```

## Evidence capture

`lab.py` runs disposable Linux containers with no network, a read-only filesystem,
PID limits, and explicit memory/swap limits. It records:

- runtime start/finish, exit code, and Docker `OOMKilled`;
- worker events with timestamps;
- supervisor expiry/acknowledgement on the host clock;
- Docker kill and OOM events on the daemon clock;
- host/daemon clock probes;
- engine, cgroup, architecture, resource controls, image ID, and canonical capture
  digest.

Docker can emit an `oom` event a few milliseconds after `FinishedAt`, so capture
uses a bounded post-exit event query and the analyzer applies a documented
emission grace window.

## Deterministic decision engine

The engine never reads filenames, scenario labels, resource settings, or warning
text when deciding a verdict.

| Verdict | Core evidence |
| --- | --- |
| `oom` | Exit 137 plus affirmative runtime OOM attribution or an in-window Docker OOM event, without competing stop evidence. |
| `deadline` | Exit 137 plus a complete expiry → SIGKILL → acknowledgement chain, valid for every clock offset allowed by probes. |
| `healthy` | Exit zero plus a worker completion count/checksum matching the input contract, without failure evidence. |
| `conflicting_evidence` | Affirmative observations that cannot both explain the execution, such as OOM plus a deadline request, or exit zero plus stop evidence. |
| `insufficient_evidence` | Missing decisive records, ambiguous ordering, or clock uncertainty overlapping the required chain. |

Every report includes resolvable JSON Pointers, a clock-labeled timeline,
explicit limitations, and a structured decision proof whose checks carry
`pass`, `fail`, `missing`, `conflict`, or `uncertain` statuses. A capture without clock probes uses raw ordering; inverted
timestamps abstain.

## Counterfactual analysis

`remove_evidence` creates an in-memory validated copy with named records removed
and re-runs the same engine. The original capture is never modified. The result
includes original and derived hashes and whether the verdict changed. The
dashboard maps reindexed array pointers back to original indices and supports
per-evidence restore.

## Run comparison

`compare_bundles` analyzes two executions and produces a deterministic summary
plus evidence deltas. It is designed for the core question: two workers can exit
137 with the same warning, yet one is OOM and the other is a deadline stop.

## Fireworks AI boundary

When `FIREWORKS_API_KEY` is configured, the briefing module sends only the
deterministic report fields to an OpenAI-compatible Fireworks endpoint. It does
not send scenario labels, settings, warning text, or the raw bundle.

- The model returns a strict JSON draft; for the default thinking-only GLM 5.3
  Flash model, requests use low reasoning effort and a bounded 1,500-token budget.
- The final verdict and bundle hash are copied from the deterministic report.
- The briefing must cite at least one report pointer when evidence exists, and any
  citation pointer not already present in the report is rejected.
- Missing keys, upstream failures, and invalid payloads never affect deterministic
  analysis.

## API and storage

FastAPI exposes analysis, counterfactuals, comparison, export, briefing, schema,
health, and run-history endpoints. SQLite stores normalized bundle/report pairs
keyed by canonical bundle hash. Optional `CRASHLENS_API_KEY` protects `/api/v1/*`.
Uploads are streamed with explicit size caps.

## Frontend

The dependency-free dashboard provides upload, synthetic demos, saved runs,
comparison, timeline, citations, limitations, multi-evidence counterfactuals,
Fireworks briefings, and Markdown download. It preserves the original JSON text
so nanosecond integers are never rounded by JavaScript before submission.
