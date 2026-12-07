"""Browser login: trade the API token for a panel cookie.

``GET /login`` shows a one-field form, ``POST /login`` checks the token and
sets the cookie, ``POST /logout`` clears it. Failed attempts are limited per
client address so the token cannot be guessed quickly.
"""

from __future__ import annotations

import html
import time
from collections import deque
from collections.abc import Callable
from urllib.parse import quote

from fastapi import FastAPI, Form, Request
from fastapi.responses import HTMLResponse, RedirectResponse
from starlette.responses import Response

from dictaphone.core.config import Config
from dictaphone.server.auth import COOKIE_NAME, cookie_value, token_matches

PUBLIC_PATHS = frozenset({"/login", "/logout"})
COOKIE_MAX_AGE = 30 * 24 * 3600
_MAX_FAILURES = 10
_WINDOW_S = 600.0


class FailureLimiter:
    """At most ``limit`` failed logins per client in ``window_s`` seconds."""

    def __init__(
        self,
        limit: int = _MAX_FAILURES,
        window_s: float = _WINDOW_S,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self.limit = limit
        self.window_s = window_s
        self._clock = clock
        self._failures: dict[str, deque[float]] = {}

    def blocked(self, client: str) -> bool:
        recent = self._recent(client)
        return len(recent) >= self.limit

    def fail(self, client: str) -> None:
        self._recent(client).append(self._clock())

    def clear(self, client: str) -> None:
        self._failures.pop(client, None)

    def _recent(self, client: str) -> deque[float]:
        queue = self._failures.setdefault(client, deque())
        cutoff = self._clock() - self.window_s
        while queue and queue[0] < cutoff:
            queue.popleft()
        return queue


def safe_next(target: str) -> str:
    """Only same-origin absolute paths; anything else goes to ``/``."""
    if not target.startswith("/") or target.startswith("//") or "\\" in target:
        return "/"
    if target in PUBLIC_PATHS:
        return "/"
    return target


def login_redirect(path: str) -> RedirectResponse:
    return RedirectResponse(f"/login?next={quote(safe_next(path))}", status_code=303)


def render_login(*, next_path: str, error: str = "") -> str:
    message = f'<p class="err" role="alert">{html.escape(error)}</p>' if error else ""
    target = html.escape(safe_next(next_path), quote=True)
    return f"""<!doctype html>
<html lang="uk">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>Dictaphone · вхід</title>
<link rel="icon" href="/favicon.svg">
<style>
:root {{ color-scheme: light dark; --bg:#d5dfe5; --card:#f2f6f8; --ink:#1b2a33;
  --muted:#5a6b75; --accent:#1d7f75; --err:#b3362c; --line:#c3cfd6; }}
@media (prefers-color-scheme: dark) {{ :root {{ --bg:#111a20; --card:#1a252c;
  --ink:#e4ecf0; --muted:#9db0ba; --line:#2c3a42; --accent:#4fb3a6; --err:#f07a6e; }} }}
body {{ margin:0; min-height:100vh; display:grid; place-items:center; background:var(--bg);
  color:var(--ink); font:16px/1.5 system-ui, sans-serif; }}
form {{ background:var(--card); border:1px solid var(--line); border-radius:14px;
  padding:28px; width:min(360px, 90vw); display:grid; gap:12px; }}
h1 {{ margin:0 0 4px; font-size:20px; }}
p {{ margin:0; color:var(--muted); font-size:14px; }}
input {{ font:inherit; padding:10px 12px; border-radius:10px; border:1px solid var(--line);
  background:transparent; color:inherit; }}
input:focus-visible, button:focus-visible {{ outline:2px solid var(--accent); outline-offset:2px; }}
button {{ font:inherit; padding:10px 14px; border:0; border-radius:999px; background:var(--ink);
  color:var(--card); cursor:pointer; }}
.err {{ color:var(--err); }}
</style>
</head>
<body>
<form method="post" action="/login">
  <h1>Dictaphone</h1>
  <p>Цей сервер захищений токеном. / This server requires its access token.</p>
  {message}
  <label for="token">Токен доступу / Access token</label>
  <input id="token" name="token" type="password" autocomplete="current-password" required autofocus>
  <input type="hidden" name="next" value="{target}">
  <button type="submit">Увійти / Sign in</button>
  <p>Токен друкується при першому запуску і лежить у config.toml (<code>token</code>).</p>
</form>
</body>
</html>
"""


def _client(request: Request) -> str:
    return request.client.host if request.client is not None else "unknown"


def _secure(request: Request) -> bool:
    forwarded = request.headers.get("x-forwarded-proto", "").split(",")[0].strip().lower()
    return request.url.scheme == "https" or forwarded == "https"


def register_login(app: FastAPI, current_config: Callable[[], Config]) -> FailureLimiter:
    """Add ``/login`` and ``/logout``. Returns the limiter (tests read it)."""
    limiter = FailureLimiter()

    @app.get("/login", include_in_schema=False)
    def login_page(next: str = "/") -> HTMLResponse:
        return HTMLResponse(render_login(next_path=next))

    @app.post("/login", include_in_schema=False)
    def login_submit(
        request: Request,
        token: str = Form(""),
        next: str = Form("/"),
    ) -> Response:
        client = _client(request)
        if limiter.blocked(client):
            page = render_login(next_path=next, error="Забагато спроб. / Too many attempts.")
            return HTMLResponse(page, status_code=429)
        expected = current_config().token
        if not token_matches(token.strip(), expected):
            limiter.fail(client)
            page = render_login(next_path=next, error="Невірний токен. / Wrong token.")
            return HTMLResponse(page, status_code=401)
        limiter.clear(client)
        response = RedirectResponse(safe_next(next), status_code=303)
        response.set_cookie(
            COOKIE_NAME,
            cookie_value(expected),
            max_age=COOKIE_MAX_AGE,
            httponly=True,
            samesite="strict",
            secure=_secure(request),
            path="/",
        )
        return response

    @app.post("/logout", include_in_schema=False)
    def logout() -> Response:
        response = RedirectResponse("/login", status_code=303)
        response.delete_cookie(COOKIE_NAME, path="/")
        return response

    return limiter
