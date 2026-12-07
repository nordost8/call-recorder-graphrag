"""Read and write ``meta.json`` and ``transcript.json`` next to a session."""

from __future__ import annotations

import json
from pathlib import Path
from typing import cast

from dictaphone.core.models import (
    TRACKS,
    DialogueTurn,
    Segment,
    Speaker,
    Transcript,
    Word,
    speaker_for,
)

META_NAME = "meta.json"
TRANSCRIPT_NAME = "transcript.json"


class SidecarError(ValueError):
    """A sidecar file was present but not usable."""


def read_meta(folder: Path) -> dict[str, object] | None:
    """Return the parsed meta object, or None when the file is absent."""
    path = folder / META_NAME
    if not path.is_file():
        return None
    loaded = _load(path)
    if not isinstance(loaded, dict):
        raise SidecarError(f"{path} must be a JSON object")
    return _string_key_dict(loaded)


def write_meta(folder: Path, meta: dict[str, object]) -> None:
    """Write ``meta.json``. Creates the folder when needed."""
    folder.mkdir(parents=True, exist_ok=True)
    _dump(folder / META_NAME, meta)


def read_transcript(folder: Path) -> Transcript | None:
    """Return the transcript, or None when ``transcript.json`` is absent."""
    path = folder / TRANSCRIPT_NAME
    if not path.is_file():
        return None
    loaded = _load(path)
    if not isinstance(loaded, dict):
        raise SidecarError(f"{path} must be a JSON object")
    data = _string_key_dict(loaded)
    session_id = _str(data.get("session_id"), folder.name)
    segments = _segments(data.get("segments"))
    dialogue = _dialogue(data.get("dialogue"))
    if not dialogue and segments:
        from dictaphone.core.dialogue import merge_dialogue

        dialogue = tuple(merge_dialogue(segments, gap_s=0.8))
    return Transcript(
        session_id=session_id,
        model=_str(data.get("model"), ""),
        device=_str(data.get("device"), ""),
        created_at=_str(data.get("created_at"), ""),
        language_mic=_str(data.get("language_mic"), "auto"),
        language_system=_str(data.get("language_system"), "auto"),
        segments=tuple(segments),
        dialogue=dialogue,
        bleed_removed=max(0, int(_float(data.get("bleed_removed")))),
    )


def write_transcript(folder: Path, transcript: Transcript) -> None:
    """Write ``transcript.json`` in the stable export schema (dialogue view)."""
    from dictaphone.core.export import export_transcript

    folder.mkdir(parents=True, exist_ok=True)
    text = export_transcript(transcript, format="json", view="dialogue", title="")
    (folder / TRANSCRIPT_NAME).write_text(text, encoding="utf-8")


def _segments(value: object) -> list[Segment]:
    if not isinstance(value, list):
        return []
    found: list[Segment] = []
    for item in value:
        if not isinstance(item, dict):
            continue
        raw = _string_key_dict(item)
        track = raw.get("track")
        if track not in TRACKS:
            continue
        text = raw.get("text")
        if not isinstance(text, str) or not text.strip():
            continue
        start = _float(raw.get("start"))
        end = _float(raw.get("end"))
        if end < start:
            end = start
        speaker: Speaker = speaker_for(track)
        found.append(
            Segment(
                track=track,
                start=start,
                end=end,
                text=text.strip(),
                speaker=speaker,
                words=tuple(_words(raw.get("words"))),
            )
        )
    return found


def _words(value: object) -> list[Word]:
    if not isinstance(value, list):
        return []
    found: list[Word] = []
    for item in value:
        if not isinstance(item, dict):
            continue
        raw = _string_key_dict(item)
        text = raw.get("text")
        if not isinstance(text, str):
            continue
        found.append(Word(start=_float(raw.get("start")), end=_float(raw.get("end")), text=text))
    return found


def _dialogue(value: object) -> tuple[DialogueTurn, ...]:
    if not isinstance(value, list):
        return ()
    found: list[DialogueTurn] = []
    for item in value:
        if not isinstance(item, dict):
            continue
        raw = _string_key_dict(item)
        track = raw.get("track")
        text = raw.get("text")
        if track not in TRACKS or not isinstance(text, str) or not text.strip():
            continue
        start = _float(raw.get("start"))
        end = _float(raw.get("end"))
        found.append(
            DialogueTurn(
                speaker=speaker_for(track),
                track=track,
                start=start,
                end=end if end >= start else start,
                text=text.strip(),
            )
        )
    return tuple(found)


def _load(path: Path) -> object:
    try:
        raw = path.read_text(encoding="utf-8")
        return cast(object, json.loads(raw))
    except (OSError, UnicodeError, json.JSONDecodeError) as exc:
        raise SidecarError(f"cannot read {path}: {exc}") from exc


def _dump(path: Path, payload: dict[str, object]) -> None:
    path.write_text(
        json.dumps(payload, ensure_ascii=False, indent=2, sort_keys=True) + "\n",
        encoding="utf-8",
    )


def _string_key_dict(value: dict[object, object]) -> dict[str, object]:
    out: dict[str, object] = {}
    for key, item in value.items():
        if isinstance(key, str):
            out[key] = item
    return out


def _str(value: object, default: str) -> str:
    return value if isinstance(value, str) else default


def _float(value: object) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return 0.0
    return float(value)
