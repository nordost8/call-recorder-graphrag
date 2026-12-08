"""HTTP webhooks for lifecycle events.

Each delivery is a JSON POST. When a secret is configured the body is signed
with HMAC-SHA256 in the ``X-Dictaphone-Signature`` header (``sha256=<hex>``).
Network errors, HTTP 408, HTTP 429, and HTTP 5xx are retried. Other 4xx
responses are not, because repeating them will not succeed.

``emit`` is synchronous until :meth:`WebhookDispatcher.start` is called (the
server does that in its lifespan). After that, deliveries run on a daemon
thread so a slow receiver does not block transcription. Call :meth:`flush`
in tests to wait for the queue.
"""

from __future__ import annotations

import hashlib
import hmac
import json
import logging
import queue
import threading
import time
from collections.abc import Callable, Mapping

import httpx

_LOG = logging.getLogger(__name__)

EVENTS = (
    "session.created",
    "recording.finished",
    "transcript.ready",
    "summary.ready",
    "graph.ready",
)

SIGNATURE_HEADER = "X-Dictaphone-Signature"
EVENT_HEADER = "X-Dictaphone-Event"

Transport = Callable[[str, Mapping[str, str], bytes, float], int]
_Item = tuple[str, dict[str, str], bytes]


def sign_body(secret: str, body: bytes) -> str:
    """Return the ``sha256=<hex>`` signature for ``body``."""
    digest = hmac.new(secret.encode("utf-8"), body, hashlib.sha256).hexdigest()
    return f"sha256={digest}"


def event_body(event: str, payload: Mapping[str, object]) -> bytes:
    """Stable JSON document: the event name plus the payload fields."""
    document: dict[str, object] = {"event": event}
    for key, value in payload.items():
        if key == "event":
            continue
        document[key] = value
    return json.dumps(document, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode(
        "utf-8"
    )


def _http_post(url: str, headers: Mapping[str, str], body: bytes, timeout: float) -> int:
    response = httpx.post(url, content=body, headers=dict(headers), timeout=timeout)
    return response.status_code


def _should_retry(status: int) -> bool:
    return status == 0 or status == 408 or status == 429 or status >= 500


class WebhookDispatcher:
    """Fan-out of lifecycle events to the configured URLs."""

    def __init__(
        self,
        urls: list[str],
        secret: str,
        *,
        transport: Transport | None = None,
        attempts: int = 3,
        backoff_s: float = 0.5,
        timeout_s: float = 5.0,
    ) -> None:
        self.urls = list(urls)
        self.secret = secret
        self.transport: Transport = transport or _http_post
        self.attempts = max(1, attempts)
        self.backoff_s = max(0.0, backoff_s)
        self.timeout_s = timeout_s
        self._queue: queue.Queue[_Item | None] = queue.Queue()
        self._thread: threading.Thread | None = None
        self._closed = False
        self._pending = 0
        self._cv = threading.Condition()

    def start(self) -> None:
        """Start the background delivery thread. Idempotent."""
        if self._thread is not None and self._thread.is_alive():
            return
        self._closed = False
        self._thread = threading.Thread(target=self._loop, name="dictaphone-webhooks", daemon=True)
        self._thread.start()

    def close(self) -> None:
        """Stop the delivery thread after the items already queued."""
        thread = self._thread
        if thread is None:
            return
        with self._cv:
            self._closed = True
        self._queue.put(None)
        thread.join(timeout=5)
        self._thread = None

    def flush(self, timeout: float = 5.0) -> bool:
        """Wait until queued deliveries have finished. True on success."""
        deadline = time.monotonic() + timeout
        with self._cv:
            while self._pending > 0:
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    return False
                self._cv.wait(timeout=remaining)
        return True

    def emit(self, event: str, payload: Mapping[str, object]) -> None:
        """Queue ``event`` for every configured URL. No-op when the list is empty."""
        if event not in EVENTS:
            return
        urls = [url for url in self.urls if url.strip()]
        if not urls:
            return
        body = event_body(event, payload)
        headers = {
            "Content-Type": "application/json",
            "User-Agent": "dictaphone-webhook",
            EVENT_HEADER: event,
        }
        if self.secret:
            headers[SIGNATURE_HEADER] = sign_body(self.secret, body)
        alive = self._thread is not None and self._thread.is_alive() and not self._closed
        if not alive:
            for url in urls:
                self._deliver(url, headers, body)
            return
        with self._cv:
            if self._closed:
                alive = False
            else:
                for url in urls:
                    self._pending += 1
                    self._queue.put((url, dict(headers), body))
        if not alive:
            for url in urls:
                self._deliver(url, headers, body)

    def _loop(self) -> None:
        while True:
            item = self._queue.get()
            if item is None:
                return
            url, headers, body = item
            try:
                self._deliver(url, headers, body)
            finally:
                with self._cv:
                    self._pending -= 1
                    self._cv.notify_all()

    def _deliver(self, url: str, headers: Mapping[str, str], body: bytes) -> None:
        delay = self.backoff_s
        for attempt in range(1, self.attempts + 1):
            status = 0
            try:
                status = self.transport(url, headers, body, self.timeout_s)
            except Exception:
                _LOG.warning(
                    "webhook %s attempt %s/%s failed",
                    url,
                    attempt,
                    self.attempts,
                    exc_info=True,
                )
                status = 0
            if 200 <= status < 300:
                return
            if not _should_retry(status) or attempt == self.attempts:
                _LOG.warning(
                    "webhook %s gave up after %s attempt(s) (HTTP %s)",
                    url,
                    attempt,
                    status,
                )
                return
            if delay:
                time.sleep(delay)
                delay *= 2
