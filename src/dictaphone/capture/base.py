"""Capture backend protocol shared by PipeWire, fakes, and future ports."""

from __future__ import annotations

from pathlib import Path
from typing import Literal, Protocol

from dictaphone.core.models import Levels

DeviceKind = Literal["source", "sink"]


class Device:
    """One audio node the user can pick."""

    def __init__(
        self,
        id: str,
        name: str,
        description: str,
        kind: DeviceKind,
        is_default: bool,
    ) -> None:
        self.id = id
        self.name = name
        self.description = description
        self.kind = kind
        self.is_default = is_default

    def replace_default(self, is_default: bool) -> Device:
        return Device(self.id, self.name, self.description, self.kind, is_default)


class RunningCapture(Protocol):
    """A recording that is in progress."""

    session_dir: Path
    mic_target: str
    system_target: str

    def levels(self) -> Levels:
        """Current meters. Must not raise when a file is still being written."""

    def stop(self) -> None:
        """Stop both tracks and wait until the processes have exited."""

    def unexpected_exit(self) -> list[str]:
        """Labels of tracks that died before :meth:`stop` was called."""


class CaptureBackend(Protocol):
    """Starts a two-track recording into a session directory."""

    name: str

    def list_devices(self) -> list[Device]:
        """Known sources and sinks."""

    def defaults(self) -> tuple[str, str]:
        """``(microphone node, system sink node)``."""

    def start(
        self,
        session_dir: Path,
        mic: str | None,
        system: str | None,
    ) -> RunningCapture:
        """Start writing ``mic.wav`` and ``system.wav`` under ``session_dir``."""
