"""Deterministic capture backend for tests and ``--backend fake``."""

from __future__ import annotations

from pathlib import Path

from dictaphone.capture.base import Device, RunningCapture
from dictaphone.core.audio import levels_for, write_wav
from dictaphone.core.models import Levels


class FakeRunning:
    """Writes short tones immediately so upload and transcription have real WAV bytes."""

    def __init__(self, session_dir: Path, mic: str, system: str) -> None:
        self.session_dir = session_dir
        self.mic_target = mic
        self.system_target = system
        self._stopped = False
        write_wav(session_dir / "mic.wav", seconds=0.2, channels=1, freq=440.0)
        write_wav(session_dir / "system.wav", seconds=0.2, channels=2, freq=220.0)

    def levels(self) -> Levels:
        return levels_for(self.session_dir)

    def stop(self) -> None:
        self._stopped = True

    def unexpected_exit(self) -> list[str]:
        return []


class FakeBackend:
    """In-process backend that never touches PipeWire."""

    name = "fake"

    def list_devices(self) -> list[Device]:
        return [
            Device("mic0", "mic0", "Fake microphone", "source", True),
            Device("sink0", "sink0", "Fake sink", "sink", True),
        ]

    def defaults(self) -> tuple[str, str]:
        return ("mic0", "sink0")

    def start(
        self,
        session_dir: Path,
        mic: str | None,
        system: str | None,
    ) -> RunningCapture:
        session_dir.mkdir(parents=True, exist_ok=True)
        return FakeRunning(session_dir, mic or "mic0", system or "sink0")
