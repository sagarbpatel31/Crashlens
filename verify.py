"""Check calibration against the known experiment. Never use as classifier."""
import argparse
import sys
from pathlib import Path

from crashlens.__main__ import load_bundle
from crashlens.ordering import assess_deadline_order
from crashlens.timebase import epoch_ns
from crashlens.workload import EXPECTED_OUTPUT


def ordered_stop(bundle):
    runtime = bundle.get("runtime")
    if not runtime or not runtime.get("StartedAt") or not runtime.get("FinishedAt"):
        return False
    start, finish = (epoch_ns(runtime[k]) for k in ("StartedAt", "FinishedAt"))
    expiry = [epoch_ns(e["at"]) for e in bundle["supervisor"] if e["kind"] == "deadline_expired"]
    ack = [epoch_ns(e["at"]) for e in bundle["supervisor"] if e["kind"] == "stop_acknowledged"]
    kills = [s["time_ns"] for s in bundle["signals"] if str(s["signal"]) == "9"]
    if len(expiry) != 1 or len(ack) != 1 or len(kills) != 1:
        return False
    return assess_deadline_order(start, finish, expiry, ack, kills,
                                 bundle.get("clock_probes", [])).chain


def verify(path):
    runs = []
    for name in ("control", "memory", "deadline", "retry"):
        try:
            with (path / f"{name}.json").open("rb") as stream:
                runs.append(load_bundle(stream).model_dump())
        except (OSError, ValueError, RecursionError):
            print(f"CHECK {name}: capture missing or invalid", file=sys.stderr)
            return False
    control, memory, deadline, retry = runs
    expected = EXPECTED_OUTPUT["96x1MiB-byte-index-v1"]
    warnings = [tuple(e["message"] for e in r["worker"] if e["kind"] == "warning") for r in runs]

    def state(run, exit_code, oom):
        runtime = run["runtime"] or {}
        return runtime.get("ExitCode") == exit_code and runtime.get("OOMKilled") is oom

    checks = {
        "distinct runs and containers": len({r["run_id"] for r in runs}) == 4
        and len({r["container_id"] for r in runs}) == 4,
        "no reported collection issues": not any(r["collection_issues"] for r in runs),
        "same image and known input": bool(control["image"])
        and control["input"] == "96x1MiB-byte-index-v1"
        and len({(r["image"], r["input"]) for r in runs}) == 1,
        "same warning": bool(warnings[0]) and len(set(warnings)) == 1,
        "memory attribution": state(memory, 137, True) and not memory["supervisor"] and not memory["signals"],
        "deadline attribution": state(deadline, 137, False) and ordered_stop(deadline),
        "only memory setting changed": bool(memory["memory_mb"] and retry["memory_mb"] and retry["deadline_s"])
        and memory["memory_mb"] < retry["memory_mb"] and memory["deadline_s"] == retry["deadline_s"],
        "only deadline setting changed": bool(deadline["deadline_s"] and control["deadline_s"] and control["memory_mb"])
        and deadline["deadline_s"] < control["deadline_s"] and deadline["memory_mb"] == control["memory_mb"],
        "matching completions": all(state(r, 0, False) and not r["signals"] and not r["supervisor"] and r["worker"]
            and r["worker"][-1]["kind"] == "complete" and r["worker"][-1]["records"] == expected.records
            and r["worker"][-1]["checksum"] == expected.checksum for r in (control, retry)),
    }
    for name, passed in checks.items():
        print("PASS" if passed else "CHECK", name)
    return all(checks.values())


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("run_dir", type=Path)
    sys.exit(0 if verify(parser.parse_args().run_dir) else 1)
