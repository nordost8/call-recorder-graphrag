"""Engine protocol and the options that describe one transcription job."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Protocol

KNOWN_MODELS: tuple[str, ...] = (
    "auto",
    "tiny",
    "tiny.en",
    "base",
    "base.en",
    "small",
    "small.en",
    "medium",
    "medium.en",
    "large-v1",
    "large-v2",
    "large-v3",
    "large-v3-turbo",
)


class TranscriptionCancelled(Exception):
    """The job was cancelled while a model was producing segments."""


@dataclass(frozen=True)
class RawWord:
    start: float
    end: float
    text: str


@dataclass(frozen=True)
class RawSegment:
    start: float
    end: float
    text: str
    words: tuple[RawWord, ...] = ()


@dataclass(frozen=True)
class TranscribeOptions:
    model: str
    device: str
    compute_type: str
    beam_size: int
    vad_filter: bool
    vad_min_silence_ms: int
    word_timestamps: bool
    initial_prompt: str
    language_mic: str
    language_system: str


class Engine(Protocol):
    """Something that can turn one audio file into segments."""

    name: str
    device: str
    model: str

    def transcribe_file(
        self,
        path: Path,
        *,
        language: str | None,
        prompt: str | None,
        beam_size: int,
        vad_filter: bool,
        vad_min_silence_ms: int,
        word_timestamps: bool,
        on_progress: Callable[[float], None] | None = None,
        should_cancel: Callable[[], bool] | None = None,
    ) -> list[RawSegment]:
        """Transcribe ``path``. ``language=None`` means autodetect."""


class EngineFactory(Protocol):
    """Build an engine for a resolved model, device, and compute type."""

    def __call__(self, model: str, device: str, compute_type: str) -> Engine:
        """Return an engine. Implementations may cache models."""
