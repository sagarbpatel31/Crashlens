# CrashLens Build Log

## 2026-12-14 (America/Los_Angeles) — Phase 1: evidence engine

- **Task:** Fireworks Ultra-fast Buildathon, Phase 1. Review the full existing
  repository and implement the standalone incident analyzer, contracts, CLI,
  capture/calibration improvements, and tests. No frontend work.
- **Tool provenance:** The existing README recorded OpenAI Codex outside Nexus
  for the original lab. This Phase 1 session used OpenAI Codex; Nexus execution
  was not observed or verified. Do not count this entry as a Nexus run. For
  subsequent Nexus work, record the actual Nexus task/session reference, commit,
  and observed checks here; keep private dashboard evidence out of the repo.
- **Commit:** Reviewed baseline `6a4c902`; Phase 1 changes are in the working
  tree. No Phase 1 commit was created in this session.

### Review and decisions

- The initial five tests passed. The lab isolates the worker and checks Docker's
  effective memory/no-swap configuration; the worker emits deterministic progress
  and completion. The old verifier rounded Docker nanoseconds through floats,
  accepted identical but incorrect checksums, and checked warning presence rather
  than equality. It is now exact and checks expected output independently of
  matching runs. It stays separate from production classification.
- Previously a failed stop, failed events query, or bad log row could prevent
  collection of otherwise useful records. The collector now preserves usable
  evidence, reports collection issues, scopes records to one execution, and does
  not acknowledge a failed stop. It includes start-command latency in the
  monotonic deadline budget and writes completed captures atomically.
- Use strict Pydantic v1-bundle validation, named deterministic rules, exact
  integer-nanosecond ordering, resolvable JSON pointers, and a clock-labeled
  timeline. Treat missing data as unknown and do not select arbitrarily among
  multiple candidate stop chains. The trusted output contract is keyed by input
  protocol, not by scenario or resource settings.
- The deadline-removal test deletes supervisor and signal records separately
  and together from a **synthetic** bundle. Each reduced bundle abstains; the
  unmodified original remains `deadline`. CLI integration also shows byte-for-byte
  identical reports under misleading filenames and unchanged capture files.

### Observed validation

| Command or check | Observed result |
| --- | --- |
| Baseline `python3 -m unittest -v` | 5 passed before changes. |
| Phase 1 `python3 -m unittest -v` | 32 discovered: 31 passed, one opt-in Docker test skipped. Python 3.13.2, Pydantic 2.11.7. |
| `ruff check --no-cache .`; `git diff --check` | Both passed. |
| `colima status`; Docker socket checks | Colima reported not running; configured Colima and Docker Desktop sockets not present. |
| `python3 lab.py` | Exited 1 at the Docker engine preflight. No image was built and no live experiment ran. |
| `CRASHLENS_DOCKER_TEST=1 python3 -m unittest -v test_docker_integration` | Docker engine unavailable; one skip. No live calibration, exit code, memory, or timing result was measured. |

### Remaining validation

Run live calibration on a Linux Docker engine with both memory controls and
inspect the four saved captures before making buildathon demo claims. If a run
has missing Docker events or clock disagreement, preserve it and investigate
rather than replacing or editing evidence. V1 has no attestation, measured
clock offset, or per-request stop correlation token; close ordering is only as
reliable as the captured clocks and provenance. The image tag is not digest-pinned,
so record the actual image ID when comparing captures across machines.

## 2026-12-15 (America/Los_Angeles) — live Docker validation and policy tightening

- **Task:** Continue Phase 1 by starting the Linux Docker VM, running the
  experiment end to end, inspecting raw evidence, and fixing any policy gaps.
- **Tool provenance:** OpenAI Codex. Nexus execution was still not observed or
  verified, so this is not counted as a Nexus-assisted run.
- **Commit:** Baseline remains `6a4c902`; all changes remain in the working tree.

### Environment and measured run

`colima start` brought up the existing VM. Docker reported server 29.5.2,
Linux/aarch64, cgroup v2, 2 CPUs, 2,054,836,224 bytes RAM, and both
`MemoryLimit` and `SwapLimit` enabled. The built image ID was
`sha256:0f35f2f6d240eb6c25ff51a56b3f795deee55e75cea4818955053ab75adfd2c2`.
The floating `python:3.13-slim` base tag means this ID is the reproducible
record of what ran, not a guarantee that a future build resolves identically.

A four-container calibration run was captured under local, git-ignored
`runs/73d27ba70757466d80c16a10e81644ed`. These are measured observations, not
synthetic values:

| Trial | Runtime | Exit | OOMKilled | Last worker record | Terminal supervisor/signal evidence | Analyzer verdict |
| --- | ---: | ---: | --- | --- | --- | --- |
| control | 5.347 s | 0 | false | complete, 96 records | none | healthy |
| memory | 2.139 s | 137 | true | progress, 33 records | none | oom |
| deadline | 2.029 s | 137 | false | progress, 33 records | expiry, one SIGKILL, acknowledgement | deadline |
| retry | 5.247 s | 0 | false | complete, 96 records | none | healthy |

