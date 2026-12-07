"""Render a transcript as txt, markdown, SRT, WebVTT, or JSON."""

from __future__ import annotations

import json
from typing import Literal

from dictaphone.core.dialogue import merge_dialogue
from dictaphone.core.models import DialogueTurn, Speaker, Transcript

ExportFormat = Literal["txt", "md", "srt", "vtt", "json"]
ExportView = Literal["dialogue", "mic", "system"]

_LABEL: dict[Speaker, str] = {"me": "Me", "them": "Them"}


def export_transcript(
    transcript: Transcript,
    *,
    format: ExportFormat,
    view: ExportView = "dialogue",
    title: str = "",
    gap_s: float = 0.8,
) -> str:
    """Render ``transcript``.

    The dialogue view uses the stored turns (the merge from transcription time).
    A per-track view filters the raw segments and merges them with ``gap_s``.
    """
    turns = _turns(transcript, view=view, gap_s=gap_s)
    if format == "txt":
        return _txt(turns)
    if format == "md":
        return _markdown(turns, title=title or transcript.session_id)
    if format == "srt":
        return _srt(turns)
    if format == "vtt":
        return _vtt(turns)
    return _json(transcript, turns, title=title, view=view)


def format_clock(seconds: float, *, comma: bool) -> str:
    """``HH:MM:SS.mmm`` or SRT's ``HH:MM:SS,mmm``."""
    millis = round(max(0.0, seconds) * 1000)
    hours, remainder = divmod(millis, 3_600_000)
    minutes, remainder = divmod(remainder, 60_000)
    secs, ms = divmod(remainder, 1000)
    separator = "," if comma else "."
    return f"{hours:02d}:{minutes:02d}:{secs:02d}{separator}{ms:03d}"


def _turns(transcript: Transcript, *, view: ExportView, gap_s: float) -> list[DialogueTurn]:
    if view == "dialogue":
        return list(transcript.dialogue)
    segments = tuple(segment for segment in transcript.segments if segment.track == view)
    return merge_dialogue(segments, gap_s=gap_s)


def _label(speaker: Speaker) -> str:
    return _LABEL[speaker]


def _txt(turns: list[DialogueTurn]) -> str:
    lines = [
        f"[{format_clock(turn.start, comma=False)}] {_label(turn.speaker)}: {turn.text}"
        for turn in turns
    ]
    if not lines:
        return ""
    return "\n".join(lines) + "\n"


def _markdown(turns: list[DialogueTurn], *, title: str) -> str:
    parts = [f"# {title}", ""]
    if not turns:
        return "\n".join(parts).rstrip() + "\n"
    for turn in turns:
        start = format_clock(turn.start, comma=False)
        end = format_clock(turn.end, comma=False)
        parts.append(f"**{_label(turn.speaker)}** ({start}-{end}): {turn.text}")
        parts.append("")
    return "\n".join(parts).rstrip() + "\n"


def _srt(turns: list[DialogueTurn]) -> str:
    blocks: list[str] = []
    for index, turn in enumerate(turns, start=1):
        blocks.append(
            f"{index}\n"
            f"{format_clock(turn.start, comma=True)} --> {format_clock(turn.end, comma=True)}\n"
            f"{_label(turn.speaker)}: {turn.text}\n"
        )
    if not blocks:
        return ""
    return "\n".join(blocks)


def _vtt(turns: list[DialogueTurn]) -> str:
    cues: list[str] = []
    for turn in turns:
        cues.append(
            f"{format_clock(turn.start, comma=False)} --> {format_clock(turn.end, comma=False)}\n"
            f"{_label(turn.speaker)}: {turn.text}\n"
        )
    if not cues:
        return "WEBVTT\n"
    return "WEBVTT\n\n" + "\n".join(cues)


def _json(
    transcript: Transcript,
    turns: list[DialogueTurn],
    *,
    title: str,
    view: ExportView,
) -> str:
    if view == "dialogue":
        segments = transcript.segments
    else:
        segments = tuple(segment for segment in transcript.segments if segment.track == view)
    document: dict[str, object] = {
        "session_id": transcript.session_id,
        "title": title,
        "model": transcript.model,
        "device": transcript.device,
        "created_at": transcript.created_at,
        "language_mic": transcript.language_mic,
        "language_system": transcript.language_system,
        "view": view,
        "bleed_removed": transcript.bleed_removed,
        "segments": [
            {
                "track": segment.track,
                "speaker": segment.speaker,
                "start": segment.start,
                "end": segment.end,
                "text": segment.text,
                "words": [
                    {"start": word.start, "end": word.end, "text": word.text}
                    for word in segment.words
                ],
            }
            for segment in segments
        ],
        "dialogue": [
            {
                "speaker": turn.speaker,
                "track": turn.track,
                "start": turn.start,
                "end": turn.end,
                "text": turn.text,
            }
            for turn in turns
        ],
    }
    return json.dumps(document, ensure_ascii=False, indent=2, sort_keys=True) + "\n"
