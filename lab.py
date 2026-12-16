"""Capture isolated Linux worker executions. Run from the repository root."""
import json
import subprocess
import sys
import time
import uuid
from datetime import datetime, timezone
from pathlib import Path

from pydantic import TypeAdapter

from crashlens.schemas import SignalEvent, WorkerEvent

_WORKER_EVENT = TypeAdapter(WorkerEvent)
_COMMAND_FAILURE = (subprocess.SubprocessError, OSError)


def docker(*args, timeout=20):
    return subprocess.check_output(["docker", *args], text=True, timeout=timeout).strip()


def inspect(cid, field):
    return json.loads(docker("inspect", "--format", "{{json ." + field + "}}", cid))


def check_limits(config, mb):
    limit = mb * 1048576
    if config.get("Memory") != limit or config.get("MemorySwap") != limit:
        raise RuntimeError("Container limits differ from requested settings")


def capture(image, mb, deadline):
    run = uuid.uuid4().hex
    cid = docker("create", "--network=none", "--read-only", "--pids-limit=16",
                 f"--memory={mb}m", f"--memory-swap={mb}m", image)
    audit, issues = [], []
    scope = {"run_id": run, "container_id": cid}

    def record(kind):
        audit.append({**scope, "kind": kind, "at": datetime.now(timezone.utc).isoformat()})

    def issue(source, code):
        entry = {**scope, "source": source, "code": code}
        if entry not in issues:
            issues.append(entry)

    def read(source, *args):
        try:
            return docker(*args).splitlines()
        except _COMMAND_FAILURE:
            issue(source, "unavailable")
            return []

    failed = True
    try:
        check_limits(inspect(cid, "HostConfig"), mb)
        # The budget includes start command latency; no uncounted worker startup.
        start = time.monotonic()
        docker("start", cid)
        while inspect(cid, "State.Running"):
            if time.monotonic() - start >= deadline:
                record("deadline_expired")
                try:
                    docker("kill", "--signal=KILL", cid)
                except _COMMAND_FAILURE:
                    # It may have already exited, or the command may have timed out.
                    issue("supervisor", "stop_unconfirmed")
                else:
                    record("stop_acknowledged")
                break
            time.sleep(min(0.1, max(0, deadline - (time.monotonic() - start))))
        docker("wait", cid, timeout=10)
        state = inspect(cid, "State")
        signals = []
        if state.get("StartedAt") and state.get("FinishedAt"):
            raw_signals = read("signals", "events", "--since", state["StartedAt"], "--until",
                               state["FinishedAt"], "--filter", "container=" + cid,
                               "--filter", "event=kill", "--format", "{{json .}}")
            for line in raw_signals:
                try:
                    event = json.loads(line)
                    actor = event["Actor"]
                    if actor["ID"] != cid:
                        issue("signals", "malformed")
                        continue
                    row = {**scope, "time_ns": event["timeNano"], "signal": actor["Attributes"].get("signal")}
                    SignalEvent.model_validate(row)
                except (ValueError, KeyError, TypeError, AttributeError):
                    issue("signals", "malformed")
                else:
                    signals.append(row)
        else:
            issue("signals", "unavailable")
        logs = []
        for line in read("worker", "logs", "--timestamps", cid):
            try:
                stamp, data = line.split(" ", 1)
                row = {**json.loads(data), **scope, "at": stamp}
                _WORKER_EVENT.validate_python(row)
            except (ValueError, TypeError):
                issue("worker", "malformed")
            else:
                logs.append(row)
        result = {"version": 1, "run_id": run, "container_id": cid, "image": image,
                  "input": "96x1MiB-byte-index-v1", "memory_mb": mb, "deadline_s": deadline,
                  "runtime": {**scope, **{k: state.get(k) for k in
                              ("StartedAt", "FinishedAt", "ExitCode", "OOMKilled")}},
                  "worker": logs, "supervisor": audit, "signals": signals,
                  "collection_issues": issues}
        failed = False
        return result
    finally:
        try:
            docker("rm", "-f", cid)
        except _COMMAND_FAILURE as exc:
            if not failed:
                raise
            print(f"Cleanup also failed for {cid}: {exc}", file=sys.stderr)


def main():
    try:
        info = json.loads(docker("info", "--format", "{{json .}}"))
    except _COMMAND_FAILURE as exc:
        raise SystemExit(f"Docker engine unavailable. Lab skipped: {exc}") from None
    if info.get("OSType") != "linux" or not all(
            info.get(k) is True for k in ("MemoryLimit", "SwapLimit")):
        raise SystemExit("Linux memory and swap controls required. Lab skipped.")
    image = docker("build", "-q", "worker", timeout=240).splitlines()[-1]
    dest = Path("runs") / uuid.uuid4().hex
    dest.mkdir(parents=True)
    print(dest, flush=True)
    for label, mb, deadline in [("control", 192, 15), ("memory", 48, 15),
                                ("deadline", 192, 2), ("retry", 192, 15)]:
        bundle = capture(image, mb, deadline)
        path = dest / (label + ".json")
        pending = path.with_suffix(".tmp")
        pending.write_text(json.dumps(bundle, indent=2) + "\n", encoding="utf-8")
        pending.replace(path)
        print(label, bundle["runtime"], bundle["signals"], flush=True)


if __name__ == "__main__":
    main()
