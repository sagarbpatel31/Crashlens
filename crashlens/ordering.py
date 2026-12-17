"""Clock-aware deadline ordering shared by analysis and lab calibration."""
from dataclasses import dataclass


def _field(item, name):
    return item[name] if isinstance(item, dict) else getattr(item, name)


def clock_offset_bounds(probes):
    """Intersect daemon-minus-host offset intervals; no symmetry assumption."""
    if not probes:
        return 0, 0, False
    lows = [_field(p, "daemon_time_ns") - _field(p, "host_after_ns") for p in probes]
    highs = [_field(p, "daemon_time_ns") - _field(p, "host_before_ns") for p in probes]
    low, high = max(lows), min(highs)
    if low > high:
        return None, None, True
    return low, high, False


@dataclass(frozen=True)
class OrderAssessment:
    chain: bool
    problem: str | None
    uncertain: bool
    clock_conflict: bool
    offset_low: int | None
    offset_high: int | None


def assess_deadline_order(start, end, expiry, ack, kills, probes):
    """Require the full stop chain to hold for every offset allowed by probes."""
    clock_low, clock_high, clock_conflict = clock_offset_bounds(probes)
    lifetime_ok = start is not None and end is not None and start < end
    if start is not None and end is not None and not lifetime_ok:
        return OrderAssessment(False, "Runtime start is not before runtime finish.",
                               False, clock_conflict, clock_low, clock_high)
    if len(expiry) > 1 or len(ack) > 1 or len(kills) > 1:
        return OrderAssessment(
            False,
            "Multiple expiry, acknowledgement or SIGKILL records cannot be paired unambiguously in v1.",
            False, clock_conflict, clock_low, clock_high)
    if lifetime_ok and any(not start <= ns < end for ns in kills):
        return OrderAssessment(
            False,
            "Terminal records fall outside the expected order; clock skew or misattribution is possible.",
            False, clock_conflict, clock_low, clock_high)
    if clock_conflict and (expiry or ack):
        return OrderAssessment(False, "Clock probes disagree; clock skew or misattribution prevents establishing terminal ordering.",
                               False, True, None, None)
    if clock_conflict:
        return OrderAssessment(False, None, False, True, None, None)
    if any(a < e for a in ack for e in expiry):
        return OrderAssessment(False, "Stop acknowledgement precedes deadline expiry.",
                               False, clock_conflict, clock_low, clock_high)
    if not lifetime_ok:
        return OrderAssessment(False, None, False, clock_conflict, clock_low, clock_high)
    base_low, base_high = (clock_low, clock_high) if probes else (0, 0)
    low, high = base_low, base_high
    for event_ns in expiry:
        low = max(low, start - event_ns + 1)
        high = min(high, end - event_ns - 1)
    for event_ns in ack:
        low = max(low, start - event_ns + 1)
    for expiry_ns in expiry:
        for signal_ns in kills:
            high = min(high, signal_ns - expiry_ns)
    for signal_ns in kills:
        for ack_ns in ack:
            low = max(low, signal_ns - ack_ns)
    if low > high:
        return OrderAssessment(
            False,
            "Terminal records cannot be reconciled within measured clock bounds; clock skew or misattribution is possible.",
            False, clock_conflict, clock_low, clock_high)
    if probes and (low > base_low or high < base_high):
        return OrderAssessment(False, None, True, clock_conflict, clock_low, clock_high)
    return OrderAssessment(bool(expiry and kills and ack), None, False, clock_conflict, clock_low, clock_high)
