"""Capture isolated Linux worker executions. Run from the repository root."""
import json
import subprocess
import time
import uuid
from datetime import datetime, timezone
from pathlib import Path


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
    audit = []

    def record(kind):
        audit.append({"kind": kind, "at": datetime.now(timezone.utc).isoformat()})

    try:
        check_limits(inspect(cid, "HostConfig"), mb)
        docker("start", cid)
        start = time.monotonic()
        while inspect(cid, "State.Running"):
            if time.monotonic() - start >= deadline:
                record("deadline_expired")
                docker("kill", "--signal=KILL", cid)
                record("stop_acknowledged")
                break
            time.sleep(0.1)
        docker("wait", cid, timeout=10)
        state = inspect(cid, "State")
        # Docker's kill event uses daemon time. The CLI acknowledgement can
        # arrive after exit and must never substitute for the signal timestamp.
        raw = docker("events", "--since", state["StartedAt"], "--until",
                     state["FinishedAt"], "--filter", "container=" + cid,
                     "--filter", "event=kill", "--format", "{{json .}}")
        signals = []
        for line in raw.splitlines():
            event = json.loads(line)
            if event["Actor"]["ID"] == cid:
                signals.append({"time_ns": event["timeNano"],
                                "signal": event["Actor"]["Attributes"].get("signal")})
        logs = []
        for line in docker("logs", "--timestamps", cid).splitlines():
            stamp, data = line.split(" ", 1)
            logs.append({"at": stamp, **json.loads(data)})
        return {"version": 1, "run_id": run, "container_id": cid, "image": image,
                "input": "96x1MiB-byte-index-v1", "memory_mb": mb, "deadline_s": deadline,
                "runtime": {k: state.get(k) for k in
                            ("StartedAt", "FinishedAt", "ExitCode", "OOMKilled")},
                "worker": logs, "supervisor": audit, "signals": signals}
    finally:
        docker("rm", "-f", cid)


def main():
    info = json.loads(docker("info", "--format", "{{json .}}"))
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
        (dest / (label + ".json")).write_text(json.dumps(bundle, indent=2))
        print(label, bundle["runtime"], bundle["signals"], flush=True)


if __name__ == "__main__":
    main()
