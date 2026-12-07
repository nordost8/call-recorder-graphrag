"""Speaker-bleed detection on synthetic two-track audio."""

from __future__ import annotations

import math
import random
import wave
from array import array
from pathlib import Path

import pytest

from dictaphone.core.bleed import bleed_indices, drop_bleed
from dictaphone.core.models import Segment

pytest.importorskip("numpy")

RATE = 16000


def _bursts(seconds: float, seed: int, active: list[tuple[float, float]]) -> list[float]:
    """Speech-like signal: noise with a syllable-rate envelope inside ``active`` spans."""
    rng = random.Random(seed)
    out: list[float] = []
    for index in range(int(seconds * RATE)):
        t = index / RATE
        on = any(a <= t < b for a, b in active)
        if not on:
            out.append(0.0)
            continue
        syllable = 0.5 + 0.5 * math.sin(2 * math.pi * (3.0 + seed % 3) * t + seed)
        out.append(rng.uniform(-1.0, 1.0) * syllable)
    return out


def _write(path: Path, signal: list[float], gain: float, channels: int = 1) -> None:
    data = array("h")
    for value in signal:
        sample = max(-32767, min(32767, int(value * gain)))
        data.extend([sample] * channels)
    with wave.open(str(path), "wb") as handle:
        handle.setnchannels(channels)
        handle.setsampwidth(2)
        handle.setframerate(RATE)
        handle.writeframes(data.tobytes())


def _seg(track: str, start: float, end: float) -> Segment:
    speaker = "me" if track == "mic" else "them"
    return Segment(track=track, start=start, end=end, text="x", speaker=speaker)  # type: ignore[arg-type]


def _session(tmp_path: Path) -> tuple[Path, Path]:
    them = _bursts(12.0, seed=1, active=[(0.0, 4.0), (8.0, 12.0)])
    own = _bursts(12.0, seed=2, active=[(4.5, 7.5), (8.5, 11.5)])
    delay = int(0.1 * RATE)
    bleed = [0.0] * delay + them[: len(them) - delay]
    mic = [0.06 * b + o for b, o in zip(bleed, own, strict=True)]
    system = tmp_path / "system.wav"
    mic_path = tmp_path / "mic.wav"
    _write(system, them, 20000, channels=2)
    _write(mic_path, mic, 9000)
    return mic_path, system


def test_bleed_is_flagged_and_own_speech_kept(tmp_path: Path) -> None:
    mic, system = _session(tmp_path)
    segments = [
        _seg("system", 0.0, 4.0),
        _seg("mic", 0.2, 3.9),  # bleed only
        _seg("mic", 4.6, 7.4),  # own speech, system silent
        _seg("mic", 8.6, 11.4),  # own speech over the other side
        _seg("system", 8.0, 12.0),
    ]
    assert bleed_indices(mic, system, segments) == {1}
    kept, removed = drop_bleed(mic, system, segments)
    assert removed == 1
    assert [s.start for s in kept] == [0.0, 4.6, 8.6, 8.0]


def test_missing_track_or_compressed_audio_flags_nothing(tmp_path: Path) -> None:
    mic, system = _session(tmp_path)
    segments = [_seg("mic", 0.2, 3.9)]
    assert drop_bleed(None, system, segments) == (segments, 0)
    assert bleed_indices(mic.with_suffix(".opus"), system, segments) == set()


def test_short_segment_is_widened_to_a_minimum_window(tmp_path: Path) -> None:
    mic, system = _session(tmp_path)
    assert bleed_indices(mic, system, [_seg("mic", 1.0, 1.1)]) == {0}
    assert bleed_indices(mic, system, [_seg("mic", 5.0, 5.1)]) == set()