`verify.py` reported PASS for all nine calibration checks. Both successful
checksums equalled the independently computed
`5a38c7db7f1a2f9055e1ad1a9e65c0a4df610775b1dc2c216a45e59e5b301926`.
The deadline timeline ordered start, expiry, daemon signal 9, finish, and
acknowledgement; expiry preceded the signal by about 25 ms on this run. The
worker warning was identical across trials and was not used by the analyzer.

### Repeatability and clock-skew finding

The opt-in integration test initially assumed every live run would calibrate
PASS. One fresh run returned `CHECK deadline attribution`; its temporary
directory was removed before inspection. The test was changed to preserve
failed captures under `runs/`. Seven subsequent real runs were retained:

| Run directory suffix | Calibration | Deadline evidence |
| --- | --- | --- |
| `73d27ba70757466d` | 9/9 PASS | expiry and signal inside the runtime window |
| `79a930db3d374e49` | 9/9 PASS | expiry and signal inside the runtime window |
| `3555b527e1b64a5f` | 9/9 PASS | expiry and signal inside the runtime window |
| `f587789b01c24f70` | 9/9 PASS | expiry and signal inside the runtime window |
| `abdb2ed15e0b489a` | CHECK deadline attribution | expiry 1.591 ms after daemon finish; signal 2.034 ms before finish |
| `1455ee7e251f40b3b` | CHECK deadline attribution | expiry 12.754 ms after daemon finish; signal 2.245 ms before finish |
| `4b119c080e1945c5` | CHECK deadline attribution | expiry 22.292 ms after daemon finish; signal 2.072 ms before finish |

All other calibration checks passed in these runs. In the three CHECK cases,
the analyzer returned `insufficient_evidence` with the explicit reason that
terminal records were outside the expected order and that clock skew or
misattribution was possible. It did not relax the deadline chain or promote
OOM. This is the intended abstention behavior: host supervisor timestamps and
Docker daemon timestamps are not guaranteed to share an exact clock.

The integration test now requires PASS for every non-deadline check, accepts
either a deadline PASS with a `deadline` verdict or a deadline CHECK with an
ordering-limitation abstention, and preserves its working directory on failure.
A synthetic regression fixture reproduces the measured inverted-order pattern.

### Decisions after inspecting the evidence

- Decisive runtime OOM attribution (`exit 137` plus `OOMKilled=true`) and a
  verified exit-zero completion no longer require runtime timestamps. Missing
  bounds are cited as a limitation, not invented or treated as a cause.
- Any deadline request alongside OOM attribution is `conflicting_evidence`;
  the engine does not silently rank OOM above a supervisor stop request.
- Exit zero plus any expiry, SIGKILL, or acknowledged stop is conflicting.
- Deadline classification still requires the complete ordered chain. Missing,
  ambiguous, or clock-inverted links continue to produce `insufficient_evidence`.

### Observed validation after changes

| Command or check | Observed result |
| --- | --- |
| `python3 -m unittest -q` | 37 discovered; 36 passed, opt-in Docker test skipped. |
| `CRASHLENS_DOCKER_TEST=1 python3 -m unittest -v` | 37/37 passed in 20.216 s, including a fresh four-container integration run (which may legitimately produce a clock-skew CHECK and matching abstention). |
| `ruff check --no-cache .`; `git diff --check` | Both passed. |
| Real bundle CLI checks | healthy, oom, deadline, healthy; 3, 2, 7, 3 citations; 16, 8, 11, 16 timeline events; no limitations. |

### Remaining limits

V1 still lacks a per-request stop correlation token, measured host/daemon clock
offset, and cryptographic attestation of capture streams. The repeat runs above
demonstrated millisecond-scale host/VM inversion in 3 of 7 preserved captures;
those cases abstain rather than guessing. These make close ordering and tamper
detection limits of the evidence, not something the engine can prove. Legacy
untagged v1 records cannot have their scope independently verified. Docker's bounded event history and log collection can be incomplete;
such cases must be preserved and reported rather than repaired with expected
values.

## 2026-12-16 (America/Los_Angeles) — counterfactuals, provenance, API, and frontend

- **Task:** Continue the agreed sequence after Phase 1: counterfactual evidence
  removal, clock/OOM provenance, expanded live calibration, FastAPI/SQLite API,
  and a frontend against that API.
- **Tool provenance:** OpenAI Codex. Nexus execution was not observed or verified,
  so this entry is not counted as Nexus-assisted.
- **Commit:** Baseline remains `64ff877`; this work is in the working tree.

### Counterfactual evidence removal

`crashlens.counterfactual` removes explicitly named evidence from an in-memory
copy, validates the derived bundle, re-runs the same deterministic engine, and
returns a `CounterfactualReport` with original and derived reports, hashes,
verdict change, and summary. CLI support is `--without POINTER` (repeatable).
Invalid, identity, and schema-required field pointers return status 2 without
modifying the source file. Tests prove deadline, OOM, healthy completion, input,
and OOM-event evidence can each change the verdict when removed, and prove
non-decisive metadata changes do not.

### Clock probes and OOM event evidence

