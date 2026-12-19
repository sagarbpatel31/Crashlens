# CrashLens Demo Script

A complete demo works without Docker and without a Fireworks key. Use the
explicitly labeled synthetic fixtures for the offline path, then show real
measured captures or the Docker lab when available.

## Setup

```sh
python3 -m venv .venv
source .venv/bin/activate
python -m pip install -r requirements.txt
python -m uvicorn crashlens.api:app --host 127.0.0.1 --port 8765
```

Open <http://127.0.0.1:8765/>.

## 1. Evidence-based verdict — 45 seconds

1. Choose **OOM kill** under **Analyze a capture** and click **Load synthetic demo**.
2. Point out:
   - verdict `OOM`;
   - exit 137 and `OOMKilled=true` citations;
   - the cited Docker OOM event;
   - the **Proof** tab showing exit 137, OOM attribution, and no competing stop evidence;
   - the synthetic-fixture banner, so nobody mistakes it for measured data.
3. Say: “The verdict is deterministic. The model does not decide it.”

## 2. Counterfactual proof — 45 seconds

1. Open **Citations**.
2. Remove `/runtime/OOMKilled`. The verdict stays `OOM` because the OOM event still
   corroborates it.
3. Remove `/oom_events/0` as well. The verdict becomes `insufficient_evidence`.
4. Restore the evidence or click **Reset removals**.
5. Say: “This is why we show evidence, not just a label. Remove the proof and the
   conclusion stops holding.”

## 3. Same exit 137, different cause — 60 seconds

1. Save the OOM run.
2. Choose **Deadline termination**, load it, and save it.
3. Under **Compare saved runs**, select OOM on the left and Deadline on the right,
   then click **Compare runs**.
4. Highlight the summary:

   > Both executions exited 137 with the same worker warning, but classify differently: left is oom and right is deadline.

5. Show the deltas: `oom_killed`, signal count, supervisor events, and OOM events.
6. Click **Open incident** to return to either report.

## 4. Fireworks briefing — 30 seconds (optional)

If `FIREWORKS_API_KEY` is configured:

1. Open an incident and click **Generate briefing**.
2. Show the fixed-verdict label, model, latency, summary, remediation checklist,
   caveats, and grounded evidence pointers.
3. Say: “Fireworks makes the result fast to act on, but the verdict and citations
   remain deterministic and validated.”

Without a key, show the disabled control and explain that deterministic analysis
still works.

## 5. Export and real evidence — 30 seconds

1. Click **Download report** to save the Markdown handoff.
2. If a real capture is available, upload `runs/<id>/deadline.json` and show the
   provenance hash, clock probes, and limitations.
3. For a live Docker calibration:

```sh
python lab.py
python verify.py runs/<printed-id>
CRASHLENS_EXTENDED=1 python lab.py
```

Explain that calibration `CHECK` means investigate; host/VM clock skew can cause
abstention instead of a fabricated verdict.

## CLI backup

```sh
python -m crashlens frontend/sample-deadline.json
python -m crashlens frontend/sample-deadline.json --without /signals/0
python -m crashlens frontend/sample-oom.json --compare-with frontend/sample-deadline.json
```

## Judge talking points

- **Problem:** exit codes and warning text are insufficient to distinguish OOM
  from deadline termination.
- **Insight:** capture multiple independent clocks and evidence streams, then
  abstain when they cannot prove a cause.
- **Proof:** every verdict has JSON Pointer citations and a timeline; removing
  evidence changes the conclusion.
- **AI boundary:** Fireworks accelerates explanation and remediation, not
  diagnosis.
- **Reproducibility:** strict schemas, capture hashes, deterministic rules,
  synthetic fixtures clearly labeled, real Docker calibration.
