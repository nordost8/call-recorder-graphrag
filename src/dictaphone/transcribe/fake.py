"""Deterministic engine for tests and ``--engine`` is not a config knob.

The text of each segment is ``<stem>:<language>`` so tests can assert exactly
what was transcribed without a model.
"""

from __future__ import annotations

from collections.abc import Callable
from pathlib import Path

from dictaphone.core.audio import media_duration
from dictaphone.transcribe.base import RawSegment, RawWord, TranscriptionCancelled


class FakeEngine:
    """Returns one short segment per file and never loads a model."""

    name = "fake"
    device = "cpu"
    model = "fake"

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
        del prompt, beam_size, vad_filter, vad_min_silence_ms
        if should_cancel is not None and should_cancel():
            raise TranscriptionCancelled()
        duration = media_duration(path)
        if duration <= 0:
            if on_progress is not None:
                on_progress(1.0)
            return []
        if on_progress is not None:
            on_progress(1.0)
        end = min(1.0, duration)
        text = f"{path.stem}:{language or 'auto'}"
        words = (RawWord(0.0, end, text),) if word_timestamps else ()
        return [RawSegment(0.0, end, text, words)]
