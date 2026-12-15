"""Check calibration against the known experiment. Never use as classifier."""
import json
import sys
from datetime import datetime
from pathlib import Path


def timestamp(value):
    return datetime.fromisoformat(value.replace("Z", "+00:00"))


def ordered_stop(bundle):
    audit = bundle["supervisor"]
    if [e["kind"] for e in audit] != ["deadline_expired", "stop_acknowledged"]:
        return False
    start, finish = (timestamp(bundle["runtime"][k]) for k in ("StartedAt", "FinishedAt"))
    expired, ack = (timestamp(e["at"]) for e in audit)
    if len(bundle["signals"]) != 1:
        return False
    signal = bundle["signals"][0]
    at = datetime.fromtimestamp(signal["time_ns"] / 1e9, start.tzinfo)
    return str(signal["signal"]) == "9" and start < expired <= at < finish and at <= ack


def verify(path):
    control, memory, deadline, retry = runs = [
        json.loads((path / f"{name}.json").read_text())
        for name in ("control", "memory", "deadline", "retry")]
    checks = {
        "same image and input": len({(r["image"], r["input"]) for r in runs}) == 1,
        "same warning": all(any(e["kind"] == "warning" for e in r["worker"]) for r in runs),
        "memory attribution": memory["runtime"]["ExitCode"] == 137
        and memory["runtime"]["OOMKilled"] is True and not memory["supervisor"]
        and not memory["signals"],
        "deadline attribution": deadline["runtime"]["ExitCode"] == 137
        and deadline["runtime"]["OOMKilled"] is False and ordered_stop(deadline),
        "only memory setting changed": memory["memory_mb"] < retry["memory_mb"]
        and memory["deadline_s"] == retry["deadline_s"],
        "matching completions": all(r["runtime"]["ExitCode"] == 0 and r["worker"]
            and r["worker"][-1]["kind"] == "complete" and r["worker"][-1]["records"] == 96
            for r in (control, retry))
        and control["worker"][-1]["checksum"] == retry["worker"][-1]["checksum"],
    }
    for name, passed in checks.items():
        print("PASS" if passed else "CHECK", name)
    return all(checks.values())


if __name__ == "__main__":
    sys.exit(0 if verify(Path(sys.argv[1])) else 1)