- A direct Docker `/info` request over the active Unix socket measured 4–7 ms
  latency versus roughly 140 ms for `docker info`; this yields offset uncertainty
  of roughly 2–4 ms instead of ~70 ms. Each probe records raw host-before,
  daemon-time, and host-after nanoseconds; the analyzer intersects derived
  daemon-minus-host intervals without assuming symmetric latency.
- Deadline ordering is required to hold for **every** offset remaining in the
  intersection. Disagreeing probes, or uncertainty overlapping the required
  order, cause abstention. Without probes, ordering remains raw as in v1.
- A disposable OOM diagnostic showed Docker emitting `oom` at
  `2026-12-16T01:02:21.790110249Z` while `FinishedAt` was
  `2026-12-16T01:02:21.787577009Z` — 2.533 ms later. The original end-time filter
  therefore missed it. Capture now queries kill and OOM events once with a 1 s
  post-exit window; analysis accepts OOM events inside the runtime or within that
  1 s emission grace and cites the event. OOM events outside that window are
  limitations, not corroboration.
- `provenance` records engine version, OS/architecture, cgroup version, memory
  and swap controls, CPU/memory, image ID, and canonical `capture_sha256`. The
  digest excludes itself and is verified by CLI and API loaders. This detects
  simple tampering, not a signed remote attestation.

### Measured live runs

- Local run `runs/0c5cb0b5e1664be19e2ff532a99df9d6`: four containers, 9/9
  calibration checks PASS. Clock probes bounded the host/daemon offset around
  +45–48 ms, resolving a raw acknowledgement/signal inversion. Verdicts:
  healthy, oom, deadline, healthy. The memory capture contained one OOM event
  and the analyzer cited `/oom_events/0`.
- Extended run `runs/38bbebeadeec4913ba68865dc16da991`: six containers, all nine
  original calibration checks PASS. `silent137` recorded exit 137 with
  `OOMKilled=false`, no OOM event, and no stop chain; analyzer abstained.
  `sigterm` recorded exit 143; analyzer abstained. Memory again captured one OOM
  event.
- Clock probes can still disagree because the VM clock jumped by seconds during
  one earlier run. In that case the analyzer keeps OOM/healthy decisions where
  decisive evidence exists, cites the clock-probe limitation, and abstains on
  deadline ordering. The ordering helper bug exposed by that preserved capture
  (`None` bounds during an OOM-only clock conflict) was fixed and regression-tested.

### API and frontend

- `crashlens.api` exposes stateless analysis, counterfactual re-analysis, schema
  endpoints, health, and SQLite-backed run history. `RunStore` keys runs by
  canonical bundle hash and stores normalized bundle/report JSON. The raw-bundle
  endpoint returns exact JSON text so clients do not lose nanosecond precision.
- `frontend/` is a dependency-free dashboard served by FastAPI at `/`: upload,
  saved runs, verdict/next-check cards, timeline, citations, limitations, raw
  evidence, and single-evidence counterfactual removal with reset. Untrusted
  strings are rendered with `textContent`. `sample-deadline.json` is explicitly
  labeled synthetic and is not a measured capture.
- Headless browser validation exposed a real JavaScript precision defect:
  `1797278402000000002` rounded to `1797278402000000000`, changing a synthetic
  deadline bundle to `insufficient_evidence`. The frontend now submits and
  displays the original JSON text unchanged; saved-run reload uses the raw-bundle
  endpoint. Re-run browser checks observed `deadline`, exact raw `time_ns`,
  removal of `/runtime/ExitCode` → `insufficient_evidence`, reset → `deadline`,
  save → history, reload → `deadline`, and no page errors.

### Observed validation

| Command or check | Observed result |
| --- | --- |
| `python3 -m unittest -q` | 66 discovered; 65 passed, opt-in Docker test skipped. |
| `CRASHLENS_DOCKER_TEST=1 python3 -m unittest -q` | 66/66 passed in 22.587 s, including a fresh four-container integration run. |
| `node --check frontend/app.js`; `ruff check --no-cache .`; `git diff --check` | Passed. |
| Playwright headless browser flow | Deadline demo, 6 timeline items, 7 citations, counterfactual transition, reset, save, reload; no page errors. |

### Remaining limits

The API has no authentication, rate limiting, or streaming upload enforcement
beyond the 8 MiB body cap, and is intended for local/trusted use. The dashboard
supports one evidence removal at a time; the CLI/API support multiple pointers.
Clock probes bound local clock disagreement but cannot correct a clock that jumps
between probes; such captures abstain when ordering matters. V1 still lacks a
per-request stop correlation token and signed attestation. OOM-event grace is an
observed daemon emission delay, not a universal timing guarantee.

## 2026-12-16 (America/Los_Angeles) — full end-to-end verification

- **Task:** Exercise the complete system end to end: analyzer/CLI, real Docker
  captures, extended abstention scenarios, API and SQLite persistence, frontend
  interactions, provenance tampering, and mobile layout.
- **Tool provenance:** OpenAI Codex. Nexus execution was not observed or verified.
- **Commit:** Baseline was `f32bbfa`; the mobile CSS fix and this log entry follow it.

### Results

