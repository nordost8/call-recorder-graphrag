"""Webhook signatures and retries. The transport is in-process."""

from __future__ import annotations

import hashlib
import hmac

from dictaphone.core.webhooks import (
    SIGNATURE_HEADER,
    WebhookDispatcher,
    event_body,
    sign_body,
)


def test_signature_matches_hmac() -> None:
    body = event_body("transcript.ready", {"id": "20260101_010101"})
    signature = sign_body("secret", body)
    digest = hmac.new(b"secret", body, hashlib.sha256).hexdigest()
    assert signature == f"sha256={digest}"
    assert b'"event":"transcript.ready"' in body


def test_retries_then_succeeds() -> None:
    calls: list[int] = []

    def transport(url: str, headers: dict[str, str], body: bytes, timeout: float) -> int:
        del url, body, timeout
        calls.append(1)
        assert headers[SIGNATURE_HEADER].startswith("sha256=")
        if len(calls) < 3:
            raise OSError("down")
        return 204

    dispatcher = WebhookDispatcher(
        ["http://hooks.invalid/a"],
        "s",
        transport=transport,
        backoff_s=0,
    )
    dispatcher.emit("recording.finished", {"id": "1"})
    assert len(calls) == 3


def test_client_error_is_not_retried_and_unsigned_without_secret() -> None:
    calls: list[dict[str, str]] = []

    def transport(url: str, headers: dict[str, str], body: bytes, timeout: float) -> int:
        del url, body, timeout
        calls.append(dict(headers))
        return 400

    dispatcher = WebhookDispatcher(
        ["http://hooks.invalid/a"],
        "",
        transport=transport,
        backoff_s=0,
    )
    dispatcher.emit("session.created", {"id": "1"})
    assert len(calls) == 1
    assert SIGNATURE_HEADER not in calls[0]


def test_empty_urls_do_not_call_transport() -> None:
    def transport(url: str, headers: dict[str, str], body: bytes, timeout: float) -> int:
        del url, headers, body, timeout
        raise AssertionError("should not be called")

    dispatcher = WebhookDispatcher([], "s", transport=transport)
    dispatcher.emit("summary.ready", {"id": "1"})


def test_background_flush() -> None:
    seen: list[bytes] = []

    def transport(url: str, headers: dict[str, str], body: bytes, timeout: float) -> int:
        del url, headers, timeout
        seen.append(body)
        return 200

    dispatcher = WebhookDispatcher(
        ["http://hooks.invalid/a"],
        "s",
        transport=transport,
        backoff_s=0,
    )
    dispatcher.start()
    try:
        dispatcher.emit("transcript.ready", {"id": "abc"})
        assert dispatcher.flush(2)
    finally:
        dispatcher.close()
    assert seen and b"abc" in seen[0]
