"""Bearer-token gate. Loopback binds stay open; any other bind requires a token."""

from __future__ import annotations

import secrets
from dataclasses import replace

from dictaphone.core.config import Config, save_config

_LOOPBACK = {"127.0.0.1", "::1", "localhost"}


def auth_required(host: str) -> bool:
    """True when the server bind address is not a loopback address."""
    return host.strip("[]").lower() not in _LOOPBACK


def token_matches(provided: str, expected: str) -> bool:
    """Constant-time comparison. Empty tokens never match."""
    if not provided or not expected or len(provided) != len(expected):
        return False
    return secrets.compare_digest(provided, expected)


def ensure_remote_token(config: Config) -> tuple[Config, bool]:
    """Generate and save a token the first time the bind is not loopback.

    Returns the config and whether a new token was just created (print it once).
    """
    if not auth_required(config.host) or config.token:
        return config, False
    updated = replace(config, token=secrets.token_urlsafe(32))
    save_config(updated)
    return updated, True
