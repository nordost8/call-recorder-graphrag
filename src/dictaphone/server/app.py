"""FastAPI application factory."""

from __future__ import annotations

import importlib.util
from collections.abc import AsyncIterator, Mapping
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse
from fastapi.staticfiles import StaticFiles
from starlette.middleware.base import RequestResponseEndpoint
from starlette.responses import Response

from dictaphone import __version__
from dictaphone.core.config import Config
from dictaphone.core.hub import Hub
from dictaphone.core.store import Store
from dictaphone.core.webhooks import WebhookDispatcher
from dictaphone.server.api import register_routes
from dictaphone.server.auth import COOKIE_NAME, auth_required, cookie_matches, token_matches
from dictaphone.server.events import EventBus
from dictaphone.server.login import PUBLIC_PATHS, login_redirect, register_login
from dictaphone.server.state import AppState
from dictaphone.transcribe.base import Engine, EngineFactory
from dictaphone.transcribe.worker import Worker

_LIFECYCLE = {"session.created", "recording.finished", "transcript.ready", "summary.ready"}


def create_app(
    config: Config,
    *,
    store: Store | None = None,
    engine: Engine | None = None,
    hub: Hub | None = None,
    start_worker: bool = True,
    open_browser: bool = False,
) -> FastAPI:
    """Build the API. Pass ``engine`` (usually :class:`FakeEngine`) in tests."""
    index = store if store is not None else Store.open(config)
    bus = EventBus()
    webhooks = WebhookDispatcher(list(config.webhooks.urls), config.webhooks.secret)

    def publish(event: str, payload: Mapping[str, object]) -> None:
        bus.publish(event, payload)
        if event in _LIFECYCLE:
            webhooks.emit(event, payload)

    broker = hub if hub is not None else Hub(publish=publish)
    holder: dict[str, Config] = {"config": config}

    def current_config() -> Config:
        return holder["config"]

    if engine is None:
        factory: EngineFactory = _whisper_factory
        engine_name = "faster-whisper" if _whisper_installed() else "unavailable"
        engine_device = config.transcription.device
        engine_model = config.transcription.model
    else:
        bound = engine

        def factory(model: str, device: str, compute_type: str) -> Engine:
            del model, device, compute_type
            return bound

        engine_name = engine.name
        engine_device = engine.device
        engine_model = engine.model

    worker = Worker(index, current_config, factory, publish)

    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        if start_worker:
            worker.start()
        webhooks.start()
        if open_browser:
            _open_browser_soon(holder["config"])
        try:
            yield
        finally:
            worker.stop()
            webhooks.close()

    app = FastAPI(title="Dictaphone", version=__version__, lifespan=lifespan)
    app.state.deps = AppState(
        config_holder=holder,
        store=index,
        hub=broker,
        bus=bus,
        webhooks=webhooks,
        worker=worker,
        publish=publish,
        engine_name=engine_name,
        engine_device=engine_device,
        engine_model=engine_model,
    )

    @app.middleware("http")
    async def authenticate(request: Request, call_next: RequestResponseEndpoint) -> Response:
        active = holder["config"]
        if not auth_required(active) or request.url.path in PUBLIC_PATHS:
            return await call_next(request)
        header = request.headers.get("authorization", "")
        token = header[7:].strip() if header.lower().startswith("bearer ") else ""
        cookie = request.cookies.get(COOKIE_NAME, "")
        if not (token_matches(token, active.token) or cookie_matches(cookie, active.token)):
            wants_page = "text/html" in request.headers.get("accept", "")
            if request.method == "GET" and wants_page and not token:
                return login_redirect(request.url.path)
            return JSONResponse(
                {"detail": "unauthorized"},
                status_code=401,
                headers={"WWW-Authenticate": "Bearer"},
            )
        return await call_next(request)

    register_login(app, current_config)
    register_routes(app)
    _mount_static(app)
    return app


def _whisper_factory(model: str, device: str, compute_type: str) -> Engine:
    from dictaphone.transcribe.engine import WhisperEngine

    return WhisperEngine(model, device, compute_type)


def _whisper_installed() -> bool:
    return importlib.util.find_spec("faster_whisper") is not None


def _mount_static(app: FastAPI) -> None:
    static_dir = Path(__file__).resolve().parent / "static"
    if (static_dir / "index.html").is_file():
        app.mount("/", StaticFiles(directory=static_dir, html=True), name="spa")
        return

    @app.get("/")
    def root() -> dict[str, str]:
        return {"service": "dictaphone", "version": __version__, "docs": "/docs"}


def _open_browser_soon(config: Config) -> None:
    import threading
    import time
    import webbrowser

    def _open() -> None:
        time.sleep(0.4)
        target = (
            "docs"
            if not (Path(__file__).resolve().parent / "static" / "index.html").is_file()
            else ""
        )
        url = f"http://{config.host}:{config.port}/{target}"
        try:
            webbrowser.open(url)
        except Exception:
            return

    threading.Thread(target=_open, name="dictaphone-browser", daemon=True).start()