| Area | Observed result |
| --- | --- |
| Default suite | 66 discovered; 65 passed, opt-in Docker test skipped. |
| Full suite with Docker | 66/66 passed in 23.711 s. |
| Extended Docker calibration | Run `runs/9f618a089d5747fabc4bc9349e7f670d`: 9/9 calibration checks PASS; six captures with valid provenance digests, two clock probes each, no collection issues, resolvable citations, sorted timelines. |
| Extended verdicts | control healthy, memory oom (one cited OOM event), deadline deadline, retry healthy, silent137 insufficient_evidence, sigterm insufficient_evidence. |
| CLI | All six real captures matched; stdin worked; real deadline counterfactual `/signals/0` → insufficient_evidence; removing both OOMKilled and its OOM event → insufficient_evidence; multi-pointer removals worked; invalid pointer and invalid JSON returned status 2; tampered capture digest was rejected. |
| Live API | Health, schemas, static frontend, analyze, counterfactual, 422/404 error paths, CORS, save/list/get/raw-bundle all passed against real captures. |
| SQLite persistence | Two saved runs remained available with matching reports and raw bundles after stopping and restarting the API process. |
| Browser | Synthetic demo deadline → counterfactual insufficient → reset; real deadline upload → remove `/signals/0` → insufficient → reset; saved OOM run reloaded with exact raw bundle; removing `/runtime/OOMKilled` left OOM unchanged because the OOM event still corroborated it. No page or console errors. |
| Docker cleanup | `docker ps -a` showed no disposable CrashLens containers after runs. |

### Bug found and fixed during browser testing

At a 390 px viewport, a saved OOM run produced an 87 px horizontal overflow.
The long `container_id` in `.run-meta code` did not wrap, expanding
`.verdict-cluster`. CSS now allows wrapping/word-breaking and constrains the
cluster to the viewport; mobile tabs use full width with internal scrolling.
The repeated browser check reported **0 px** horizontal overflow and preserved
all verdict/counterfactual behavior.

### Remaining limits

Unchanged from the previous entry: local/trusted API without authentication or
rate limiting, single-removal UI, possible VM clock jumps between probes,
observed rather than universal OOM-event grace, and no stop correlation token
or signed attestation.

## 2026-12-17 (America/Los_Angeles) — multi-evidence UI, API protection, CI, and container

- **Task:** Extend the dashboard to multiple evidence removals, add optional API-key
  protection and streamed upload enforcement, add CI, and package the application
  as a non-root container.
- **Tool provenance:** OpenAI Codex. Nexus execution was not observed or verified.
- **Commit:** Baseline was `6e30fb0`; these changes are in the working tree.

### Changes

- Dashboard counterfactuals now accept multiple removals. Current-report array
  indices are mapped back to original capture indices, and each removed evidence
  chip has its own Restore action in addition to Reset removals.
- Optional `CRASHLENS_API_KEY` requires `X-API-Key` on `/api/v1/*`. Health remains
  public and reports only `auth_required`; static frontend assets remain public.
  The dashboard shows a session-only key control when required.
- Upload bodies are streamed with an 8 MiB hard cap instead of buffering an
  arbitrarily large request before rejecting it.
- Added `.github/workflows/ci.yml`, application `Dockerfile`, `.dockerignore`, and
  `docker-compose.yml`. The app image runs as uid 10001 (`crashlens`), stores
  SQLite in `/data`, and includes a `/healthz` healthcheck.
- Clarified clock-probe disagreement reasons to explicitly include clock skew or
  misattribution; this fixed a live integration-test wording mismatch while
  preserving the abstention.

### Validation

| Check | Observed result |
| --- | --- |
| Default suite | 67 discovered; 66 passed, opt-in Docker test skipped. |
| Full suite with Docker | 67/67 passed in 25.087 s. |
| Multi-evidence browser flow | OOM: remove OOMKilled → still OOM; add OOM-event removal → insufficient; restore OOMKilled → OOM; restore OOM event → OOM. Deadline: remove supervisor/0 → insufficient; remove reindexed supervisor/0 (mapped to original supervisor/1) → removed chips contain both original pointers. |
| API-key browser flow | Auth panel appeared; missing/wrong key produced 401 and visible error; correct key stored in sessionStorage, loaded demo → deadline, and saved to history. |
| Application container | Built `crashlens-app:e2e`; ran as user `crashlens`; Docker healthcheck `healthy`; API key rejected unauthenticated analysis and accepted authenticated real deadline analysis, save, list, get, and raw-bundle retrieval. Container removed afterward. |
| Container dependency resolution | Built with pydantic 2.14.4, FastAPI 0.168.1, uvicorn 0.58.0; tests passed in both local and container environments. |
| Static checks | Ruff, `node --check frontend/app.js`, and `git diff --check` passed. |

### Remaining limits

- One shared API key protects the API; there is no per-user identity, scoped key,
  rotation, or persistent rate limiting.
- Clock probes still cannot repair a VM clock jump that occurs between probes.
- OOM-event grace remains an observed daemon emission delay, not a universal rule.
- V1 still lacks a per-request stop correlation token and signed remote attestation.

## 2026-12-17 (America/Los_Angeles) — grounded Fireworks operator briefings

