"""Transcribe both tracks of a session and store the merged dialogue."""

from __future__ import annotations

import json
from collections.abc import Callable, Mapping
from pathlib import Path
from typing import cast

from dictaphone.core.audio import find_track, media_duration
from dictaphone.core.bleed import drop_bleed as drop_bleed_segments
from dictaphone.core.config import Config
from dictaphone.core.dialogue import merge_dialogue
from dictaphone.core.models import TRACKS, Segment, TrackName, Transcript, Word, speaker_for
from dictaphone.core.store import Store
from dictaphone.core.timeutil import now_iso
from dictaphone.transcribe.base import Engine, RawSegment, TranscribeOptions, TranscriptionCancelled

__all__ = ["TranscriptionCancelled", "resolve_options", "transcribe_session"]


def resolve_options(
    config: Config, overrides: Mapping[str, object] | None = None
) -> TranscribeOptions:
    """Fill a job's options from config, then apply a partial override object."""
    raw = overrides or {}
    return TranscribeOptions(
        model=_text(raw.get("model"), config.transcription.model),
        device=_text(raw.get("device"), config.transcription.device),
        compute_type=_text(raw.get("compute_type"), config.transcription.compute_type),
        beam_size=_integer(raw.get("beam_size"), config.transcription.beam_size),
        vad_filter=_boolean(raw.get("vad_filter"), config.transcription.vad_filter),
        vad_min_silence_ms=_integer(
            raw.get("vad_min_silence_ms"),
            config.transcription.vad_min_silence_ms,
        ),
        word_timestamps=_boolean(raw.get("word_timestamps"), config.transcription.word_timestamps),
        initial_prompt=_text(raw.get("initial_prompt"), config.transcription.initial_prompt),
        language_mic=_text(raw.get("language_mic"), config.transcription.language_mic),
        language_system=_text(raw.get("language_system"), config.transcription.language_system),
    )


def options_json(options: Mapping[str, object] | None) -> str:
    """Serialise a partial override for the job row."""
    return json.dumps(dict(options or {}), sort_keys=True)


def load_options_json(text: str) -> dict[str, object]:
    """Parse a job's stored override. Invalid JSON becomes an empty override."""
    try:
        loaded: object = cast(object, json.loads(text))
    except json.JSONDecodeError:
        return {}
    if not isinstance(loaded, dict):
        return {}
    out: dict[str, object] = {}
    for key, value in loaded.items():
        if isinstance(key, str):
            out[key] = value
    return out


def transcribe_session(
    store: Store,
    engine: Engine,
    session_id: str,
    options: TranscribeOptions,
    *,
    gap_s: float,
    drop_bleed: bool = False,
    on_progress: Callable[[float], None] | None = None,
    should_cancel: Callable[[], bool] | None = None,
) -> Transcript:
    """Transcribe every present track, merge dialogue, and save it."""
    session = store.require(session_id)
    folder = Path(session.folder)
    tracks: list[tuple[TrackName, Path, str]] = []
    languages = {"mic": options.language_mic, "system": options.language_system}
    for track in TRACKS:
        path = find_track(folder, track)
        if path is not None:
            tracks.append((track, path, languages[track]))
    if not tracks:
        raise RuntimeError(f"session {session_id} has no audio tracks")
    segments: list[Segment] = []
    total = len(tracks)
    for index, (track, path, language) in enumerate(tracks):
        if should_cancel is not None and should_cancel():
            raise TranscriptionCancelled()
        duration = media_duration(path)

        def file_progress(
            fraction: float,
            *,
            index: int = index,
            duration: float = duration,
        ) -> None:
            del duration
            if on_progress is not None:
                on_progress((index + max(0.0, min(fraction, 1.0))) / total)

        raw_segments = engine.transcribe_file(
            path,
            language=None if language in {"", "auto"} else language,
            prompt=options.initial_prompt or None,
            beam_size=options.beam_size,
            vad_filter=options.vad_filter,
            vad_min_silence_ms=options.vad_min_silence_ms,
            word_timestamps=options.word_timestamps,
            on_progress=file_progress,
            should_cancel=should_cancel,
        )
        segments.extend(_to_segments(track, raw_segments))
    removed = 0
    if drop_bleed:
        paths = {track: path for track, path, _language in tracks}
        segments, removed = drop_bleed_segments(paths.get("mic"), paths.get("system"), segments)
    dialogue = merge_dialogue(segments, gap_s=gap_s)
    transcript = Transcript(
        session_id=session_id,
        model=engine.model,
        device=engine.device,
        created_at=now_iso(),
        language_mic=options.language_mic,
        language_system=options.language_system,
        segments=tuple(segments),
        dialogue=tuple(dialogue),
        bleed_removed=removed,
    )
    store.save_transcript(transcript, write_sidecar=True)
    if on_progress is not None:
        on_progress(1.0)
    return transcript


def _to_segments(track: TrackName, raw_segments: list[RawSegment]) -> list[Segment]:
    speaker = speaker_for(track)
    found: list[Segment] = []
    for raw in raw_segments:
        text = raw.text.strip()
        if not text:
            continue
        end = raw.end if raw.end >= raw.start else raw.start
        words = tuple(
            Word(start=word.start, end=word.end, text=word.text)
            for word in raw.words
            if word.text.strip()
        )
        found.append(
            Segment(track=track, start=raw.start, end=end, text=text, speaker=speaker, words=words)
        )
    return found


def _text(value: object, default: str) -> str:
    if isinstance(value, str) and value.strip():
        return value.strip()
    return default


def _integer(value: object, default: int) -> int:
    if isinstance(value, bool) or not isinstance(value, (int, float, str)):
        return default
    try:
        return int(value)
    except ValueError:
        return default


def _boolean(value: object, default: bool) -> bool:
    if isinstance(value, bool):
        return value
    if isinstance(value, str):
        text = value.strip().lower()
        if text in {"1", "true", "yes", "on"}:
            return True
        if text in {"0", "false", "no", "off"}:
            return False
    return default
