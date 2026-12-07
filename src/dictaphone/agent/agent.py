"""Capture agent loop.

The agent registers, long-polls for start/stop, and delivers the finished
folder. Delivery failures stay in the on-disk outbox until a later flush.
"""

from __future__ import annotations

import threading
from pathlib import Path

from dictaphone.agent.control import ControlPlane
from dictaphone.agent.queue import Outbox, OutboxItem
from dictaphone.capture.base import CaptureBackend, RunningCapture
from dictaphone.core.hub import Command
from dictaphone.core.ids import valid_session_id
from dictaphone.core.silence import SilenceWatch


class Agent:
    """One capture backend plus a control plane."""

    def __init__(
        self,
        backend: CaptureBackend,
        control: ControlPlane,
        outbox: Outbox,
        *,
        data_dir: Path,
        spool_dir: Path,
        local: bool,
        name: str = "dictaphone",
        auto_stop_silence_s: float = 0.0,
    ) -> None:
        self._backend = backend
        self._control = control
        self._outbox = outbox
        self._data_dir = data_dir
        self._spool_dir = spool_dir
        self._local = local
        self._name = name
        self.agent_id = ""
        self._capture: RunningCapture | None = None
        self._folder: Path | None = None
        self._session_id = ""
        self._title = ""
        self._lock = threading.Lock()
        self._silence = SilenceWatch(auto_stop_silence_s)

    def register(self) -> str:
        self.agent_id = self._control.register(self._name, self._backend.name)
        return self.agent_id

    def pump(self, timeout: float) -> None:
        """Post levels if a recording is open, then handle queued commands."""
        capture = self._capture
        if capture is not None:
            levels = capture.levels()
            self._control.post_levels(levels)
            if self._silence.feed(levels):
                self._stop_and_deliver()
        for command in self._control.poll(timeout):
            self._handle(command)

    def flush(self) -> None:
        """Retry deliveries that failed earlier."""
        for item in self._outbox.items():
            try:
                self._control.deliver(
                    Path(item.folder),
                    item.session_id,
                    item.title,
                    item.devices,
                )
            except Exception:
                self._outbox.bump(item.session_id)
                continue
            self._outbox.discard(item.session_id)

    def run(self, stop: threading.Event) -> None:
        """Poll until ``stop`` is set, then finish an open recording."""
        try:
            while not stop.is_set():
                self.flush()
                self.pump(0.5)
        finally:
            if self._capture is not None:
                self._stop_and_deliver()

    def _handle(self, command: Command) -> None:
        if command.type == "start":
            self._start(command)
            return
        if command.type == "stop":
            self._stop_and_deliver()

    def _start(self, command: Command) -> None:
        if not valid_session_id(command.session_id):
            return
        if self._capture is not None:
            self._stop_and_deliver()
        folder = (self._data_dir if self._local else self._spool_dir) / command.session_id
        folder.mkdir(parents=True, exist_ok=True)
        capture = self._backend.start(folder, command.mic, command.system)
        with self._lock:
            self._capture = capture
            self._folder = folder
            self._session_id = command.session_id
            self._title = command.title or command.session_id
        self._silence.reset()
        self._control.post_activity("recording", command.session_id)

    def _stop_and_deliver(self) -> None:
        with self._lock:
            capture = self._capture
            folder = self._folder
            session_id = self._session_id
            title = self._title
            self._capture = None
            self._folder = None
            self._session_id = ""
            self._title = ""
        if capture is None or folder is None or not session_id:
            return
        capture.stop()
        self._control.post_activity("idle", session_id)
        devices = {"mic": capture.mic_target, "system": capture.system_target}
        self._deliver(folder, session_id, title, devices)

    def _deliver(
        self,
        folder: Path,
        session_id: str,
        title: str,
        devices: dict[str, str],
    ) -> None:
        try:
            self._control.deliver(folder, session_id, title, devices)
        except Exception:
            self._outbox.put(
                OutboxItem(
                    session_id=session_id,
                    folder=str(folder),
                    title=title,
                    devices=devices,
                    attempts=1,
                )
            )
            return
        self._outbox.discard(session_id)
