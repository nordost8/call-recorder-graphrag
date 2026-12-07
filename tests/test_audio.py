"""Level verdicts, peaks, and optional ffmpeg helpers."""

from __future__ import annotations

import os
import shutil
from pathlib import Path

import pytest

from dictaphone.core.audio import (
    LevelReport,
    compress_folder,
    ensure_mix,
    level_verdict_line,
    peaks,
    write_wav,
)

_CLIP = "    МІКРОФОН: peak  99.0%  RMS  10.0%  ⚠ КЛІПІНГ — зменш гучність мікрофона і перезапиши"
_QUIET = (
    "    МІКРОФОН: peak   4.0%  RMS  10.0%  "
    "⚠ ДУЖЕ ТИХО — говори ближче до мікрофона / підніми гучність"
)
_LOW = (
    "    МІКРОФОН: peak  10.0%  RMS   0.5%  "
    "⚠ низький RMS — можлива тиша/шум замість голосу, перевір файл"
)
_OK = "    СИСТЕМА : peak  20.0%  RMS   5.0%  ✓ ОК"
_NONE = "    МІКРОФОН: рівень — не вдалось прочитати (не 16-біт WAV?)"


def test_verdict_lines_match_v0() -> None:
    assert level_verdict_line("МІКРОФОН", LevelReport(99.0, 10.0)) == _CLIP
    assert level_verdict_line("МІКРОФОН", LevelReport(4.0, 10.0)) == _QUIET
    assert level_verdict_line("МІКРОФОН", LevelReport(10.0, 0.5)) == _LOW
    assert level_verdict_line("СИСТЕМА ", LevelReport(20.0, 5.0)) == _OK
    assert level_verdict_line("МІКРОФОН", None) == _NONE


def test_peaks_stay_in_range(tmp_path: Path) -> None:
    path = tmp_path / "tone.wav"
    write_wav(path, seconds=0.2, freq=440.0, amplitude=8000)
    data = peaks(path, buckets=8)
    assert data.peaks
    assert len(data.peaks) <= 8
    for low, high in data.peaks:
        assert -1.0 <= low <= high <= 1.0
    assert any(high > 0.1 for _low, high in data.peaks)


@pytest.mark.skipif(shutil.which("ffmpeg") is None, reason="ffmpeg is not installed")
def test_opus_and_mix(tmp_path: Path) -> None:
    folder = tmp_path / "session"
    folder.mkdir()
    write_wav(folder / "mic.wav", seconds=0.2, channels=1, freq=440.0)
    write_wav(folder / "system.wav", seconds=0.2, channels=2, freq=220.0)
    written = compress_folder(folder, keep_wav=True)
    assert {path.name for path in written} == {"mic.opus", "system.opus"}
    mixed = ensure_mix(folder, tmp_path / "cache" / "mix.wav")
    assert mixed.is_file()
    assert mixed.parent == tmp_path / "cache"
    assert not (folder / "mix.wav").exists()


def test_peaks_cover_long_stereo_file_and_cache(tmp_path: Path) -> None:
    path = tmp_path / "system.wav"
    write_wav(path, seconds=3.0, rate=16000, channels=2, amplitude=12000)
    first = peaks(path, buckets=30)
    assert len(first.peaks) == 30
    assert all(lo <= 0.0 <= hi for lo, hi in first.peaks)
    assert max(hi for _lo, hi in first.peaks) > 0.3
    assert peaks(path, buckets=30) is first
    write_wav(path, seconds=1.0, rate=16000, channels=2, amplitude=12000)
    os.utime(path, ns=(1, 1))
    assert peaks(path, buckets=30) is not first


def test_peaks_more_buckets_than_frames(tmp_path: Path) -> None:
    path = tmp_path / "mic.wav"
    write_wav(path, seconds=0.001, rate=16000)
    data = peaks(path, buckets=4000)
    assert 1 <= len(data.peaks) <= 16
