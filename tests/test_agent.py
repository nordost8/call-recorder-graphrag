"""Agent delivery: in-process, over HTTP, and the offline queue."""

from __future__ import annotations

import asyncio
from pathlib import Path

import httpx
from fastapi.testclient import TestClient

from dictaphone.agent.agent import Agent
from dictaphone.agent.control import ControlPlane, HttpControl, LocalControl
from dictaphone.agent.queue import Outbox
from dictaphone.capture.fake import FakeBackend
from dictaphone.core.audio import write_wav
from dictaphone.core.config import Config
from dictaphone.core.hub import AgentStateName, Command, Hub
from dictaphone.core.models import Levels
from dictaphone.core.store import Store
from dictaphone.server.app import create_app
from dictaphone.transcribe.fake import FakeEngine


def _agent(
    control: ControlPlane,
    tmp_path: Path,
    *,
    data_dir: Path,
    local: bool,
) -> Agent:
    return Agent(
        FakeBackend(),
        control,
        Outbox(tmp_path / "outbox"),
        data_dir=data_dir,
        spool_dir=tmp_path / "spool",
        local=local,
        name="test",
    )


class _Flaky:
    def __init__(self) -> None:
        self.hub = Hub()
        self.calls = 0
        self.agent_id = ""

    def register(self, name: str, backend: str) -> str:
        del name, backend
        self.agent_id = self.hub.register("flaky", "fake")
        return self.agent_id

    def poll(self, timeout: float) -> list[Command]:
        return self.hub.poll(self.agent_id, timeout)

    def post_levels(self, levels: Levels) -> None:
        self.hub.set_levels(self.agent_id, levels)

    def post_activity(self, state: AgentStateName, session_id: str) -> None:
        self.hub.mark(self.agent_id, state, session_id)

    def deliver(self, folder: Path, session_id: str, title: str, devices: dict[str, str]) -> None:
        del folder, session_id, title, devices
        self.calls += 1
        if self.calls == 1:
            raise OSError("offline")


def test_local_agent_ingests_without_upload(config: Config, store: Store, tmp_path: Path) -> None:
    hub = Hub()
    control = LocalControl(hub, store, config)
    agent = _agent(control, tmp_path, data_dir=config.data_dir, local=True)
    agent.register()
    session_id = store.allocate_session_id()
    hub.push(agent.agent_id, Command(type="start", session_id=session_id, title="Local"))
    agent.pump(0)
    assert hub.status().state == "recording"
    hub.push(agent.agent_id, Command(type="stop"))
    agent.pump(0)
    session = store.get(session_id)
    assert session is not None
    assert (config.data_dir / session_id / "mic.wav").is_file()
    assert (config.data_dir / session_id / "meta.json").is_file()


class _SyncASGI(httpx.BaseTransport):
    """httpx 0.28+ ASGI transports are async-only. The agent client is sync."""

    def __init__(self, app: object) -> None:
        self._inner = httpx.ASGITransport(app=app)  # type: ignore[arg-type]

    def handle_request(self, request: httpx.Request) -> httpx.Response:
        async def _send() -> httpx.Response:
            response = await self._inner.handle_async_request(request)
            body = await response.aread()
            return httpx.Response(
                status_code=response.status_code,
                headers=response.headers,
                content=body,
                request=request,
            )

        return asyncio.run(_send())


def test_http_agent_uploads(config: Config, store: Store, tmp_path: Path) -> None:
    app = create_app(config, store=store, engine=FakeEngine(), start_worker=False)
    with httpx.Client(transport=_SyncASGI(app), base_url="http://test") as http:
        control = HttpControl("http://test", client=http, sleeper=lambda _delay: None, attempts=2)
        agent = _agent(control, tmp_path, data_dir=config.data_dir, local=False)
        agent.register()
        started = http.post("/api/v1/record/start", json={"title": "Remote"})
        assert started.status_code == 202
        session_id = str(started.json()["session_id"])
        agent.pump(0)
        assert http.get("/api/v1/record/status").json()["state"] == "recording"
        stopped = http.post("/api/v1/record/stop", json={})
        assert stopped.status_code == 200
        agent.pump(0)
        fetched = http.get(f"/api/v1/sessions/{session_id}")
        assert fetched.status_code == 200
        assert (config.data_dir / session_id / "system.wav").is_file()


def test_failed_delivery_stays_queued_until_flush(config: Config, tmp_path: Path) -> None:
    flaky = _Flaky()
    agent = _agent(flaky, tmp_path, data_dir=config.data_dir, local=False)
    agent.register()
    session_id = "20260108_080808"
    flaky.hub.push(agent.agent_id, Command(type="start", session_id=session_id, title="Queued"))
    agent.pump(0)
    flaky.hub.push(agent.agent_id, Command(type="stop"))
    agent.pump(0)
    assert flaky.calls == 1
    assert list((tmp_path / "outbox").glob("*.json"))
    agent.flush()
    assert flaky.calls == 2
    assert list((tmp_path / "outbox").glob("*.json")) == []


def test_upload_retries_then_accepts_409(tmp_path: Path) -> None:
    folder = tmp_path / "20260109_090909"
    folder.mkdir()
    write_wav(folder / "mic.wav", seconds=0.1)
    calls = {"n": 0}
    delays: list[float] = []

    def handler(request: httpx.Request) -> httpx.Response:
        calls["n"] += 1
        if calls["n"] < 3:
            return httpx.Response(503, json={"detail": "later"})
        return httpx.Response(201, json={"id": "20260109_090909"})

    transport = httpx.MockTransport(handler)
    with httpx.Client(transport=transport, base_url="http://test") as http:
        control = HttpControl(
            "http://test",
            client=http,
            sleeper=delays.append,
            attempts=4,
        )
        control.upload_with_retry(folder, folder.name, "T", {"mic": "mic0"})
    assert calls["n"] == 3
    assert delays == [0.5, 1.0]

    def conflict(_request: httpx.Request) -> httpx.Response:
        return httpx.Response(409, json={"detail": "exists"})

    with httpx.Client(transport=httpx.MockTransport(conflict), base_url="http://test") as http:
        control = HttpControl("http://test", client=http, sleeper=delays.append, attempts=3)
        control.upload_with_retry(folder, folder.name, "T", {"mic": "mic0"})
    assert delays == [0.5, 1.0]


def test_client_fixture_still_serves_health(client: TestClient) -> None:
    assert client.get("/api/v1/health").status_code == 200
