"""Golden strings for every export format."""

from __future__ import annotations

from dictaphone.core.export import export_transcript
from dictaphone.core.models import DialogueTurn, Segment, Transcript

_TRANSCRIPT = Transcript(
    session_id="s1",
    model="tiny",
    device="cpu",
    created_at="2026-01-01T00:00:00+00:00",
    language_mic="uk",
    language_system="auto",
    segments=(
        Segment(track="mic", start=0.0, end=1.0, text="Hello", speaker="me"),
        Segment(track="system", start=1.25, end=2.5, text="Привіт", speaker="them"),
    ),
    dialogue=(
        DialogueTurn(speaker="me", track="mic", start=0.0, end=1.0, text="Hello"),
        DialogueTurn(speaker="them", track="system", start=1.25, end=2.5, text="Привіт"),
    ),
)

_TXT = "[00:00:00.000] Me: Hello\n[00:00:01.250] Them: Привіт\n"

_MD = (
    "# Call\n"
    "\n"
    "**Me** (00:00:00.000-00:00:01.000): Hello\n"
    "\n"
    "**Them** (00:00:01.250-00:00:02.500): Привіт\n"
)

_SRT = (
    "1\n"
    "00:00:00,000 --> 00:00:01,000\n"
    "Me: Hello\n"
    "\n"
    "2\n"
    "00:00:01,250 --> 00:00:02,500\n"
    "Them: Привіт\n"
)

_VTT = (
    "WEBVTT\n"
    "\n"
    "00:00:00.000 --> 00:00:01.000\n"
    "Me: Hello\n"
    "\n"
    "00:00:01.250 --> 00:00:02.500\n"
    "Them: Привіт\n"
)

_JSON = """\
{
  "bleed_removed": 0,
  "created_at": "2026-01-01T00:00:00+00:00",
  "device": "cpu",
  "dialogue": [
    {
      "end": 1.0,
      "speaker": "me",
      "start": 0.0,
      "text": "Hello",
      "track": "mic"
    },
    {
      "end": 2.5,
      "speaker": "them",
      "start": 1.25,
      "text": "Привіт",
      "track": "system"
    }
  ],
  "language_mic": "uk",
  "language_system": "auto",
  "model": "tiny",
  "segments": [
    {
      "end": 1.0,
      "speaker": "me",
      "start": 0.0,
      "text": "Hello",
      "track": "mic",
      "words": []
    },
    {
      "end": 2.5,
      "speaker": "them",
      "start": 1.25,
      "text": "Привіт",
      "track": "system",
      "words": []
    }
  ],
  "session_id": "s1",
  "title": "Call",
  "view": "dialogue"
}
"""


def test_txt_golden() -> None:
    assert export_transcript(_TRANSCRIPT, format="txt", title="Call") == _TXT


def test_md_golden() -> None:
    assert export_transcript(_TRANSCRIPT, format="md", title="Call") == _MD


def test_srt_golden() -> None:
    assert export_transcript(_TRANSCRIPT, format="srt", title="Call") == _SRT


def test_vtt_golden() -> None:
    assert export_transcript(_TRANSCRIPT, format="vtt", title="Call") == _VTT


def test_json_golden() -> None:
    assert export_transcript(_TRANSCRIPT, format="json", title="Call") == _JSON


def test_mic_view_drops_the_other_track() -> None:
    text = export_transcript(_TRANSCRIPT, format="txt", view="mic", title="Call")
    assert "Hello" in text
    assert "Привіт" not in text


def test_system_view_drops_the_mic() -> None:
    text = export_transcript(_TRANSCRIPT, format="txt", view="system", title="Call")
    assert "Привіт" in text
    assert "Hello" not in text


def test_empty_transcript() -> None:
    empty = Transcript(
        session_id="s1",
        model="",
        device="",
        created_at="",
        language_mic="uk",
        language_system="auto",
        segments=(),
        dialogue=(),
    )
    assert export_transcript(empty, format="txt", title="Call") == ""
    assert export_transcript(empty, format="md", title="Call") == "# Call\n"
    assert export_transcript(empty, format="srt", title="Call") == ""
    assert export_transcript(empty, format="vtt", title="Call") == "WEBVTT\n"
