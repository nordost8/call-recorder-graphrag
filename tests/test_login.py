"""Auth modes and the browser login cookie."""

from __future__ import annotations

from dataclasses import replace

import pytest
from fastapi.testclient import TestClient

from dictaphone.core.config import Config, ConfigError, set_value
from dictaphone.core.store import Store
from dictaphone.server.app import create_app
from dictaphone.server.auth import COOKIE_NAME, auth_required, ensure_remote_token
from dictaphone.server.login import FailureLimiter, safe_next
from dictaphone.transcribe.fake import FakeEngine

HTML = {"Accept": "text/html,application/xhtml+xml"}
TOKEN = "s3cr3t-token-value"


def _client(config: Config, store: Store, **changes: str) -> TestClient:
    app = create_app(
        replace(config, **changes), store=store, engine=FakeEngine(), start_worker=False
    )
    return TestClient(app, follow_redirects=False)


def test_modes(config: Config) -> None:
    assert not auth_required(replace(config, host="127.0.0.1", auth="auto"))
    assert auth_required(replace(config, host="0.0.0.0", auth="auto"))
    assert auth_required(replace(config, host="127.0.0.1", auth="token"))
    assert not auth_required(replace(config, host="0.0.0.0", auth="off"))
    with pytest.raises(ConfigError):
        set_value(config, "auth", "maybe")


def test_token_mode_on_loopback_behind_a_proxy(config: Config, store: Store) -> None:
    with _client(config, store, auth="token", token=TOKEN) as client:
        assert client.get("/api/v1/health").status_code == 401
        ok = client.get("/api/v1/health", headers={"Authorization": f"Bearer {TOKEN}"})
        assert ok.status_code == 200


def test_browser_is_sent_to_login_then_gets_a_cookie(config: Config, store: Store) -> None:
    with _client(config, store, host="0.0.0.0", token=TOKEN) as client:
        first = client.get("/", headers=HTML)
        assert first.status_code == 303
        assert first.headers["location"] == "/login?next=/"
        page = client.get("/login?next=/library")
        assert page.status_code == 200 and 'name="token"' in page.text
        wrong = client.post("/login", data={"token": "nope", "next": "/"})
        assert wrong.status_code == 401
        good = client.post("/login", data={"token": TOKEN, "next": "/#/library"})
        assert good.status_code == 303
        assert good.headers["location"] == "/#/library"
        cookie = good.cookies.get(COOKIE_NAME)
        assert cookie and TOKEN not in cookie
        set_cookie = good.headers["set-cookie"].lower()
        assert "httponly" in set_cookie and "samesite=strict" in set_cookie
        client.cookies.set(COOKIE_NAME, cookie)
        assert client.get("/", headers=HTML).status_code == 200
        assert client.get("/api/v1/health").status_code == 200
        out = client.post("/logout")
        assert out.status_code == 303


def test_cookie_dies_when_the_token_changes(config: Config, store: Store) -> None:
    with _client(config, store, host="0.0.0.0", token=TOKEN) as client:
        cookie = client.post("/login", data={"token": TOKEN}).cookies.get(COOKIE_NAME)
    assert cookie
    with _client(config, store, host="0.0.0.0", token="another-token-value") as client:
        client.cookies.set(COOKIE_NAME, cookie)
        assert client.get("/api/v1/health").status_code == 401


def test_failed_logins_are_limited(config: Config, store: Store) -> None:
    with _client(config, store, host="0.0.0.0", token=TOKEN) as client:
        for _ in range(10):
            assert client.post("/login", data={"token": "x"}).status_code == 401
        assert client.post("/login", data={"token": TOKEN}).status_code == 429


def test_limiter_window() -> None:
    now = [0.0]
    limiter = FailureLimiter(limit=2, window_s=10.0, clock=lambda: now[0])
    limiter.fail("a")
    limiter.fail("a")
    assert limiter.blocked("a")
    now[0] = 11.0
    assert not limiter.blocked("a")


@pytest.mark.parametrize(
    ("target", "expected"),
    [
        ("/#/library", "/#/library"),
        ("//evil.example", "/"),
        ("https://evil.example", "/"),
        ("/\\evil.example", "/"),
        ("/login", "/"),
    ],
)
def test_safe_next(target: str, expected: str) -> None:
    assert safe_next(target) == expected


def test_token_is_generated_for_token_mode(config: Config) -> None:
    updated, created = ensure_remote_token(replace(config, auth="token", token=""))
    assert created and len(updated.token) >= 32
