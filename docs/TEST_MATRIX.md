# CrashLens Test Matrix

All commands run from the repository root. Synthetic fixtures are clearly labeled;
real Docker captures are stored locally under git-ignored `runs/`.

| Area | Command | What it proves |
| --- | --- | --- |
| Unit and API tests | `python3 -m unittest -v` | Strict schemas, deterministic verdicts, citations, timelines, clock bounds, OOM events, counterfactuals, comparison, export, briefing, API auth, rate limiting, SQLite, and frontend serving. |
| Static checks | `make lint` | Ruff, JavaScript syntax, and whitespace/diff checks. |
| Live Docker integration | `CRASHLENS_DOCKER_TEST=1 python3 -m unittest -v test_docker_integration` | Four disposable containers, calibration, provenance digest, and analyzer agreement with real captures. |
| Extended Docker matrix | `CRASHLENS_EXTENDED=1 python3 lab.py` | Adds silent exit 137 and SIGTERM/143 scenarios; both must abstain. |
| CLI smoke | `python3 -m crashlens frontend/sample-deadline.json` | Verdict, citations, timeline, limitations, and decision proof. |
| Counterfactual CLI | `python3 -m crashlens frontend/sample-deadline.json --without /signals/0` | Conclusion changes from `deadline` to `insufficient_evidence`. |
| Comparison CLI | `python3 -m crashlens frontend/sample-oom.json --compare-with frontend/sample-deadline.json` | Same exit/warning, different verdict, deterministic deltas. |
| Browser E2E | Start `make run`, open `http://127.0.0.1:8765/` | Demo gallery, proof tab, counterfactual removal/restore, comparison, briefing fallback, Markdown download, mobile layout. |
| Container E2E | `docker build -t crashlens-app:e2e .` then run and probe `/healthz` and `/api/v1/*` | Non-root runtime, healthcheck, API-key gate, real capture analysis, persistence, comparison, export, and briefing. |
| Live Fireworks validation | Load a key privately, then `make validate-fireworks` (or `make validate-fireworks KEY_FILE=private/fireworks.key`) | Official endpoint, authentication, structured response, fixed verdict, non-empty grounded citations, served model, latency, and token telemetry. A custom gateway is labeled separately. |

## Manual acceptance checklist

1. All four synthetic demos produce their expected verdicts.
2. Removing decisive evidence changes the verdict; restoring it returns the original.
3. OOM and deadline runs show the same exit 137 and warning but compare as different verdicts.
4. Every cited JSON Pointer resolves in the original bundle.
5. The Proof tab shows status-coded checks with pointers.
6. A tampered capture digest is rejected by CLI and API.
7. The dashboard has no horizontal overflow at a 390 px viewport.
8. No disposable Docker containers remain after tests.

See [docs/BUILD_LOG.md](BUILD_LOG.md) for measured results from each build.
