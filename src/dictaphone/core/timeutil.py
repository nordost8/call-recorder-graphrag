"""Local timestamps and short age expressions."""

from __future__ import annotations

import datetime as dt
import re

_AGE = re.compile(r"^(\d+)([dhm])$")


def now_local() -> dt.datetime:
    """Timezone-aware local time."""
    return dt.datetime.now().astimezone()


def now_iso() -> str:
    """Local time as ISO-8601 with seconds precision."""
    return now_local().isoformat(timespec="seconds")


def parse_session_stamp(session_id: str) -> dt.datetime | None:
    """Parse a ``YYYYMMDD_HHMMSS`` prefix into a local datetime."""
    try:
        naive = dt.datetime.strptime(session_id[:15], "%Y%m%d_%H%M%S")
    except ValueError:
        return None
    local = now_local()
    return naive.replace(tzinfo=local.tzinfo)


def new_session_id(when: dt.datetime | None = None) -> str:
    """Session id from a local timestamp, matching v0 folder names."""
    moment = when or now_local()
    return moment.strftime("%Y%m%d_%H%M%S")


def parse_age(text: str) -> dt.timedelta:
    """Parse ``7d``, ``12h``, or ``30m`` into a timedelta."""
    match = _AGE.match(text.strip())
    if match is None:
        raise ValueError(f"invalid age {text!r} (expected Nd, Nh, or Nm)")
    amount = int(match.group(1))
    unit = match.group(2)
    if unit == "d":
        return dt.timedelta(days=amount)
    if unit == "h":
        return dt.timedelta(hours=amount)
    return dt.timedelta(minutes=amount)
