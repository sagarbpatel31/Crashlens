# CrashLens

Two Linux workers can end with exit 137 and the same storage warning for different
reasons. CrashLens analyzes one v1 execution bundle at a time, explains its verdict
with JSON pointers into the original capture, and abstains when a cause is not supported.

## Analyze a bundle

The analyzer requires Python 3.11+ and Pydantic 2. Docker is **not** required.

```sh
python3 -m venv .venv
source .venv/bin/activate
python -m pip install -r requirements.txt
python -m crashlens path/to/bundle.json
cat path/to/bundle.json | python -m crashlens -
python -m unittest -v
```

The CLI emits a JSON investigation with a verdict, reason, next check, citations,
limitations, a clock-labeled timeline, and a structured decision proof (checks with
pass/fail/missing/conflict/uncertain statuses and JSON pointers). Exit status `0` means a report was
produced, including when the verdict is conflicting or insufficient. Status `2`
means the input could not be read or validated. Bundles are never modified.

### Counterfactual evidence removal

Remove named evidence in memory and re-run the same deterministic rules:

```sh
python -m crashlens path/to/deadline.json --without /signals/0
python -m crashlens path/to/deadline.json --without /supervisor/0 --without /supervisor/1
python -m crashlens path/to/oom.json --compare-with path/to/deadline.json
```

The output is a `CounterfactualReport` containing the original and derived
investigations, source and derived bundle hashes, whether the verdict changed,
and a summary. Supported removal pointers target record arrays (`/worker/13`,
`/supervisor/0`, `/signals/0`, `/oom_events/0`, `/collection_issues/0`), runtime
fields (`/runtime/OOMKilled`, `/runtime/ExitCode`, …), `/runtime`, `/input`,
metadata fields, and provenance fields. Identity and schema-required event fields
cannot be removed. The source file is untouched.

### Decision rules

| Verdict | What the report requires |
| --- | --- |
| `oom` | Exit 137 and affirmative runtime OOM attribution (`OOMKilled=true`, or an in-window Docker OOM event when attribution is missing), without a deadline request, SIGKILL or acknowledged stop. |
| `deadline` | Exit 137 and one coherent chain: start < expiry ≤ Docker SIGKILL < finish, with acknowledgement at or after the signal. Acknowledgement may occur after finish. |
| `healthy` | Exit zero and a worker completion count and SHA-256 checksum matching the built-in contract for the declared input, without any failure attribution, SIGKILL or acknowledged stop. |
| `conflicting_evidence` | OOM with any deadline request for exit 137, exit zero with OOM/SIGKILL/stop evidence, false OOM attribution with an OOM event, or incompatible worker completion claims. |
| `insufficient_evidence` | No supported conclusion: for example, exit 137 alone, a missing chain link, impossible or ambiguous ordering, clock uncertainty overlapping the required order, an unknown output contract, or unverified completion. |

A valid execution window is required for a deadline chain and for ordering checks.
Decisive exit/OOM and exit/completion evidence can stand without timestamps. Where
applicable, contradictory affirmative observations take precedence. Missing OOM
attribution is unknown, not false; a complete deadline chain can still support
deadline termination. Settings, filenames, labels and warning text never determine
a cause. The lab verifier knows the scenarios; the analyzer does not call it.

### Evidence contracts and provenance

`IncidentBundle` and `Investigation` in `crashlens.schemas` define the input and
output contracts and expose `model_json_schema()`. The v1 bundle requires
`version`, `run_id` and `container_id`. Runtime fields may be absent or null;
absent event arrays contribute no observations. Non-null IDs attached to any
record must match the bundle's IDs. Unknown fields, duplicate JSON keys, ambiguous
timestamps and wrong types are rejected. CLI and API input is capped at 8 MiB.

The lab records:

- `signals`: Docker kill events, including signal number and daemon timestamp;
- `oom_events`: Docker OOM events, queried with a bounded post-exit emission window
  because Docker can emit `oom` a few milliseconds after `FinishedAt`;
- `clock_probes`: host-before, daemon-time and host-after readings. Each probe
  bounds daemon-minus-host offset without assuming symmetric latency. The analyzer
  intersects probe intervals and requires the deadline chain to hold for **every**
  offset still allowed. Disagreeing or too-wide probes cause abstention;
- `provenance`: engine version, OS/architecture, cgroup version, memory/swap
  controls, CPU/memory, image ID and a canonical `capture_sha256`.

When `capture_sha256` is present, the CLI and API verify it before analysis and
reject a modified bundle. This detects accidental edits and simple tampering; it
is not a cryptographic signature or remote attestation.

The timeline normalizes timestamp offsets without losing nanoseconds. Its ordering
is the order **claimed by the clocks**, corrected only within measured probe bounds.
Without probes, ordering is raw and inverted timestamps abstain. V1 still lacks a
per-request stop correlation token and source attestation. Empty streams do not
prove absence; reported collection failures appear as cited limitations. Healthy
validates a worker's output claim against a known contract, not the artifact itself.

## API and frontend