- **Task:** Add a Fireworks-powered explanation layer that strengthens the
  buildathon demo without allowing AI to override deterministic evidence.
- **Tool provenance:** OpenAI Codex. Nexus execution was not observed or verified.
- **Commit:** Baseline was `b90200a`; these changes are in the working tree.

### Design

- `crashlens.briefing` calls Fireworks' OpenAI-compatible chat-completions
  endpoint with `response_format` JSON schema. Default model is
  `accounts/fireworks/models/glm-5p3-flash`, overridable with `FIREWORKS_MODEL`;
  `FIREWORKS_BASE_URL` is also overridable.
- The evidence package contains only deterministic report fields: verdict,
  reason, next check, citations, limitations, and a bounded timeline subset
  (first/last 30 events when longer than 60). It does not include scenario labels,
  resource settings, warning text, or the raw bundle.
- The returned draft is validated strictly by Pydantic. The final verdict and
  canonical bundle hash are copied from the deterministic report, never from the
  model. Any cited JSON Pointer not already present in the report is rejected.
- `POST /api/v1/briefing` (optional repeated `without` pointers) returns a
  `OperatorBriefing` with summary, impact, remediation checklist, caveats,
  validated cited pointers, model, latency, and token usage.
- Missing `FIREWORKS_API_KEY` returns 503; upstream/payload errors return 502;
  invalid removal pointers return 422. Deterministic analysis remains unaffected.
- Dashboard adds a **Fireworks operator briefing** panel with an explicit
  "AI explanation · verdict fixed" label, generation/regeneration control,
  remediation checklist, caveats, and pointer chips. Briefings reset when the
  analyzed evidence or counterfactual state changes. Without a key, the control
  is disabled with a clear configuration message.

### Validation

No real `FIREWORKS_API_KEY` was available in this environment, so no external
Fireworks inference was claimed or measured. The real HTTP integration path was
tested against a local Fireworks-compatible server and mocked HTTP transport.

| Check | Observed result |
| --- | --- |
| Default suite | 73 discovered; 72 passed, opt-in Docker test skipped. |
| Full suite with Docker | 73/73 passed in 26.545 s. |
| Briefing unit tests | Verified request URL, bearer header, model override, JSON-schema response format, absence of scenario/settings/warning text, verdict immutability, bundle hash binding, usage/latency, unknown-pointer rejection, invalid payload rejection, and HTTP error handling. |
| Briefing API E2E | Real deadline capture → `deadline` briefing; `?without=/signals/0` → `insufficient_evidence` briefing with removed pointer recorded; unconfigured mode returned 503; upstream failure returned 502. |
| Browser E2E | Fake Fireworks endpoint: briefing rendered with model, latency, 180 tokens, two remediation steps, pointer chips, and fixed Deadline verdict; counterfactual reset and regenerated briefing showed fixed Insufficient verdict plus `/signals/0`. Unconfigured fallback showed disabled button and `FIREWORKS_API_KEY` guidance. |
| Container E2E | Rebuilt `crashlens-app:e2e`; container reached local Fireworks-compatible endpoint via `host.docker.internal`; health reported `ai_briefing=true`; deadline and counterfactual briefings returned 200; ran as `crashlens`, health `healthy`; container removed. |
| Static checks | Ruff, `node --check frontend/app.js`, and `git diff --check` passed. |

### Remaining limits

- Real Fireworks model behavior, latency, cost, and structured-output reliability
  still require validation with a live key.
- The briefing is generative prose and may still contain unsupported wording;
  deterministic verdicts, citations, and limitations remain authoritative.
- Existing limits remain: one shared API key, no persistent rate limiting, VM
  clock jumps between probes, observed OOM-event grace, and no stop correlation
  token or signed attestation.

## 2026-12-17 (America/Los_Angeles) — Markdown incident export and runtime credential clarification

- **Task:** Clarify whether Nexus/Fireworks development access supplies runtime
  credentials, and add a deterministic Markdown incident report for on-call handoff.
- **Tool provenance:** OpenAI Codex. Nexus execution was not observed or verified.
- **Commit:** Baseline was `c6f97a1`; these changes are in the working tree.

### Credential clarification

Using Nexus or Fireworks during development does not automatically inject a
runtime credential into the standalone CrashLens process. The deterministic core
needs no Fireworks key. The optional briefing panel calls the configured
OpenAI-compatible endpoint and requires `FIREWORKS_API_KEY`; a gateway can be used
by setting `FIREWORKS_BASE_URL` and the gateway token in that variable.

### Changes

- Added `crashlens.export.render_markdown`, producing a deterministic report with
  verdict, reason, next check, citations, clock-labeled timeline, limitations,
  capture provenance when present, and an optional clearly labeled Fireworks
  briefing.
- Markdown table cells escape pipes and newlines.
- Added authenticated `POST /api/v1/export` with optional repeated `without`
  pointers and a downloadable `.md` filename.
- Dashboard adds **Download report**, exporting the original or current
  counterfactual state.

### Validation

