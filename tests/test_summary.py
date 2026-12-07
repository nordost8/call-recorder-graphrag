"""Summary providers stay off the network. HTTP is a fake poster."""

from __future__ import annotations

from collections.abc import Mapping
from pathlib import Path

import pytest

from dictaphone.core.config import SummarySettings
from dictaphone.core.models import DialogueTurn, Transcript
from dictaphone.summary import (
    SummaryError,
    build_client,
    read_summary,
    render_prompt,
    summarize,
    write_summary,
)


def _transcript() -> Transcript:
    turn = DialogueTurn("me", "mic", 0.0, 1.0, "Send the notes.")
    return Transcript(
        session_id="20260101_010101",
        model="tiny",
        device="cpu",
        created_at="2026-01-01T00:00:00+00:00",
        language_mic="en",
        language_system="auto",
        segments=(),
        dialogue=(turn,),
    )


def test_off_refuses() -> None:
    with pytest.raises(SummaryError, match="off"):
        summarize(_transcript(), SummarySettings())


def test_prompt_includes_dialogue() -> None:
    text = render_prompt("", _transcript())
    assert "me: Send the notes." in text


def test_ollama_and_anthropic_use_the_poster(tmp_path: Path) -> None:
    seen: list[str] = []

    def post(
        url: str,
        headers: Mapping[str, str],
        payload: Mapping[str, object],
        timeout: float,
    ) -> Mapping[str, object]:
        del payload, timeout
        seen.append(url)
        if "anthropic" in url:
            assert headers["x-api-key"] == "test-key"
            return {"content": [{"type": "text", "text": "Anthropic note."}]}
        return {"message": {"role": "assistant", "content": "Ollama note."}}

    ollama = build_client(SummarySettings(provider="ollama", model="tiny-llama"), post=post)
    assert summarize(_transcript(), SummarySettings(provider="ollama"), client=ollama) == (
        "Ollama note."
    )
    anthropic = build_client(
        SummarySettings(provider="anthropic"),
        {"ANTHROPIC_API_KEY": "test-key"},
        post=post,
    )
    assert "Anthropic note." in summarize(
        _transcript(), SummarySettings(provider="anthropic"), client=anthropic
    )
    assert any("11434" in url for url in seen)
    assert any("anthropic.com" in url for url in seen)
    path = write_summary(tmp_path, "Anthropic note.")
    assert read_summary(tmp_path) == "Anthropic note.\n"
    assert path.name == "summary.md"


def test_missing_anthropic_key() -> None:
    with pytest.raises(SummaryError, match="ANTHROPIC_API_KEY"):
        build_client(SummarySettings(provider="anthropic"), {})
