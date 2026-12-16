"""Capture isolated Linux worker executions. Run from the repository root."""
import http.client
import json
import os
import socket
import subprocess
import sys
import time
import urllib.parse
import uuid
from datetime import datetime, timezone
from pathlib import Path

from pydantic import TypeAdapter

from crashlens.provenance import bundle_sha256
from crashlens.schemas import IncidentBundle, OomEvent, SignalEvent, WorkerEvent
from crashlens.timebase import epoch_ns, utc_stamp

_WORKER_EVENT = TypeAdapter(WorkerEvent)
_COMMAND_FAILURE = (subprocess.SubprocessError, OSError)
_PROBE_FAILURE = (OSError, ValueError, KeyError, subprocess.SubprocessError, http.client.HTTPException)


def docker(*args, timeout=20):
    return subprocess.check_output(["docker", *args], text=True, timeout=timeout).strip()


def inspect(cid, field):
    return json.loads(docker("inspect", "--format", "{{json ." + field + "}}", cid))


def check_limits(config, mb):
    limit = mb * 1048576
    if config.get("Memory") != limit or config.get("MemorySwap") != limit:
        raise RuntimeError("Container limits differ from requested settings")


def daemon_endpoint():
    """Resolve the active Docker endpoint for low-latency clock probes."""
    configured = os.environ.get("DOCKER_HOST")
    if configured:
        return configured
    try:
        return json.loads(docker("context", "inspect", "--format", "{{json .Endpoints.docker.Host}}"))
    except _COMMAND_FAILURE:
        return None


class _UnixConnection(http.client.HTTPConnection):
    def __init__(self, path):
        super().__init__("localhost", timeout=5)
        self.path = path

    def connect(self):
        self.sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        self.sock.settimeout(5)
        self.sock.connect(self.path)


def daemon_info(endpoint):
    """Read /info over the active endpoint; CLI fallback has wider latency."""
    if endpoint and endpoint.startswith("unix://"):
        connection = _UnixConnection(endpoint[len("unix://"):])
        try:
            connection.request("GET", "/info")
            response = connection.getresponse()
            body = response.read()
            if response.status != 200:
                raise RuntimeError(f"Docker /info returned {response.status}")
            return json.loads(body)
        finally:
            connection.close()
    if endpoint and endpoint.startswith(("tcp://", "http://")):
        parsed = urllib.parse.urlparse("http://" + endpoint.split("://", 1)[1])
        connection = http.client.HTTPConnection(parsed.hostname, parsed.port or 2375, timeout=5)
        try:
            connection.request("GET", "/info")
            response = connection.getresponse()
            body = response.read()
            if response.status != 200:
                raise RuntimeError(f"Docker /info returned {response.status}")
            return json.loads(body)
        finally:
            connection.close()
    return json.loads(docker("info", "--format", "{{json .}}"))


def measure_clock_probe(scope, phase, endpoint):
    """Bound daemon-minus-host clock offset without assuming symmetric latency."""
    before = time.time_ns()
    try:
        info = daemon_info(endpoint)
        daemon = epoch_ns(info["SystemTime"])
    except _PROBE_FAILURE:
        return None
    after = time.time_ns()
    return {**scope, "phase": phase, "host_before_ns": before,
            "daemon_time_ns": daemon, "host_after_ns": after}


def environment_from_info(info):
    """Extract stable engine provenance; return None if required fields are absent."""
    try:
        return {
            "engine_version": str(info["ServerVersion"]),
            "ostype": str(info["OSType"]),
            "architecture": str(info["Architecture"]),
            "cgroup_version": None if info.get("CgroupVersion") is None else str(info["CgroupVersion"]),
            "memory_limit": info.get("MemoryLimit") if isinstance(info.get("MemoryLimit"), bool) else None,
            "swap_limit": info.get("SwapLimit") if isinstance(info.get("SwapLimit"), bool) else None,
            "cpus": info.get("NCPU") if isinstance(info.get("NCPU"), int) and info.get("NCPU") > 0 else None,
            "memory_bytes": (info.get("MemTotal") if isinstance(info.get("MemTotal"), int)
                             and info.get("MemTotal") > 0 else None),
        }
    except KeyError:
        return None


