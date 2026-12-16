"""Deterministic, abstention-first rules for one recorded execution."""
from .schemas import Citation, IncidentBundle, Investigation, TimelineEntry, Verdict, WorkerComplete
from .timebase import epoch_ns, utc_stamp
from .workload import EXPECTED_OUTPUT


def _cite(pointer: str, observation: str) -> Citation:
    return Citation(pointer=pointer, observation=observation)


def _timeline(bundle: IncidentBundle) -> list[TimelineEntry]:
    events = []

    def add(ns, clock, kind, pointer):
        events.append((ns, TimelineEntry(at=utc_stamp(ns), clock=clock,
                                         kind=kind, pointer=pointer)))

    if bundle.runtime:
        for field, kind in (("StartedAt", "started"), ("FinishedAt", "finished")):
            stamp = getattr(bundle.runtime, field)
            if stamp is not None:
                add(epoch_ns(stamp), "docker_daemon", kind, f"/runtime/{field}")
    for stream, clock in (("worker", "docker_daemon"), ("supervisor", "supervisor_host")):
        for i, event in enumerate(getattr(bundle, stream)):
            add(epoch_ns(event.at), clock, event.kind, f"/{stream}/{i}/at")
    for i, signal in enumerate(bundle.signals):
        kind = "signal" if signal.signal is None else f"signal_{signal.signal}"
        add(signal.time_ns, "docker_daemon", kind, f"/signals/{i}/time_ns")
    # Stable ties preserve source traversal order; a tie never implies causality.
    return [entry for _, entry in sorted(events, key=lambda event: event[0])]


