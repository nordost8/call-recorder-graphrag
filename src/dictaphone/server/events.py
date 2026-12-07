"""Server-sent events. Payloads are JSON objects, one event per frame."""

from __future__ import annotations

import json
import queue
import threading
from collections.abc import Mapping


class EventBus:
    """Fan-out of SSE frames. ``publish`` is safe to call from worker threads."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._subs: list[queue.Queue[str | None]] = []

    def publish(self, event: str, data: Mapping[str, object]) -> None:
        frame = format_sse(event, data)
        with self._lock:
            subscribers = list(self._subs)
        for subscriber in subscribers:
            subscriber.put(frame)

    def subscribe(self) -> queue.Queue[str | None]:
        subscriber: queue.Queue[str | None] = queue.Queue()
        with self._lock:
            self._subs.append(subscriber)
        return subscriber

    def unsubscribe(self, subscriber: queue.Queue[str | None]) -> None:
        with self._lock:
            if subscriber in self._subs:
                self._subs.remove(subscriber)


def format_sse(event: str, data: Mapping[str, object]) -> str:
    """One SSE frame. ``data`` must be JSON-serialisable."""
    body = json.dumps(dict(data), ensure_ascii=False)
    return f"event: {event}\ndata: {body}\n\n"


def wait_frame(subscriber: queue.Queue[str | None], timeout: float) -> str | None:
    """Return the next frame, or None on timeout (the caller can send a comment)."""
    try:
        return subscriber.get(timeout=timeout)
    except queue.Empty:
        return None
