"""Typed bag of objects the API and the app factory share."""

from __future__ import annotations

from collections.abc import Callable, Mapping
from dataclasses import dataclass

from dictaphone.core.config import Config
from dictaphone.core.hub import Hub
from dictaphone.core.store import Store
from dictaphone.core.webhooks import WebhookDispatcher
from dictaphone.server.events import EventBus
from dictaphone.transcribe.worker import Worker

Publish = Callable[[str, Mapping[str, object]], None]


@dataclass
class AppState:
    """Objects the routes share. Kept on ``app.state.deps`` so handlers stay typed."""

    config_holder: dict[str, Config]
    store: Store
    hub: Hub
    bus: EventBus
    webhooks: WebhookDispatcher
    worker: Worker
    publish: Publish
    engine_name: str
    engine_device: str
    engine_model: str

    def config(self) -> Config:
        return self.config_holder["config"]

    def emit(self, event: str, payload: Mapping[str, object]) -> None:
        self.publish(event, payload)
