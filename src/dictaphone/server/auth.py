"""Access control.

``auth`` in the config decides whether a token is required:

* ``auto`` (default): only when the bind address is not loopback;
* ``token``: always. Use this behind a reverse proxy, where the process is
  bound to loopback but the proxy is reachable from the network;
* ``off``: never. Only for a loopback bind on a single-user machine.

Programs send ``Authorization: Bearer <token>``. Browsers cannot attach that
header to page loads, ``<audio>``, or ``EventSource``, so ``/login`` trades the
token for an HttpOnly, SameSite=Strict cookie. The cookie holds an HMAC of the
token, not the token itself, and stops working when the token changes.
"""

from __future__ import annotations

import hashlib
import hmac
import secrets
from dataclasses import replace

from dictaphone.core.config import Config, save_config

_LOOPBACK = {"127.0.0.1", "::1", "localhost"}
COOKIE_NAME = "dictaphone_auth"
_COOKIE_CONTEXT = b"dictaphone-panel-cookie-v1"


def is_loopback(host: str) -> bool:
    return host.strip("[]").lower() in _LOOPBACK


def auth_required(config: Config) -> bool:
    """True when requests must carry the token (header or panel cookie)."""
    if config.auth == "token":
        return True
    if config.auth == "off":
        return False
    return not is_loopback(config.host)


def token_matches(provided: str, expected: str) -> bool:
    """Constant-time comparison. Empty tokens never match."""
    if not provided or not expected or len(provided) != len(expected):
        return False
    return secrets.compare_digest(provided, expected)


def cookie_value(token: str) -> str:
    """Panel cookie for ``token``: an HMAC, so the cookie is not the API token."""
    return hmac.new(token.encode("utf-8"), _COOKIE_CONTEXT, hashlib.sha256).hexdigest()


def cookie_matches(provided: str, token: str) -> bool:
    if not provided or not token:
        return False
    return secrets.compare_digest(provided, cookie_value(token))


def ensure_remote_token(config: Config) -> tuple[Config, bool]:
    """Generate and save a token the first time one is required.

    Returns the config and whether a new token was just created (print it once).
    """
    if not auth_required(config) or config.token:
        return config, False
    updated = replace(config, token=secrets.token_urlsafe(32))
    save_config(updated)
    return updated, True