Install the API dependencies from `requirements.txt`, then run:

```sh
python -m uvicorn crashlens.api:app --host 127.0.0.1 --port 8765
```

Open <http://127.0.0.1:8765/> for the dashboard. The same server exposes:

- `POST /api/v1/analyze` — raw bundle JSON in, `Investigation` out;
- `POST /api/v1/counterfactual?without=/signals/0` — raw bundle JSON in,
  `CounterfactualReport` out; repeat `without` for multiple pointers;
- `POST /api/v1/briefing` — deterministic analysis plus an optional grounded
  Fireworks operator briefing; repeat `without` for counterfactual briefings;
- `POST /api/v1/export` — deterministic Markdown incident report, with optional
  repeated `without` pointers for counterfactual export;
- `POST /api/v1/compare` — compare two bundles supplied as `{"left": …, "right": …}`;
- `GET /api/v1/compare?left={sha256}&right={sha256}` — compare two saved runs;
- `POST /api/v1/runs` — analyze and save by canonical bundle hash;
- `GET /api/v1/runs` — saved run summaries;
- `GET /api/v1/runs/{sha256}` — stored bundle and report;
- `GET /api/v1/runs/{sha256}/bundle` — exact stored bundle JSON text;
- `GET /api/v1/schema/bundle`, `/schema/investigation`, `/schema/counterfactual`;
- `GET /healthz` and FastAPI’s `/docs`.

Run history is stored in SQLite (`CRASHLENS_DB`, default
`runs/crashlens.sqlite3`). CORS origins default to localhost port 3000 and can be
overridden with `CRASHLENS_CORS_ORIGINS`. Uploads are streamed and capped at 8 MiB.
The frontend preserves the original JSON text end-to-end so JavaScript never
rounds nanosecond integers before submitting analysis or counterfactuals.

Set `CRASHLENS_API_KEY` to require `X-API-Key` on every `/api/v1/*` endpoint.
`GET /healthz` reports `auth_required`, `ai_briefing`, and
`rate_limit_per_minute` without exposing keys; static frontend assets remain
public. When configured, the dashboard shows a session-only API-key field and
sends the header automatically. Leave `CRASHLENS_API_KEY` unset for local,
unauthenticated development.

Set `CRASHLENS_RATE_LIMIT_PER_MINUTE` to a positive integer to apply a
sliding-window limit to `/api/v1/*` per API key or client address. Limited
requests return `429` with `Retry-After`; health and static assets remain
available. The limiter is in-process, so multi-replica deployments should use a
shared gateway/store limiter.

The dashboard provides bundle upload, saved runs, side-by-side saved-run
comparison, verdict/next-check cards, clock-labeled timeline, Decision Proof
rule trace, citations, limitations, raw evidence, Markdown report download, and multi-evidence
counterfactual removal with per-evidence restore and reset. Array indices are mapped back to the original capture when evidence has
already been removed. Markdown exports include the deterministic decision,
citations, timeline, limitations, and capture provenance when present.

**Compare saved runs** summarizes why two executions differ. For example, an OOM
and deadline capture can both exit 137 with the same worker warning while the
comparison highlights `oom_killed`, signal count, supervisor events, OOM events,
duration, and other evidence deltas. The comparison view links back into either
incident.
`frontend/sample-deadline.json`, `sample-oom.json`, `sample-healthy.json`, and
`sample-insufficient.json` are explicitly labeled as synthetic demos, not
measured captures. They let the full dashboard, counterfactual, and comparison
flows run offline without Docker or a Fireworks key.

See [the demo script](docs/DEMO.md) for a three-minute walkthrough,
[the architecture overview](docs/ARCHITECTURE.md) for trust boundaries and data flow,
[the test matrix](docs/TEST_MATRIX.md) for verification commands, and
[the submission brief](docs/SUBMISSION.md) for the hackathon narrative.

Quick verification commands are also available through `make`:

```sh
make lint
make test
make test-docker
make test-extended
```

### Fireworks operator briefing

CrashLens separates **deterministic diagnosis** from **AI explanation**. The
engine decides the verdict, citations, limitations, and next check. When
`FIREWORKS_API_KEY` is configured, Fireworks generates an operator briefing from
that report only:

```sh
export FIREWORKS_MODEL=accounts/fireworks/models/glm-5p3-flash  # optional override
python -m uvicorn crashlens.api:app --host 127.0.0.1 --port 8765
```

The request sends the verdict, reason, next check, citations, limitations, and a
bounded timeline subset to the Fireworks chat-completions API with structured
JSON output. It does **not** send scenario labels, resource settings, warning
text, or the raw bundle. The response is validated by Pydantic, the verdict is
always copied from the deterministic report, the briefing must cite at least one
report pointer when evidence exists, and any cited JSON Pointer not already
present in the report is rejected. The result includes the requested model, the
response-reported served model when present, latency, token usage, remediation
steps, caveats, and cited pointers.

