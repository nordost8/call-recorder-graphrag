"""In-process command broker shared by the API and a local agent.

Commands and levels go through a thread-safe queue so the agent can poll
without tying itself to the server's event loop. That is what lets
``dictaphone up`` run both sides in one process.
"""

from __future__ import annotations

import queue
import threading
import uuid
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from typing import Literal

from dictaphone.core.models import Levels
from dictaphone.core.timeutil import now_iso

Publish = Callable[[str, Mapping[str, object]], None]
AgentStateName = Literal["idle", "recording"]


@dataclass(frozen=True)
class Command:
    type: Literal["start", "stop"]
    session_id: str = ""
    title: str = ""
    mic: str | None = None
    system: str | None = None


@dataclass
class AgentInfo:
    id: str
    name: str
    backend: str
    last_seen: str
    state: AgentStateName = "idle"
    session_id: str = ""
    levels: Levels = field(default_factory=Levels)


@dataclass(frozen=True)
class RecordStatus:
    state: Literal["idle", "recording", "starting"]
    session_id: str
    agent_id: str
    levels: Levels


class Hub:
    """Agents, their command queues, and the current recording."""

    def __init__(self, publish: Publish | None = None) -> None:
        self._publish = publish or _noop
        self._lock = threading.Lock()
        self._agents: dict[str, AgentInfo] = {}
        self._queues: dict[str, queue.Queue[Command]] = {}
        self._record = RecordStatus("idle", "", "", Levels())

    def register(self, name: str, backend: str) -> str:
        """Register an agent and return its id."""
        agent_id = uuid.uuid4().hex[:12]
        info = AgentInfo(id=agent_id, name=name, backend=backend, last_seen=now_iso())
        with self._lock:
            self._agents[agent_id] = info
            self._queues[agent_id] = queue.Queue()
        self._publish("session", {"change": "agent", "agent_id": agent_id, "state": "registered"})
        return agent_id

    def agents(self) -> list[AgentInfo]:
        with self._lock:
            return list(self._agents.values())

    def get(self, agent_id: str) -> AgentInfo | None:
        with self._lock:
            return self._agents.get(agent_id)

    def default_agent_id(self) -> str | None:
        """The most recently seen agent, if any."""
        with self._lock:
            if not self._agents:
                return None
            return max(self._agents.values(), key=lambda item: item.last_seen).id

    def push(self, agent_id: str, command: Command) -> None:
        with self._lock:
            commands = self._queues.get(agent_id)
            if commands is None:
                raise KeyError(agent_id)
            if command.type == "start":
                self._record = RecordStatus(
                    "starting",
                    command.session_id,
                    agent_id,
                    self._record.levels,
                )
            commands.put(command)

    def poll(self, agent_id: str, timeout: float) -> list[Command]:
        """Return queued commands, waiting up to ``timeout`` seconds for the first."""
        with self._lock:
            commands = self._queues.get(agent_id)
            agent = self._agents.get(agent_id)
            if commands is None or agent is None:
                raise KeyError(agent_id)
            agent.last_seen = now_iso()
        try:
            first = commands.get_nowait() if timeout <= 0 else commands.get(timeout=timeout)
        except queue.Empty:
            return []
        found = [first]
        while True:
            try:
                found.append(commands.get_nowait())
            except queue.Empty:
                break
        return found

    def set_levels(self, agent_id: str, levels: Levels) -> None:
        with self._lock:
            agent = self._agents.get(agent_id)
            if agent is None:
                raise KeyError(agent_id)
            agent.levels = levels
            agent.last_seen = now_iso()
            if self._record.agent_id == agent_id and self._record.state != "idle":
                self._record = RecordStatus(
                    self._record.state,
                    self._record.session_id,
                    agent_id,
                    levels,
                )
        self._publish(
            "levels",
            {
                "agent_id": agent_id,
                "mic_peak": levels.mic_peak,
                "mic_rms": levels.mic_rms,
                "system_peak": levels.system_peak,
                "system_rms": levels.system_rms,
            },
        )

    def mark(self, agent_id: str, state: AgentStateName, session_id: str) -> None:
        with self._lock:
            agent = self._agents.get(agent_id)
            if agent is None:
                raise KeyError(agent_id)
            agent.state = state
            agent.session_id = session_id
            agent.last_seen = now_iso()
            if state == "recording":
                self._record = RecordStatus("recording", session_id, agent_id, agent.levels)
            elif self._record.agent_id == agent_id:
                self._record = RecordStatus("idle", "", agent_id, agent.levels)
        self._publish(
            "session",
            {"change": state, "agent_id": agent_id, "session_id": session_id},
        )

    def status(self) -> RecordStatus:
        with self._lock:
            return self._record


def _noop(_event: str, _payload: Mapping[str, object]) -> None:
    return None
