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
