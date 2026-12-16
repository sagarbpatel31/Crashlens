"""Deterministic, abstention-first rules for one recorded execution."""
from .ordering import assess_deadline_order, clock_offset_bounds
from .schemas import Citation, IncidentBundle, Investigation, TimelineEntry, Verdict, WorkerComplete
from .timebase import epoch_ns, utc_stamp
from .workload import EXPECTED_OUTPUT

OOM_EMISSION_GRACE_NS = 1_000_000_000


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
    for i, event in enumerate(bundle.oom_events):
        add(event.time_ns, "docker_daemon", "oom", f"/oom_events/{i}/time_ns")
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
    oom_events = [(i, e.time_ns) for i, e in enumerate(bundle.oom_events)]
    in_window_oom = [(i, ns) for i, ns in oom_events
                     if lifetime_ok and start <= ns <= end + OOM_EMISSION_GRACE_NS]
    in_window_oom_facts = [_cite(f"/oom_events/{i}",
                                 "Docker recorded an OOM event within the runtime or post-exit emission window.")
                          for i, _ in in_window_oom]
    clock_low, clock_high, clock_conflict = clock_offset_bounds(bundle.clock_probes)
    clock_facts = []
    for i, probe in enumerate(bundle.clock_probes):
        low = probe.daemon_time_ns - probe.host_after_ns
        high = probe.daemon_time_ns - probe.host_before_ns
        clock_facts.append(_cite(f"/clock_probes/{i}",
                                 f"{probe.phase} probe bounds daemon-minus-host offset to [{low}, {high}] ns."))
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
    if clock_conflict:
        limitations.append(_cite("/clock_probes", "Clock probes disagree; host/daemon offset bounds are empty."))
    if oom_events and runtime is not None and not lifetime_ok:
        limitations.append(_cite("/oom_events", "OOM event timing cannot be bounded without a runtime window."))
    elif oom_events and lifetime_ok and not in_window_oom:
        limitations.append(_cite("/oom_events", "Docker OOM event falls outside the runtime and post-exit emission window; ordering is unreliable."))

    assessment = assess_deadline_order(
        start, end, [ns for _, ns in expiry], [ns for _, ns in ack],
        [ns for _, ns in kills], bundle.clock_probes,
    )
    order_problem = assessment.problem
    offset_uncertain = assessment.uncertain
    chain = assessment.chain
    if offset_uncertain:
        limitations.append(_cite("/clock_probes",
                                 "Measured host/daemon offset uncertainty overlaps the required deadline ordering."))

    if order_problem:
        limitations.extend(bounds + expiry_facts + kill_facts + ack_facts)
    chain_facts = bounds + expiry_facts + kill_facts + ack_facts + (clock_facts if bundle.clock_probes else [])
    completions = [(i, event) for i, event in enumerate(bundle.worker) if isinstance(event, WorkerComplete)]
    completion_claims = {(event.records, event.checksum.lower()) for _, event in completions}
    completion_facts = [_cite(f"/worker/{i}", f"Worker reported {event.records} records and checksum {event.checksum.lower()}.")
                        for i, event in completions]
    oom_confirmed = oom is True or (oom is None and bool(in_window_oom))
    oom_conflict = oom is False and bool(in_window_oom)

    def report(verdict, reason, next_check, facts):
        return Investigation(run_id=bundle.run_id, container_id=bundle.container_id,
                             verdict=verdict, reason=reason, next_check=next_check,
                             citations=facts, timeline=_timeline(bundle), limitations=limitations)

    if exit_code == 137 and chain and (oom is True or in_window_oom):
        return report(Verdict.CONFLICTING, "Runtime OOM evidence and a corroborated deadline stop both explain exit 137.",
                      "Compare kernel or cgroup OOM timing with the supervisor request and daemon signal.",
                      exit_fact + oom_fact + in_window_oom_facts + chain_facts)
    if exit_code == 137 and oom_conflict:
        return report(Verdict.CONFLICTING, "Runtime OOM attribution is false while Docker recorded an in-window OOM event.",
                      "Confirm the OOM event belongs to this execution and reconcile the runtime state.",
                      exit_fact + oom_fact + in_window_oom_facts)
    if exit_code == 0 and (oom is True or in_window_oom or expiry or kills or ack):
        conflict_facts = exit_fact + (oom_fact if oom is True else [])
        conflict_facts += in_window_oom_facts + expiry_facts + kill_facts + ack_facts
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
    if exit_code == 137 and oom_confirmed and expiry:
        return report(Verdict.CONFLICTING,
                      "Runtime OOM evidence and a deadline-expiry request both appear in the execution.",
                      "Correlate cgroup OOM timing with the expiry and daemon signal before selecting a cause.",
                      exit_fact + oom_fact + in_window_oom_facts + expiry_facts + kill_facts + ack_facts)
    if offset_uncertain and expiry and kills and ack:
        return report(Verdict.INSUFFICIENT,
                      "Clock uncertainty overlaps the required deadline ordering; the stop chain cannot be established.",
                      "Capture tighter clock-offset probes or use a shared-clock supervisor before re-evaluating.",
                      exit_fact + oom_fact + chain_facts)
    if exit_code == 137 and chain:
        return report(Verdict.DEADLINE, "Expiry preceded an in-window SIGKILL, the stop was acknowledged, and the runtime reported exit 137.",
                      "Check startup and workload timing before changing the deadline.", exit_fact + oom_fact + chain_facts)
    if exit_code == 137 and oom_confirmed and not (kills or ack):
        reason = ("The runtime attributes the exit-137 termination to OOM." if oom is True
                  else "Docker recorded an in-window OOM event for the exit-137 termination.")
        return report(Verdict.OOM, reason,
                      "Inspect cgroup memory events, peak usage and the configured memory limit.",
                      exit_fact + oom_fact + in_window_oom_facts)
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
                  exit_fact + oom_fact + in_window_oom_facts + expiry_facts + ack_facts + kill_facts)
