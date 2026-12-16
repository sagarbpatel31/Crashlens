# CrashLens

Two Linux workers can end with exit 137 and the same storage warning for different
reasons. CrashLens analyzes one v1 execution bundle at a time, explains its verdict
with JSON pointers into the original capture, and abstains when a cause is not supported.

## Analyze a bundle

Requires Python 3.11+ and Pydantic 2. Docker is **not** required for the analyzer.

```sh
python3 -m venv .venv
source .venv/bin/activate
python -m pip install -r requirements.txt
python -m crashlens path/to/bundle.json
cat path/to/bundle.json | python -m crashlens -
python -m unittest -v
```

The CLI emits a JSON investigation with a verdict, reason, next check, citations,
limitations, and a clock-labeled timeline. Exit status `0` means a report was
produced, including when the verdict is conflicting or insufficient. Status `2`
means the input could not be read or validated. Bundles are never modified.

### Decision rules

| Verdict | What the report requires |
| --- | --- |
| `oom` | Exit 137 and affirmative runtime OOM attribution, without an observed deadline request, SIGKILL or acknowledged stop. |
| `deadline` | Exit 137 and one coherent chain: start < expiry ≤ Docker SIGKILL < finish, with acknowledgement at or after the signal. Acknowledgement can occur after finish. |
| `healthy` | Exit zero and a worker completion count and SHA-256 checksum matching the built-in contract for the declared input, without any failure attribution, SIGKILL or acknowledged stop. |
| `conflicting_evidence` | OOM with any deadline request for exit 137, exit zero with OOM/SIGKILL/stop evidence, or incompatible worker completion claims. |
| `insufficient_evidence` | No supported conclusion: for example, exit 137 alone, a missing chain link, impossible or ambiguous ordering, an unknown output contract, or unverified completion. |

A valid execution window is required for a deadline chain and for ordering checks.
Decisive exit/OOM and exit/completion evidence can stand without timestamps. Where
applicable, contradictory affirmative observations take precedence.
Missing OOM attribution is unknown, not false; a complete deadline chain can
still support deadline termination. Settings, filenames, labels and warning
text never determine a cause. The lab verifier knows the scenarios; the analyzer
does not call it.

`IncidentBundle` and `Investigation` in `crashlens.schemas` define the input and
output contracts and expose `model_json_schema()`. The v1 bundle requires
`version`, `run_id` and `container_id`. Runtime fields may be absent or null;
absent event arrays contribute no observations. Non-null IDs attached to any
record must match the bundle's IDs. Older untagged v1 rows inherit scope; their
origin cannot be verified independently. Unknown fields, duplicate JSON keys,
ambiguous timestamps and wrong types are rejected. CLI input is capped at 8 MiB.

The timeline normalizes timestamp offsets without losing nanoseconds. Its
ordering is the order **claimed by the clocks**, not a guarantee of causality.
V1 has no measured host/daemon clock offset, stop request correlation ID, or
cryptographic source authentication. The analyzer can detect some inconsistent
ordering, not subtle clock skew or tampering. Empty streams do not prove absence;
reported collection failures appear as cited limitations. Healthy validates a
worker's output claim against a known contract, not the artifact itself.

## Run the Docker lab

Run from the repository root with Docker CLI and a running Linux Docker engine
with memory and swap accounting. On macOS, start your chosen Linux VM (for
example Colima) first. The initial build may need to pull the Python base image.

```sh
python lab.py
python verify.py runs/<printed-id>
python -m crashlens runs/<printed-id>/deadline.json
CRASHLENS_DOCKER_TEST=1 python -m unittest -v test_docker_integration
```

The lab runs four disposable containers sequentially. The worker retains 96 MiB
plus interpreter overhead, with identical input in all trials. Control and retry
get 192 MiB and 15 seconds; the memory trial gets 48 MiB, and the deadline trial
gets two seconds. Each container is removed after capture. The runner saves
captures locally and reports when signal, log, or stop-acknowledgement collection
was incomplete. Calibration `CHECK` means investigate, not substitute expected
values. The Docker test skips when the engine or its memory controls are absent. A live
deadline `CHECK` caused by host/daemon clock inversion is accepted only when the
analyzer abstains for the same ordering reason; failed integration captures are
preserved under `runs/`.

See [the build log](docs/BUILD_LOG.md) for measured checks and remaining limits.