| Check | Observed result |
| --- | --- |
| Default suite | 77 discovered; 76 passed, opt-in Docker test skipped. |
| Full suite with Docker | 77/77 passed in 24.497 s. |
| Export unit tests | Verified verdict/citations/timeline, provenance, AI briefing label, caveats, pointer grounding, pipe/newline escaping. |
| API export | Original deadline export returned `text/markdown`; counterfactual `?without=/signals/0` returned `insufficient_evidence`; invalid format and pointer returned 422. |
| Browser download | Downloaded `crashlens-synthetic-demo-run.md` (1,416 bytes) with deadline content; counterfactual download contained `insufficient_evidence` (1,206 bytes). |
| Container export | Rebuilt image; container ran as `crashlens`, health `healthy`; original export 2,392 bytes and counterfactual export 1,890 bytes both passed; container removed. |
| Static checks | Ruff, `node --check frontend/app.js`, and `git diff --check` passed. |

### Remaining limits

Unchanged: no live Fireworks key validation, shared API key without per-user
scopes/rate limiting, possible VM clock jumps between probes, observed OOM-event
grace, and no stop correlation token or signed attestation.

## 2026-12-18 (America/Los_Angeles) — deterministic run comparison

- **Task:** Add a flagship comparison workflow showing why two executions with the
  same exit code and warning can produce different verdicts.
- **Tool provenance:** OpenAI Codex. Nexus execution was not observed or verified.
- **Commit:** Baseline was `f38b107`; these changes are in the working tree.

### Changes

- `crashlens.compare.compare_bundles` deterministically compares two executions:
  verdict, exit code, OOM attribution, duration, signal count, supervisor event
  kinds, OOM event count, completion records, warning messages, collection issues,
  image ID, capture hash, citations, and limitations.
- CLI supports `python -m crashlens left.json --compare-with right.json`.
- Authenticated API supports `POST /api/v1/compare` with `{"left": bundle,
  "right": bundle}` and `GET /api/v1/compare?left={sha}&right={sha}` for saved runs.
  Nested compare payloads are capped at 16 MiB, reject duplicate JSON keys, and
  verify capture digests.
- Dashboard adds saved-run selectors, **Compare runs**, side-by-side cards,
  deterministic evidence deltas, and **Open incident** navigation.
- Fixed enum delta rendering from `Verdict.OOM` to `oom` and tightened mobile
  comparison metrics layout.

### Validation

| Check | Observed result |
| --- | --- |
| Default suite | 81 discovered; 80 passed, opt-in Docker test skipped. |
| Full suite with Docker | 81/81 passed in 47.137 s. |
| Comparison unit tests | OOM vs deadline shared exit 137 and warning; summary identified different verdicts; deltas included verdict, OOMKilled, signals, supervisor events, and OOM events; identical healthy runs produced no differences. |
| CLI comparison | OOM vs deadline produced a valid `CompareReport`; combining `--without` and `--compare-with` rejected with status 2. |
| API comparison | Nested bundle comparison, saved-run comparison, 422 validation, and 404 missing-run cases passed. |
| Browser comparison | Real OOM and deadline captures produced 7 deterministic deltas, the expected summary, and working Open incident navigation; mobile overflow 0 px; no page errors. |
| Container comparison | Rebuilt image; container ran as `crashlens`, health `healthy`; real OOM vs deadline comparison returned 200 with the expected summary; container removed. |
| Static checks | Ruff, `node --check frontend/app.js`, and `git diff --check` passed. |

### Remaining limits

Unchanged: no live Fireworks key validation, shared API key without per-user
scopes/rate limiting, possible VM clock jumps between probes, observed OOM-event
grace, and no stop correlation token or signed attestation.

## 2026-12-18 (America/Los_Angeles) — synthetic demo gallery and hackathon documentation

- **Task:** Make the live demo self-contained and document the architecture and
  judge walkthrough.
- **Tool provenance:** OpenAI Codex. Nexus execution was not observed or verified.
- **Commit:** Baseline was `9a20d93`; these changes are in the working tree.

### Changes

- Added explicitly labeled synthetic fixtures for OOM, deadline, healthy, and
  insufficient evidence. All retain the same worker warning and input protocol.
- Replaced the single demo button with a synthetic-demo selector; the synthetic
  banner remains visible for every fixture.
- Added `docs/DEMO.md` with a timed walkthrough, CLI backup, Fireworks optional
  path, real Docker calibration notes, and judge talking points.
- Added `docs/ARCHITECTURE.md` with Mermaid diagrams and trust boundaries:
  deterministic evidence first, AI explanation second.

### Validation

| Check | Observed result |
| --- | --- |
| Default suite | 81 discovered; 80 passed, opt-in Docker test skipped. |
| Full Docker suite | 81/81 passed in 23.950 s. |
| Sample CLI checks | deadline → `deadline`, oom → `oom`, healthy → `healthy`, insufficient → `insufficient_evidence`. |
| API frontend test | All four samples served, labeled synthetic, and classified as expected. |
| Browser gallery | All four selector values produced the expected verdict badges and visible synthetic banners. |
| Browser save/compare | Synthetic OOM and deadline saved, compared, and produced the expected shared-warning summary and `Left: oom` delta. |
| Static checks | Ruff, `node --check frontend/app.js`, and `git diff --check` passed. |

