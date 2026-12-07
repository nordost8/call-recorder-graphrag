"""Auto-stop after silence on both tracks."""

from __future__ import annotations

from pathlib import Path

import pytest

from dictaphone.agent.agent import Agent
from dictaphone.agent.queue import Outbox
from dictaphone.capture import fake
from dictaphone.capture.fake import FakeBackend
from dictaphone.core.hub import AgentStateName, Command, Hub
from dictaphone.core.models import Levels
from dictaphone.core.silence import SilenceWatch

QUIET = Levels(mic_peak=0.005, mic_rms=0.001, system_peak=0.0, system_rms=0.0)
LOUD = Levels(mic_peak=0.3, mic_rms=0.05, system_peak=0.0, system_rms=0.0)


class _Clock:
    def __init__(self) -> None:
        self.now = 0.0

    def __call__(self) -> float:
        return self.now


def test_watch_fires_only_after_continuous_quiet() -> None:
    clock = _Clock()
    watch = SilenceWatch(60.0, clock)
    assert not watch.feed(QUIET)
    clock.now = 50.0
    assert not watch.feed(QUIET)
    assert not watch.feed(LOUD)
    clock.now = 100.0
    assert not watch.feed(QUIET)
    clock.now = 159.0
    assert not watch.feed(QUIET)
    clock.now = 160.0
    assert watch.feed(QUIET)


def test_zero_limit_disables() -> None:
    clock = _Clock()
    watch = SilenceWatch(0.0, clock)
    clock.now = 10_000.0
    assert not watch.feed(QUIET)


class _Control:
    def __init__(self) -> None:
        self.hub = Hub()
        self.agent_id = ""
        self.delivered: list[str] = []
        self.states: list[str] = []

    def register(self, name: str, backend: str) -> str:
        del name, backend
        self.agent_id = self.hub.register("t", "fake")
        return self.agent_id

    def poll(self, timeout: float) -> list[Command]:
        return self.hub.poll(self.agent_id, timeout)

    def post_levels(self, levels: Levels) -> None:
        del levels

    def post_activity(self, state: AgentStateName, session_id: str) -> None:
        del session_id
        self.states.append(state)

    def deliver(self, folder: Path, session_id: str, title: str, devices: dict[str, str]) -> None:
        del folder, title, devices
        self.delivered.append(session_id)


def test_agent_stops_and_delivers_a_silent_recording(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(fake.FakeRunning, "levels", lambda self: QUIET)
    control = _Control()
    agent = Agent(
        FakeBackend(),
        control,
        Outbox(tmp_path / "outbox"),
        data_dir=tmp_path / "data",
        spool_dir=tmp_path / "spool",
        local=False,
        auto_stop_silence_s=1e-9,
    )
    agent.register()
    control.hub.push(agent.agent_id, Command(type="start", session_id="20260108_090909"))
    agent.pump(0)
    agent.pump(0)
    agent.pump(0)
    assert control.delivered == ["20260108_090909"]
    assert control.states[-1] == "idle"
