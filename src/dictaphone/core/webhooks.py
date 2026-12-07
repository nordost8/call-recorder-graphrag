"""Webhook extension point.

Phase B will POST these events with an HMAC-SHA256 signature. This build keeps
the configured URLs and records that delivery is not implemented, so a saved
webhook setting cannot be mistaken for a live callback.
"""

from __future__ import annotations

import logging
from collections.abc import Mapping

_LOG = logging.getLogger(__name__)

EVENTS = ("session.created", "recording.finished", "transcript.ready", "summary.ready")


class WebhookDispatcher:
    """Called on lifecycle events. Does not open a network connection."""

    def __init__(self, urls: list[str], secret: str) -> None:
        self.urls = list(urls)
        self.secret = secret
        self._warned = False

    def emit(self, event: str, payload: Mapping[str, object]) -> None:
        """Accept an event. HTTP delivery is intentionally absent."""
        if not self.urls:
            return
        if not self._warned:
            _LOG.warning(
                "webhook URLs are configured but HTTP delivery is not in this build (%s)",
                event,
            )
            self._warned = True
        _LOG.debug("webhook %s not delivered (%d urls)", event, len(self.urls))
        del payload
