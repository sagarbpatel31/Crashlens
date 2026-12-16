"""Exact, timezone-aware arithmetic for Docker and supervisor timestamps."""
import re
from datetime import datetime, timedelta, timezone

_EPOCH = datetime(1970, 1, 1, tzinfo=timezone.utc)
_SECOND = 1_000_000_000
_STAMP = re.compile(
    r"([0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2})"
    r"(?:\.([0-9]{1,9}))?(Z|[+-](?:[01][0-9]|2[0-3]):[0-5][0-9])"
)
MAX_EPOCH_NS = 253402300799999999999


def epoch_ns(value: str) -> int:
    match = _STAMP.fullmatch(value)
    if not match or match[3] == "-00:00":
        raise ValueError("expected RFC3339 timestamp with a known offset and up to 9 fractional digits")
    instant = datetime.fromisoformat(match[1] + match[3].replace("Z", "+00:00"))
    delta = instant - _EPOCH
    ns = (delta.days * 86400 + delta.seconds) * _SECOND
    ns += int((match[2] or "").ljust(9, "0"))
    if not 0 <= ns <= MAX_EPOCH_NS:
        raise ValueError("timestamp outside supported UTC range (1970–9999)")
    return ns


def utc_stamp(ns: int) -> str:
    seconds, fraction = divmod(ns, _SECOND)
    stamp = (_EPOCH + timedelta(seconds=seconds)).isoformat(timespec="seconds")
    return f"{stamp[:-6]}.{fraction:09d}Z"
