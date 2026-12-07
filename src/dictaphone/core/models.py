"""Domain objects shared by the store, the API, and the CLI."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Literal

TrackName = Literal["mic", "system"]
Speaker = Literal["me", "them"]
SessionStatus = Literal["recorded", "transcribing", "ready", "compressed"]
JobStatus = Literal["queued", "running", "done", "failed", "cancelled"]

TRACKS: tuple[TrackName, ...] = ("mic", "system")


def speaker_for(track: TrackName) -> Speaker:
    """Microphone is the owner ("me"); system audio is the other side ("them")."""
    if track == "mic":
        return "me"
    return "them"


def session_status(
    *,
    transcribing: bool,
    has_transcript: bool,
    compressed: bool,
) -> SessionStatus:
    """Single library chip. An in-flight job wins, then a transcript, then opus-only audio."""
    if transcribing:
        return "transcribing"
    if has_transcript:
        return "ready"
    if compressed:
        return "compressed"
    return "recorded"


@dataclass(frozen=True)
class Levels:
    """Live meters as fractions of 16-bit full scale (0..1), not percents."""

    mic_peak: float = 0.0
    mic_rms: float = 0.0
    system_peak: float = 0.0
    system_rms: float = 0.0


@dataclass(frozen=True)
class Word:
    start: float
    end: float
    text: str


@dataclass(frozen=True)
class Segment:
    track: TrackName
    start: float
    end: float
    text: str
    speaker: Speaker
    words: tuple[Word, ...] = ()


@dataclass(frozen=True)
class DialogueTurn:
    speaker: Speaker
    track: TrackName
    start: float
    end: float
    text: str


@dataclass(frozen=True)
class Transcript:
    session_id: str
    model: str
    device: str
    created_at: str
    language_mic: str
    language_system: str
    segments: tuple[Segment, ...]
    dialogue: tuple[DialogueTurn, ...]
    bleed_removed: int = 0


@dataclass(frozen=True)
class Session:
    id: str
    title: str
    started_at: str
    duration_s: float
    devices: dict[str, str]
    agent: str
    languages: dict[str, str]
    tags: list[str]
    notes: str
    status: SessionStatus
    tracks: dict[str, str]
    folder: str
    has_transcript: bool
    created_at: str
    updated_at: str


@dataclass(frozen=True)
class SearchHit:
    session_id: str
    segment_id: int
    track: str
    speaker: str
    start: float
    end: float
    text: str
    snippet: str


@dataclass(frozen=True)
class Job:
    id: str
    session_id: str
    status: JobStatus
    progress: float
    error: str | None
    options_json: str
    created_at: str
    updated_at: str


@dataclass(frozen=True)
class ImportReport:
    indexed: tuple[str, ...] = ()
    skipped: tuple[str, ...] = ()
    warnings: tuple[str, ...] = field(default_factory=tuple)