### Remaining limits

Unchanged: no live Fireworks key validation, shared API key without per-user
scopes/rate limiting, possible VM clock jumps between probes, observed OOM-event
grace, and no stop correlation token or signed attestation.

## 2026-12-19 (America/Los_Angeles) — structured decision proof trace

- **Task:** Make the deterministic rule trace explicit in reports, API responses,
  and the dashboard.
- **Tool provenance:** OpenAI Codex. Nexus execution was not observed or verified.
- **Commit:** Baseline was `9acb59a`; these changes are in the working tree.

### Changes

- Added `DecisionCheck` schema and `checks` to `Investigation` with statuses
  `pass`, `fail`, `missing`, `conflict`, and `uncertain`.
- Engine emits verdict-specific proof checks with observations and JSON pointers:
  exit code, OOM attribution/event, competing stop evidence, deadline expiry,
  SIGKILL, acknowledgement, clock-aware ordering, completion contract, and
  conflict conditions.
- Dashboard adds a **Proof** tab showing status-coded checks and pointer chips.
- Insufficient exit-137/exit-0 cases now show exit code as present while exposing
  the missing/failed decisive evidence; duplicate OOM/deadline conflict checks were
  removed.
- Updated README, demo script, and architecture documentation.

### Validation

| Check | Observed result |
| --- | --- |
| Default suite | 83 discovered; 82 passed, opt-in Docker test skipped. |
| Full Docker suite | 83/83 passed in 22.741 s. |
| Proof unit tests | OOM produced 3 passing checks; deadline produced 6 passing checks; healthy included completion contract; insufficient exposed failed/missing evidence; conflicting evidence produced unique conflict checks; clock uncertainty marked ordering `uncertain`; all pointers resolved. |
| Browser proof | Deadline showed six PASS checks with pointer chips; OOM showed three PASS checks; insufficient showed FAIL evidence; no page errors. |
| Container proof | Rebuilt container ran as `crashlens`, health `healthy`; real deadline analysis returned six passing checks including ordering; container removed. |
| Static checks | Ruff, `node --check frontend/app.js`, and `git diff --check` passed. |

### Remaining limits

Unchanged: no live Fireworks key validation, shared API key without per-user
scopes/rate limiting, possible VM clock jumps between probes, observed OOM-event
grace, and no stop correlation token or signed attestation.

## 2026-12-20 (America/Los_Angeles) — final hardening and full validation

- **Task:** Add optional API rate limiting, repeatable test tooling, and final
  submission/test documentation, then run the complete verification matrix.
- **Tool provenance:** OpenAI Codex. Nexus execution was not observed or verified.
- **Commit:** Baseline was `cbbc646`; these changes are in the working tree.

### Final changes

- Added thread-safe `SlidingWindowLimiter` and optional
  `CRASHLENS_RATE_LIMIT_PER_MINUTE` protection on `/api/v1/*`, keyed by API-key
  hash or client address. Limited requests return `429` with `Retry-After`.
- `/healthz` reports `rate_limit_per_minute`; Docker Compose passes the variable.
- Added `Makefile` targets for lint, unit tests, Docker tests, extended lab, and
  local server startup.
- Added `docs/TEST_MATRIX.md`, `docs/SUBMISSION.md`, and updated README/config docs.

### Final validation

| Check | Observed result |
| --- | --- |
| `make lint` | Ruff, `node --check frontend/app.js`, and `git diff --check` passed. |
| Default suite | 86 discovered; 85 passed, opt-in Docker test skipped. |
| Full Docker suite | 86/86 passed in 23.250 s. |
| Extended Docker run | `runs/2b5e69efd5d94ff6b4169f666e5ce0e0`: 9/9 calibration checks PASS. Verdicts: healthy, oom (1 OOM event, 3 checks), deadline (6 checks), healthy, insufficient (silent137), insufficient (sigterm/143). Every capture had valid provenance, two clock probes, no collection issues, and expected checks. |
| Final browser flow | OOM proof all PASS; removing OOMKilled + OOM event → insufficient; reset → OOM; save; deadline save; Markdown download 1,416 bytes; comparison reported shared warning/different verdict; mobile overflow 0 px; no page errors. |
| Final container | Ran as `crashlens`, health `healthy`; health reported auth_required=true, ai_briefing=false, rate_limit_per_minute=2; unauthenticated request 401; authenticated deadline analysis returned 6 proof checks; comparison returned 200; third authenticated call returned 429 with `Retry-After: 59`; container removed. |
| Cleanup | No disposable containers remain; temporary SQLite test files removed. |

### Remaining limits

- The rate limiter is in-process and per-replica; production multi-replica
  deployments should use a shared gateway/store limiter.
- One shared API key; no per-user identity or key rotation.
- Live Fireworks model validation still requires a configured key.
- VM clock jumps between probes still cause abstention.
- OOM-event grace is observed Docker behavior, not a universal guarantee.
- V1 still lacks a per-request stop correlation token and signed remote attestation.

## 2026-12-20 (America/Los_Angeles) — live Fireworks validation helper

