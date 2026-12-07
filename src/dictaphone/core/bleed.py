"""Detect microphone segments that are only speaker bleed of the system track.

On a call without headphones the microphone also hears the loudspeakers.
Whisper then transcribes the other side twice: once from system audio and
once, quieter and often garbled or translated, from the microphone.

A microphone segment is bleed when, over its time span,

* the system track is much louder than the microphone (``min_ratio``), and
* the loudness envelopes of both tracks move together (Pearson correlation of
  log RMS in 50 ms frames, best over a 0-300 ms microphone lag, at least
  ``min_correlation``).

Both conditions are required. Own speech over the other side has a low or
negative correlation and is kept. Measured on a real two-track call: bleed
lines had correlation 0.5-0.87 and a 4-40x level ratio; own lines had
correlation below 0.45 or a quiet system track.

Only 16-bit WAV is analysed, streamed in one-second chunks. numpy is used
when installed (it comes with the transcription extras); without it, or for
compressed tracks, nothing is flagged.
"""

from __future__ import annotations

import importlib
import math
import wave
from collections.abc import Sequence
from pathlib import Path
from typing import Any

from dictaphone.core.models import Segment

HOP_S = 0.05
MAX_LAG_FRAMES = 6
MIN_FRAMES = 6


def bleed_indices(
    mic: Path,
    system: Path,
    segments: Sequence[Segment],
    *,
    min_ratio: float = 4.0,
    min_correlation: float = 0.45,
) -> set[int]:
    """Return indices into ``segments`` of microphone segments that are bleed."""
    np = _numpy()
    if np is None or mic.suffix.lower() != ".wav" or system.suffix.lower() != ".wav":
        return set()
    mic_env = envelope(mic)
    sys_env = envelope(system)
    if mic_env is None or sys_env is None:
        return set()
    length = min(len(mic_env), len(sys_env))
    mic_arr = np.asarray(mic_env[:length], dtype=np.float64)
    sys_arr = np.asarray(sys_env[:length], dtype=np.float64)
    mic_log = np.log(mic_arr + 1.0)
    sys_log = np.log(sys_arr + 1.0)
    found: set[int] = set()
    for index, segment in enumerate(segments):
        if segment.track != "mic":
            continue
        start = max(0, int(segment.start / HOP_S))
        end = min(length, max(start + MIN_FRAMES, math.ceil(segment.end / HOP_S)))
        if end - start < MIN_FRAMES:
            continue
        mic_level = float(np.median(mic_arr[start:end]))
        sys_level = float(np.median(sys_arr[start:end]))
        if sys_level < min_ratio * max(mic_level, 1.0):
            continue
        if _best_correlation(np, mic_log, sys_log, start, end) >= min_correlation:
            found.add(index)
    return found


def drop_bleed(
    mic: Path | None,
    system: Path | None,
    segments: Sequence[Segment],
) -> tuple[list[Segment], int]:
    """Return ``segments`` without bleed lines, and how many were removed."""
    if mic is None or system is None:
        return list(segments), 0
    flagged = bleed_indices(mic, system, segments)
    kept = [segment for index, segment in enumerate(segments) if index not in flagged]
    return kept, len(flagged)


def envelope(path: Path, hop_s: float = HOP_S) -> list[float] | None:
    """RMS per ``hop_s`` frame of a 16-bit WAV, channels averaged. None if unreadable."""
    np = _numpy()
    if np is None:
        return None
    try:
        with wave.open(str(path), "rb") as handle:
            if handle.getsampwidth() != 2:
                return None
            channels = max(1, handle.getnchannels())
            hop = max(1, int(handle.getframerate() * hop_s))
            per_read = hop * max(1, int(1.0 / hop_s))
            out: list[float] = []
            while True:
                raw = handle.readframes(per_read)
                if not raw:
                    break
                usable = len(raw) - len(raw) % (2 * channels)
                samples = np.frombuffer(raw[:usable], dtype="<i2").astype(np.float32)
                mono = samples.reshape(-1, channels).mean(axis=1)
                frames = len(mono) // hop
                if frames == 0:
                    break
                blocks = mono[: frames * hop].reshape(frames, hop)
                out.extend(np.sqrt((blocks * blocks).mean(axis=1)).tolist())
            return out
    except (wave.Error, OSError, EOFError):
        return None


def _best_correlation(np: Any, mic_log: Any, sys_log: Any, start: int, end: int) -> float:
    best = -1.0
    reference = sys_log[start:end]
    if float(reference.std()) < 1e-3:
        return best
    for lag in range(MAX_LAG_FRAMES + 1):
        if end + lag > len(mic_log):
            break
        shifted = mic_log[start + lag : end + lag]
        if float(shifted.std()) < 1e-3:
            continue
        value = float(np.corrcoef(shifted, reference)[0, 1])
        if not math.isnan(value):
            best = max(best, value)
    return best


def _numpy() -> Any:
    try:
        return importlib.import_module("numpy")
    except ImportError:
        return None
