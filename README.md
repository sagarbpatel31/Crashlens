# CrashLens

Why did the worker die? Two jobs can end with exit 137 and the same storage warning.
We want an on-call engineer to see the specific evidence behind each diagnosis,
then remove a record and see when the conclusion no longer holds.

## Local experiment

Python 3.11+, Docker CLI and a Linux Docker engine with memory and swap accounting.
On this Mac, start Colima first. Run from the repository root.

```sh
python3 -m unittest -v
python3 lab.py
python3 verify.py runs/<replace-with-printed-id>
```

The runner builds a synthetic image and runs four disposable containers sequentially.
The worker retains 96 MiB plus interpreter overhead. Control and retry get 192 MiB
and 15 seconds. The memory trial gets 48 MiB and the deadline trial gets 2 seconds.
All use the same input. Each container is removed after capture. Runs stay local.
The first build needs network access to fetch the Python base image.

Only claim measured results after inspecting the JSON and passing calibration.
CHECK means investigate. Look for unavailable Docker events, clock skew between
the host and VM, a slow startup or missing OOM attribution. Never fill gaps with
expected values. The verifier knows the scenarios and is only a lab check.
The analyzer and interface are still to build.

## First Nexus task

Build a standalone Python analyzer and tests using the v1 bundles produced by
lab.py. Do not import verify.py, use filenames, settings, warning text or scenario
labels to infer cause. Accept one execution per bundle. Validate fields, reject
mixed execution IDs, and return a decision, source JSON pointers and a next check.
Use runtime OOM attribution with exit 137 for memory. For deadline require 137,
expiry, an acknowledged stop and matching signal 9 between expiry and finish.
Acknowledgement may arrive later. Surface contradictions and unreliable ordering.
With missing decisive records, abstain. Check completion against expected output.
Add a CLI and a test that removes supervisor and signal records from a copy of
a deadline bundle and proves the decision becomes unresolved. Keep captures
immutable. Label synthetic fixtures. Run tests and summarize remaining limits.

## Build notes

The initial experiment and calibration tests were drafted with OpenAI Codex
outside Nexus. Log subsequent Nexus-assisted changes with the task, commit and
test result. Keep private dashboard evidence outside the repository.