Using Nexus or Fireworks while developing the project does not automatically
provide runtime credentials to this standalone application. The official
Fireworks documentation states that Nexus and Fireworks Platform have separate
accounts and keys; either account's `fw_...` key can authenticate the inference
endpoint. Set credentials in the process or container that serves CrashLens. If
a gateway uses a different OpenAI-compatible endpoint, set `FIREWORKS_BASE_URL`
and pass its token as `FIREWORKS_API_KEY`.

Where to create a key:

- **Fireworks Platform:** <https://app.fireworks.ai/settings/users/api-keys>
  → **Create API key**.
- **Nexus:** <https://nexus.fireworks.ai/settings/api-keys> → **Create API key**
  (or sign in with `nexus login` for Nexus CLI; CrashLens still needs the key
  supplied to its own process).

The key is shown once. Never paste it into chat, commit it, or put it directly in
shell history. Optional overrides: `FIREWORKS_MODEL`, `FIREWORKS_BASE_URL`, and
`FIREWORKS_REASONING_EFFORT`. The default endpoint is
`https://api.fireworks.ai/inference/v1`, and the default model is
`accounts/fireworks/models/glm-5p3-flash`. Because GLM 5.3 Flash is a
thinking-only model, the default request uses `reasoning_effort: "low"` and a
1,500-token ceiling so reasoning does not consume the entire JSON response.
Set `FIREWORKS_REASONING_EFFORT` to an empty value to omit that field for a
custom gateway.

If no key is configured, deterministic analysis, counterfactuals, and Markdown
exports work normally, `/healthz` reports `ai_briefing: false`, and the dashboard
disables the briefing button with a clear configuration message. To validate
live inference without placing the key in shell history (zsh):

```sh
read -rs "FIREWORKS_API_KEY?Fireworks API key: "; echo
export FIREWORKS_API_KEY
make validate-fireworks
```

The helper runs deterministic analysis, calls Fireworks, validates the structured
response and its citations, and prints JSON with the verdict, requested/served
model, latency, token usage, and cited pointers. It reports `validation: "passed"`
only for the official Fireworks endpoint; a custom `FIREWORKS_BASE_URL` is
reported as `passed_custom_gateway` and is not labeled as live Fireworks. The
default input is the explicitly labeled synthetic deadline fixture. Validate a
real capture or counterfactual with:

```sh
python3 scripts/validate_fireworks.py runs/<run-id>/memory.json
python3 scripts/validate_fireworks.py runs/<run-id>/deadline.json --without /signals/0
```

For unattended use, save the key in the git-ignored `private/` directory with
mode `600`, then pass it by file path. The file may contain the raw key or one
`FIREWORKS_API_KEY="fw_..."` assignment line:

```sh
mkdir -p private && chmod 700 private
# save the one-line key as private/fireworks.key, then:
chmod 600 private/fireworks.key
make validate-fireworks KEY_FILE=private/fireworks.key
```

When configured, the dashboard shows a **Fireworks operator briefing** panel with
summary, impact, remediation checklist, caveats, and grounded pointer chips.
Briefings reset when evidence changes and can be regenerated for the current
counterfactual state.

### Container and CI

```sh
docker build -t crashlens .
docker run --rm -p 8765:8765 \
  -e CRASHLENS_API_KEY=change-me \
  -e FIREWORKS_API_KEY=your-fireworks-key \
  crashlens
# or
CRASHLENS_API_KEY=change-me FIREWORKS_API_KEY=your-fireworks-key docker compose up --build
```

The application image runs as non-root user `crashlens`, stores SQLite under
`/data`, and includes a `/healthz` healthcheck. `.github/workflows/ci.yml` runs
Ruff, JavaScript syntax validation, the default test suite, and the opt-in live
Docker calibration test.

## Run the Docker lab

Run from the repository root with Docker CLI and a running Linux Docker engine
with memory and swap accounting. On macOS, start your chosen Linux VM (for
example Colima) first. The initial build may need to pull the Python base image.

```sh
python lab.py
CRASHLENS_EXTENDED=1 python lab.py
python verify.py runs/<printed-id>
python -m crashlens runs/<printed-id>/deadline.json
CRASHLENS_DOCKER_TEST=1 python -m unittest -v test_docker_integration
```

The default lab runs four disposable containers sequentially: control and retry
(192 MiB, 15 s), memory (48 MiB, 15 s), and deadline (192 MiB, 2 s). The worker
retains 96 MiB plus interpreter overhead with identical input in all trials.
`CRASHLENS_EXTENDED=1` adds `silent137` (exit 137 without OOM/deadline evidence)
and `sigterm` (exit 143), both expected to abstain. Each container is removed
after capture. The runner saves captures locally and reports incomplete signal,
OOM-event, log, clock-probe, or stop-acknowledgement collection. Calibration
`CHECK` means investigate, not substitute expected values. The Docker test skips
when the engine or its memory controls are absent. A live deadline `CHECK` caused
by unresolved clock inversion is accepted only when the analyzer abstains for the
same ordering reason; failed integration captures are preserved under `runs/`.

See [the build log](docs/BUILD_LOG.md) for measured checks and remaining limits.