def capture(image, mb, deadline, environment=None, endpoint=None, image_id=None, worker_mode=None):
    run = uuid.uuid4().hex
    create_args = ["create", "--network=none", "--read-only", "--pids-limit=16",
                   f"--memory={mb}m", f"--memory-swap={mb}m"]
    if worker_mode:
        create_args.extend(["--env", f"CRASHLENS_WORKER_MODE={worker_mode}"])
    create_args.append(image)
    cid = docker(*create_args)
    audit, issues, probes = [], [], []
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

    def probe(phase):
        if endpoint is None:
            return
        measured = measure_clock_probe(scope, phase, endpoint)
        if measured is None:
            issue("clock_probes", "unavailable")
        else:
            probes.append(measured)

    failed = True
    try:
        check_limits(inspect(cid, "HostConfig"), mb)
        probe("before_start")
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
        probe("after_finish")
        signals, oom_events = [], []
        event_until = None
        if state.get("StartedAt") and state.get("FinishedAt"):
            try:
                event_until = utc_stamp(epoch_ns(state["FinishedAt"]) + 1_000_000_000)
            except ValueError:
                event_until = None
        if event_until:
            try:
                raw_events = docker(
                    "events", "--since", state["StartedAt"], "--until", event_until,
                    "--filter", "container=" + cid, "--filter", "event=kill",
                    "--filter", "event=oom", "--format", "{{json .}}",
                ).splitlines()
            except _COMMAND_FAILURE:
                issue("signals", "unavailable")
                issue("oom_events", "unavailable")
                raw_events = []
            for line in raw_events:
                try:
                    event = json.loads(line)
                    action = event["Action"]
                    actor = event["Actor"]
                    if action == "kill":
                        if actor["ID"] != cid:
                            issue("signals", "malformed")
                            continue
                        row = {**scope, "time_ns": event["timeNano"],
                               "signal": actor["Attributes"].get("signal")}
                        SignalEvent.model_validate(row)
                        signals.append(row)
                    elif action == "oom":
                        if actor["ID"] != cid:
                            issue("oom_events", "malformed")
                            continue
                        row = {**scope, "time_ns": event["timeNano"], "action": "oom"}
                        OomEvent.model_validate(row)
                        oom_events.append(row)
                    else:
                        issue("signals", "malformed")
                        issue("oom_events", "malformed")
                except (ValueError, KeyError, TypeError, AttributeError):
                    issue("signals", "malformed")
                    issue("oom_events", "malformed")
        else:
            issue("signals", "unavailable")
            issue("oom_events", "unavailable")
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
                  "oom_events": oom_events, "clock_probes": probes,
                  "collection_issues": issues}
        provenance = {}
        if environment is not None:
            provenance["environment"] = environment
        if image_id:
            provenance["image_id"] = image_id
        if provenance:
            result["provenance"] = provenance
            model = IncidentBundle.model_validate(result)
            model.provenance.capture_sha256 = bundle_sha256(model)
            result = model.model_dump(mode="json")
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
    endpoint = daemon_endpoint()
    environment = environment_from_info(info)
    raw_image = docker("build", "-q", "worker", timeout=240).splitlines()
    if not raw_image:
        raise SystemExit("Docker build returned no image ID.")
    image = raw_image[-1]
    image_id = image if image.startswith("sha256:") else None
    dest = Path("runs") / uuid.uuid4().hex
    dest.mkdir(parents=True)
    print(dest, flush=True)
    trials = [("control", 192, 15, None), ("memory", 48, 15, None),
              ("deadline", 192, 2, None), ("retry", 192, 15, None)]
    if os.environ.get("CRASHLENS_EXTENDED") == "1":
        trials += [("silent137", 192, 15, "silent137"), ("sigterm", 192, 15, "sigterm")]
    for label, mb, deadline, worker_mode in trials:
        bundle = capture(image, mb, deadline, environment=environment,
                         endpoint=endpoint, image_id=image_id, worker_mode=worker_mode)
        path = dest / (label + ".json")
        pending = path.with_suffix(".tmp")
        pending.write_text(json.dumps(bundle, indent=2) + "\n", encoding="utf-8")
        pending.replace(path)
        print(label, bundle["runtime"], bundle["signals"], flush=True)


if __name__ == "__main__":
    main()
