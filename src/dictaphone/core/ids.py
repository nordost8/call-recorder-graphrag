"""Session id checks. Ids are also directory names, so they cannot carry a path."""

from __future__ import annotations

import re

_SESSION_ID = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,80}$")


def valid_session_id(value: str) -> bool:
    """True when ``value`` is safe to use as a single path component."""
    return _SESSION_ID.fullmatch(value) is not None