- **Task:** Add a safe, one-command path to validate live Fireworks inference
  against the deterministic CrashLens report, resolve real API/model integration
  issues, and record measured sponsor inference.
- **Tool provenance:** OpenAI Codex. Official Fireworks documentation was read
  from `docs.fireworks.ai` (serverless quickstart, Chat Completions API reference,
  structured outputs, reasoning, Nexus APIs/SDKs, service accounts, plans, and CLI
  reference). The local Nexus CLI (v0.12.8) reported `signedIn: false` and
  `reason: no-key`. Live inference was executed directly against the official
  Fireworks endpoint using a user-supplied credential; Nexus execution was not
  observed or verified.
- **Commit:** Baseline was `9402b99`; these changes are in the working tree.

### Changes

- Added `scripts/validate_fireworks.py` and `make validate-fireworks`:
  - loads `FIREWORKS_API_KEY` from the environment or an explicit chmod `600`
    `--key-file` (raw key or one `FIREWORKS_API_KEY="..."` assignment line);
  - analyzes a bundle, optionally applies repeated `--without` counterfactuals,
    and calls the configured chat-completions endpoint;
  - requires a structured briefing with non-empty, report-grounded citations
    whenever the report has evidence;
  - records the requested model and the response-reported `served_model`;
  - redacts the credential from both upstream errors and printed model output;
  - reports `validation: "passed"` only for the official
    `https://api.fireworks.ai/inference/v1` endpoint, and labels custom gateways
    `passed_custom_gateway` with an explicit non-live-Fireworks note.
- Hardened briefing configuration to trim keys, fall back to defaults when optional
  environment variables are empty, use `temperature: 0.0`, and set
  `reasoning_effort: "low"` with a 1,500-token ceiling for the default
  thinking-only GLM 5.3 Flash model. `FIREWORKS_REASONING_EFFORT=` omits the field
  for custom gateways.
- Strengthened the system prompt to require verbatim pointer copies and added a
  clear error when a response is truncated before producing JSON.
- Updated README, architecture, test matrix, submission brief, and dashboard model
  display.

### Live integration findings

1. The first key-file attempt sent the literal `FIREWORKS_API_KEY="..."` line as
   the bearer token and returned HTTP 401. The helper now accepts both a raw key
   and a single assignment line while still enforcing mode `600`.
2. The first authenticated call returned HTTP 200 but had `content: null` and
   `finish_reason: length`: GLM 5.3 Flash spent all 700 output tokens on
   `reasoning_content`. A diagnostic request with `reasoning_effort: "none"` was
   rejected by Fireworks with HTTP 400 because GLM 5.3 is thinking-only. With
   `reasoning_effort: "low"` and a 1,500-token ceiling, the diagnostic returned
   valid structured JSON in 3,985 ms (339 completion tokens, 5 reasoning tokens).
3. One measured Docker deadline call at temperature `0.1` was rejected by the grounding
   guard because the model invented a pointer. The prompt was tightened and
   temperature set to `0.0`; all five final live calls below passed with valid
   pointers.

### Validation

| Check | Observed result |
| --- | --- |
| `make lint` | Ruff, `node --check frontend/app.js`, and `git diff --check` passed. |
| Default suite | 97 tests ran: 96 passed, 1 opt-in Docker test skipped, in 3.743 s. |
| Full Docker suite | 97/97 passed in 25.515 s, including live container calibration and provenance checks. |
| Briefing/validator tests | 15/15 passed, covering missing key exit 2, mocked success, official vs custom endpoint labels, served model capture, empty/unknown citation rejection, truncation reporting, reasoning-effort configuration, counterfactual forwarding, key redaction, and chmod 600 key-file enforcement. |
| Live Fireworks validation | **5/5 passed** against official `https://api.fireworks.ai/inference/v1` using `accounts/fireworks/models/glm-5p3-flash`; every run preserved the deterministic verdict and returned only valid report pointers. |
| Synthetic deadline | `deadline` → `deadline`; 3,604 ms; 574 prompt + 369 completion = 943 tokens; 7 cited pointers. |
| Synthetic OOM | `oom` → `oom`; 1,796 ms; 434 + 187 = 621 tokens; 7 cited pointers. |
| Synthetic counterfactual (`--without /signals/0`) | `insufficient_evidence` → `insufficient_evidence`; 4,779 ms; 487 + 434 = 921 tokens; 7 cited pointers. |
| Measured Docker OOM (`runs/2b5e69efd5d94ff6b4169f666e5ce0e0/memory.json`) | `oom` → `oom`; 3,793 ms; 642 + 421 = 1,063 tokens; 8 cited pointers. |
| Measured Docker deadline (`runs/2b5e69efd5d94ff6b4169f666e5ce0e0/deadline.json`) | `deadline` → `deadline`; 3,833 ms; 857 + 347 = 1,204 tokens; 9 cited pointers. |

### Remaining limits

- Live inference was validated with a user-supplied key on one date and model;
  latency and token counts above are measured samples, not a performance SLA.
- Other models, custom gateways, quota exhaustion, and upstream rate-limit
  behavior remain unvalidated.
- Nexus development usage was not verified; CrashLens runtime credentials are
  independent of Nexus development usage.