def analyze(bundle: IncidentBundle) -> Investigation:
    """Analyze a validated capture without modifying it or consulting external state."""
    runtime = bundle.runtime
    exit_code = runtime.ExitCode if runtime else None
    oom = runtime.OOMKilled if runtime else None
    start = epoch_ns(runtime.StartedAt) if runtime and runtime.StartedAt else None
    end = epoch_ns(runtime.FinishedAt) if runtime and runtime.FinishedAt else None
    lifetime_ok = start is not None and end is not None and start < end
    exit_fact = [] if exit_code is None else [_cite("/runtime/ExitCode", f"Exit code {exit_code}.")]
    oom_fact = [] if oom is None else [_cite("/runtime/OOMKilled", f"Runtime OOM attribution: {str(oom).lower()}.")]
    bounds = []
    if start is not None:
        bounds.append(_cite("/runtime/StartedAt", "Recorded runtime start."))
    if end is not None:
        bounds.append(_cite("/runtime/FinishedAt", "Recorded runtime finish."))
    expiry = [(i, epoch_ns(e.at)) for i, e in enumerate(bundle.supervisor) if e.kind == "deadline_expired"]
    ack = [(i, epoch_ns(e.at)) for i, e in enumerate(bundle.supervisor) if e.kind == "stop_acknowledged"]
    kills = [(i, s.time_ns) for i, s in enumerate(bundle.signals) if str(s.signal) == "9"]
    expiry_facts = [_cite(f"/supervisor/{i}/at", "Recorded deadline expiry.") for i, _ in expiry]
    ack_facts = [_cite(f"/supervisor/{i}/at", "Recorded stop acknowledgement.") for i, _ in ack]
    kill_facts = [_cite(f"/signals/{i}", "Docker recorded signal 9.") for i, _ in kills]
    limitations = [_cite(f"/collection_issues/{i}", f"{issue.source}: {issue.code}.")
                   for i, issue in enumerate(bundle.collection_issues)]
    if runtime is not None and not lifetime_ok:
        limitations.append(_cite("/runtime", "Runtime start/finish timestamps are incomplete; ordering was not assessed."))
    if runtime is not None and oom is None:
        limitations.append(_cite("/runtime/OOMKilled", "Runtime OOM attribution is unavailable."))
    if lifetime_ok:
        for i, event in enumerate(bundle.worker):
            if not start <= epoch_ns(event.at) < end:
                limitations.append(_cite(f"/worker/{i}/at",
                                         "Worker log timestamp falls outside the runtime window; ordering is unreliable."))
                break
    order_problem = None
    if start is not None and end is not None and not lifetime_ok:
        order_problem = "Runtime start is not before runtime finish."
    elif len(expiry) > 1 or len(ack) > 1 or len(kills) > 1:
        order_problem = "Multiple expiry, acknowledgement or SIGKILL records cannot be paired unambiguously in v1."
    elif lifetime_ok and (
        any(not start < ns < end for _, ns in expiry)
        or any(not start <= ns < end for _, ns in kills)
        or any(ns <= start for _, ns in ack)
        or (expiry and ack and ack[0][1] < expiry[0][1])
        or (kills and expiry and kills[0][1] < expiry[0][1])
        or (kills and ack and ack[0][1] < kills[0][1])
    ):
        order_problem = "Terminal records fall outside the expected order; clock skew or misattribution is possible."

    if order_problem:
        limitations.extend(bounds + expiry_facts + kill_facts + ack_facts)
    chain = lifetime_ok and not order_problem and bool(expiry and kills and ack)
    chain_facts = bounds + expiry_facts + kill_facts + ack_facts
    completions = [(i, event) for i, event in enumerate(bundle.worker) if isinstance(event, WorkerComplete)]
    completion_claims = {(event.records, event.checksum.lower()) for _, event in completions}
    completion_facts = [_cite(f"/worker/{i}", f"Worker reported {event.records} records and checksum {event.checksum.lower()}.")
                        for i, event in completions]

    def report(verdict, reason, next_check, facts):
        return Investigation(run_id=bundle.run_id, container_id=bundle.container_id,
                             verdict=verdict, reason=reason, next_check=next_check,
                             citations=facts, timeline=_timeline(bundle), limitations=limitations)

    if oom is True and chain and exit_code == 137:
        return report(Verdict.CONFLICTING, "Runtime OOM and a corroborated deadline stop both explain exit 137.",
                      "Compare kernel or cgroup OOM timing with the supervisor request and daemon signal.",
                      exit_fact + oom_fact + chain_facts)
    if exit_code == 0 and (oom is True or expiry or kills or ack):
        conflict_facts = exit_fact + (oom_fact if oom is True else [])
        conflict_facts += expiry_facts + kill_facts + ack_facts
        return report(Verdict.CONFLICTING, "Successful runtime exit conflicts with terminal failure evidence.",
                      "Confirm runtime state and terminal records refer to the same worker process.",
                      conflict_facts)
    if len(completion_claims) > 1:
        return report(Verdict.CONFLICTING, "The worker reports different completion outputs for this execution.",
                      "Check worker log attribution and compare the produced artifact to the expected output.",
                      completion_facts)
    if order_problem:
        return report(Verdict.INSUFFICIENT, order_problem,
                      "Reconcile host and daemon clocks and recover unambiguous terminal records.", chain_facts)
    if exit_code == 137 and oom is True and expiry:
        return report(Verdict.CONFLICTING,
                      "Runtime OOM attribution and a deadline-expiry request both appear in the execution.",
                      "Correlate cgroup OOM timing with the expiry and daemon signal before selecting a cause.",
                      exit_fact + oom_fact + expiry_facts + kill_facts + ack_facts)
    if exit_code == 137 and chain:
        return report(Verdict.DEADLINE, "Expiry preceded an in-window SIGKILL, the stop was acknowledged, and the runtime reported exit 137.",
                      "Check startup and workload timing before changing the deadline.", exit_fact + oom_fact + chain_facts)
    if exit_code == 137 and oom is True and not (kills or ack):
        return report(Verdict.OOM, "The runtime attributes the exit-137 termination to OOM.",
                      "Inspect cgroup memory events, peak usage and the configured memory limit.",
                      exit_fact + oom_fact)
    if exit_code == 0 and not ack:
        expected = EXPECTED_OUTPUT.get(bundle.input)
        if expected is None:
            reason = "No trusted expected output is registered for the declared input."
            next_check = "Identify the input protocol and verify its expected output independently."
        elif not completions:
            reason = "Exit zero was recorded without a worker completion record."
            next_check = "Recover the worker completion log and verify the output artifact."
        elif completion_claims == {(expected.records, expected.checksum)}:
            return report(Verdict.HEALTHY, "Exit zero and the worker's count and checksum match the input contract.",
                          "No incident action indicated; retain the capture as a comparison baseline.",
                          exit_fact + [_cite("/input", "Selects the built-in expected-output contract.")] + completion_facts)
        else:
            reason = "The reported completion does not match the expected count and checksum."
            next_check = "Verify the generated artifact and check the worker input protocol."
        input_fact = [] if bundle.input is None else [_cite("/input", "Declared input protocol.")]
        return report(Verdict.INSUFFICIENT, reason, next_check, exit_fact + input_fact + completion_facts)
    return report(Verdict.INSUFFICIENT, "The observed records do not establish a supported cause or verified completion.",
                  "Recover runtime exit/OOM attribution and correlate supervisor audit with Docker signal events.",
                  exit_fact + oom_fact + expiry_facts + ack_facts + kill_facts)
