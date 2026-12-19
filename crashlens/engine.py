"""Deterministic, abstention-first rules for one recorded execution."""
from .ordering import assess_deadline_order, clock_offset_bounds
from .schemas import (Citation, DecisionCheck, IncidentBundle, Investigation, TimelineEntry,
                      Verdict, WorkerComplete)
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

    def _build_checks(verdict):
        checks = []

        def add(name, label, status, observation, pointers=()):
            checks.append(DecisionCheck(name=name, label=label, status=status,
                                        observation=observation, pointers=list(pointers)))

        exit_pointers = ["/runtime/ExitCode"] if runtime is not None else []
        if exit_code is None:
            add("exit_code", "Runtime exit code", "missing", "Runtime exit code is unavailable.", exit_pointers)
        elif exit_code == 137 and verdict in (Verdict.OOM, Verdict.DEADLINE):
            add("exit_code", "Runtime exit code", "pass", "Exit code 137 is present.", exit_pointers)
        elif exit_code == 0 and verdict is Verdict.HEALTHY:
            add("exit_code", "Runtime exit code", "pass", "Exit code 0 is present.", exit_pointers)
        elif verdict is Verdict.CONFLICTING:
            add("exit_code", "Runtime exit code", "conflict",
                f"Exit code {exit_code} conflicts with another terminal observation.", exit_pointers)
        elif verdict is Verdict.INSUFFICIENT and exit_code in (0, 137):
            add("exit_code", "Runtime exit code", "pass",
                f"Exit code {exit_code} is present, but other decisive evidence is missing.", exit_pointers)
        else:
            add("exit_code", "Runtime exit code", "fail",
                f"Exit code {exit_code} does not satisfy a supported verdict.", exit_pointers)

        if verdict is Verdict.OOM:
            if oom is True:
                add("oom_attribution", "OOM attribution", "pass", "Runtime OOM attribution is true.",
                    ["/runtime/OOMKilled"])
            elif in_window_oom:
                add("oom_event", "OOM event", "pass", "Docker recorded an in-window OOM event.",
                    [f"/oom_events/{i}" for i, _ in in_window_oom])
            else:
                add("oom_attribution", "OOM attribution", "missing" if oom is None else "fail",
                    "No affirmative OOM attribution is available.", ["/runtime/OOMKilled"])
            stop_pointers = ([f"/supervisor/{i}/at" for i, _ in expiry]
                             + [f"/signals/{i}" for i, _ in kills]
                             + [f"/supervisor/{i}/at" for i, _ in ack])
            if expiry or kills or ack:
                add("competing_stop", "Competing stop evidence", "conflict",
                    "Stop evidence is also present.", stop_pointers)
            else:
                add("competing_stop", "Competing stop evidence", "pass",
                    "No deadline expiry, SIGKILL or stop acknowledgement was observed.")
        elif verdict is Verdict.DEADLINE:
            if oom is False:
                add("oom_attribution", "OOM attribution", "pass", "Runtime OOM attribution is false.",
                    ["/runtime/OOMKilled"])
            elif oom is None:
                add("oom_attribution", "OOM attribution", "missing",
                    "OOM attribution is unavailable; the deadline chain is independently supported.",
                    ["/runtime/OOMKilled"])
            else:
                add("oom_attribution", "OOM attribution", "conflict", "Runtime OOM attribution is true.",
                    ["/runtime/OOMKilled"])
            add("deadline_expiry", "Deadline expiry",
                "pass" if len(expiry) == 1 else ("missing" if not expiry else "conflict"),
                "Deadline expiry was recorded." if len(expiry) == 1 else (
                    "No deadline expiry was recorded." if not expiry else "Multiple deadline expiry records exist."),
                [f"/supervisor/{i}/at" for i, _ in expiry])
            add("sigkill", "SIGKILL signal 9",
                "pass" if len(kills) == 1 else ("missing" if not kills else "conflict"),
                "Docker recorded signal 9." if len(kills) == 1 else (
                    "No signal 9 event was recorded." if not kills else "Multiple signal 9 events exist."),
                [f"/signals/{i}" for i, _ in kills])
            add("stop_ack", "Stop acknowledgement",
                "pass" if len(ack) == 1 else ("missing" if not ack else "conflict"),
                "Stop acknowledgement was recorded." if len(ack) == 1 else (
                    "No stop acknowledgement was recorded." if not ack else "Multiple acknowledgements exist."),
                [f"/supervisor/{i}/at" for i, _ in ack])
            ordering_status = "pass" if chain else ("uncertain" if offset_uncertain else "fail")
            if chain and bundle.clock_probes:
                ordering_observation = "The stop chain holds for every clock offset allowed by the probes."
            elif chain:
                ordering_observation = "The raw daemon and host timestamps satisfy the stop chain."
            else:
                ordering_observation = (
                    "Measured clock uncertainty overlaps the required stop ordering." if offset_uncertain else
                    (order_problem or "The stop chain is incomplete.")
                )
            add("ordering", "Deadline ordering", ordering_status, ordering_observation,
                [f"/clock_probes/{i}" for i in range(len(bundle.clock_probes))] if bundle.clock_probes else
                [f"/supervisor/{i}/at" for i, _ in expiry] + [f"/signals/{i}" for i, _ in kills])
        elif verdict is Verdict.HEALTHY:
            add("oom_attribution", "OOM attribution", "pass" if oom is not True else "conflict",
                "Runtime OOM attribution is not true." if oom is not True else "Runtime OOM attribution is true.",
                ["/runtime/OOMKilled"])
            add("failure_evidence", "Failure evidence",
                "pass" if not (expiry or kills or ack or in_window_oom) else "conflict",
                "No failure or stop evidence was observed." if not (expiry or kills or ack or in_window_oom)
                else "Failure or stop evidence conflicts with healthy completion.")
            expected = EXPECTED_OUTPUT.get(bundle.input)
            completion_pointers = [f"/worker/{i}" for i, _ in completions]
            if expected is None:
                add("completion_contract", "Output contract", "missing",
                    "No expected output contract is registered for the declared input.",
                    ["/input"] if bundle.input else [])
            elif completions and completion_claims == {(expected.records, expected.checksum)}:
                add("completion_contract", "Output contract", "pass",
                    "Worker completion count and checksum match the expected contract.",
                    completion_pointers + ["/input"])
            elif completions:
                add("completion_contract", "Output contract", "fail",
                    "Worker completion does not match the expected count and checksum.",
                    completion_pointers + ["/input"])
            else:
                add("completion_contract", "Output contract", "missing",
                    "No worker completion record was captured.", ["/input"] if bundle.input else [])
        elif verdict is Verdict.CONFLICTING:
            conflict_pointers = []
            if oom is True and chain:
                conflict_pointers = ["/runtime/OOMKilled"] + [f"/signals/{i}" for i, _ in kills]
                add("oom_deadline_conflict", "OOM vs deadline", "conflict",
                    "Runtime OOM attribution and a complete deadline chain coexist.", conflict_pointers)
            if exit_code == 137 and oom_conflict:
                add("oom_event_conflict", "OOM event conflict", "conflict",
                    "Runtime OOM attribution is false while Docker recorded an in-window OOM event.",
                    ["/runtime/OOMKilled"] + [f"/oom_events/{i}" for i, _ in in_window_oom])
            if exit_code == 0 and (oom is True or in_window_oom or expiry or kills or ack):
                add("exit_zero_conflict", "Exit zero conflict", "conflict",
                    "Exit zero conflicts with failure evidence.", exit_pointers)
            if len(completion_claims) > 1:
                add("completion_conflict", "Completion conflict", "conflict",
                    "Worker reported incompatible completion claims.",
                    [f"/worker/{i}" for i, _ in completions])
            if exit_code == 137 and oom_confirmed and expiry and not (oom is True and chain):
                add("oom_deadline_conflict", "OOM vs deadline", "conflict",
                    "OOM evidence and a deadline-expiry request coexist.",
                    ["/runtime/OOMKilled"] + [f"/supervisor/{i}/at" for i, _ in expiry])
            if len(checks) == 1:
                add("conflicting_evidence", "Conflicting evidence", "conflict",
                    "Multiple affirmative observations cannot both explain this execution.")
        else:
            if oom is None:
                add("oom_attribution", "OOM attribution", "missing",
                    "Runtime OOM attribution is unavailable.", ["/runtime/OOMKilled"])
            elif oom is True:
                add("oom_attribution", "OOM attribution", "fail",
                    "OOM attribution alone is insufficient because terminal evidence prevents an OOM verdict.",
                    ["/runtime/OOMKilled"])
            elif not in_window_oom:
                add("oom_attribution", "OOM attribution", "fail",
                    "Runtime OOM attribution is false and no in-window OOM event was recorded.",
                    ["/runtime/OOMKilled"])
            if expiry or kills or ack:
                add("deadline_expiry", "Deadline expiry",
                    "pass" if len(expiry) == 1 else ("missing" if not expiry else "conflict"),
                    "Deadline expiry was recorded." if len(expiry) == 1 else (
                        "No deadline expiry was recorded." if not expiry else "Multiple deadline expiry records exist."),
                    [f"/supervisor/{i}/at" for i, _ in expiry])
                add("sigkill", "SIGKILL signal 9",
                    "pass" if len(kills) == 1 else ("missing" if not kills else "conflict"),
                    "Docker recorded signal 9." if len(kills) == 1 else (
                        "No signal 9 event was recorded." if not kills else "Multiple signal 9 events exist."),
                    [f"/signals/{i}" for i, _ in kills])
                add("stop_ack", "Stop acknowledgement",
                    "pass" if len(ack) == 1 else ("missing" if not ack else "conflict"),
                    "Stop acknowledgement was recorded." if len(ack) == 1 else (
                        "No stop acknowledgement was recorded." if not ack else "Multiple acknowledgements exist."),
                    [f"/supervisor/{i}/at" for i, _ in ack])
                add("ordering", "Deadline ordering",
                    "uncertain" if offset_uncertain else ("fail" if order_problem else "missing"),
                    "Measured clock uncertainty overlaps the required stop ordering." if offset_uncertain else
                    (order_problem or "The deadline stop chain is incomplete."),
                    ([f"/clock_probes/{i}" for i in range(len(bundle.clock_probes))]
                     if bundle.clock_probes else
                     [f"/supervisor/{i}/at" for i, _ in expiry] + [f"/signals/{i}" for i, _ in kills]))
            if exit_code == 0:
                expected = EXPECTED_OUTPUT.get(bundle.input)
                completion_pointers = [f"/worker/{i}" for i, _ in completions]
                if expected is None:
                    add("completion_contract", "Output contract", "missing",
                        "No expected output contract is registered for the declared input.")
                elif not completions:
                    add("completion_contract", "Output contract", "missing",
                        "No worker completion record was captured.", completion_pointers)
                elif completion_claims != {(expected.records, expected.checksum)}:
                    add("completion_contract", "Output contract", "fail",
                        "Worker completion does not match the expected count and checksum.",
                        completion_pointers + ["/input"])
            if len(checks) == 1:
                add("decisive_evidence", "Decisive evidence", "missing",
                    "No supported verdict or verified completion was established.")
        return checks

    def report(verdict, reason, next_check, facts):
        return Investigation(run_id=bundle.run_id, container_id=bundle.container_id,
                             verdict=verdict, reason=reason, next_check=next_check,
                             citations=facts, timeline=_timeline(bundle), limitations=limitations,
                             checks=_build_checks(verdict))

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
