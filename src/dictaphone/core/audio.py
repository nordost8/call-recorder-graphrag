"""WAV inspection, level meters, waveform peaks, and ffmpeg helpers.

Level math matches v0: 16-bit samples, full scale 32768, peak and RMS as
percent of full scale. Live meters and the API use fractions (percent / 100).
Long files are read in chunks so a multi-hour recording is not loaded at once.
"""

from __future__ import annotations

import math
import shutil
import struct
import subprocess
import sys
import wave
from array import array
from dataclasses import dataclass
from pathlib import Path

from dictaphone.core.models import Levels, TrackName

_FULL_SCALE = 32768.0
_AUDIO_NAMES: dict[TrackName, tuple[str, ...]] = {
    "mic": ("mic.wav", "mic.opus", "mic.ogg", "mic.flac"),
    "system": ("system.wav", "system.opus", "system.ogg", "system.flac"),
}


class AudioError(RuntimeError):
    """ffmpeg or a media file could not be processed."""


@dataclass(frozen=True)
class WavInfo:
    channels: int
    sample_rate: int
    sampwidth: int
    frames: int
    duration_s: float


@dataclass(frozen=True)
class LevelReport:
    """Peak and RMS in percent of 16-bit full scale, same units v0 printed."""

    peak_pct: float
    rms_pct: float


@dataclass(frozen=True)
class PeakData:
    duration_s: float
    peaks: list[list[float]]


def write_wav(
    path: Path,
    *,
    seconds: float,
    rate: int = 16000,
    channels: int = 1,
    freq: float = 440.0,
    amplitude: int = 8000,
) -> None:
    """Write a 16-bit PCM WAV. Used by the fake backend and tests."""
    count = max(1, int(seconds * rate))
    samples = array("h")
    for frame in range(count):
        value = int(amplitude * math.sin(2.0 * math.pi * freq * (frame / rate)))
        for _ in range(channels):
            samples.append(value)
    if sys.byteorder == "big":
        samples.byteswap()
    path.parent.mkdir(parents=True, exist_ok=True)
    with wave.open(str(path), "wb") as handle:
        handle.setnchannels(channels)
        handle.setsampwidth(2)
        handle.setframerate(rate)
        handle.writeframes(samples.tobytes())


def wav_info(path: Path) -> WavInfo | None:
    """Read a WAV header. Returns None when the file is missing or not PCM WAV."""
    if not path.is_file():
        return None
    try:
        with wave.open(str(path), "rb") as handle:
            frames = handle.getnframes()
            rate = handle.getframerate()
            return WavInfo(
                channels=handle.getnchannels(),
                sample_rate=rate,
                sampwidth=handle.getsampwidth(),
                frames=frames,
                duration_s=(frames / float(rate)) if rate else 0.0,
            )
    except (wave.Error, OSError, EOFError):
        return None


def media_duration(path: Path) -> float:
    """Duration in seconds for WAV (stdlib) or anything ffprobe understands."""
    info = wav_info(path)
    if info is not None:
        return info.duration_s
    if not path.is_file():
        return 0.0
    ffprobe = shutil.which("ffprobe")
    if ffprobe is None:
        return 0.0
    try:
        result = subprocess.run(
            [
                ffprobe,
                "-v",
                "error",
                "-show_entries",
                "format=duration",
                "-of",
                "default=noprint_wrappers=1:nokey=1",
                str(path),
            ],
            capture_output=True,
            text=True,
            check=False,
            timeout=30,
        )
    except (OSError, subprocess.TimeoutExpired):
        return 0.0
    try:
        return max(0.0, float(result.stdout.strip()))
    except ValueError:
        return 0.0


def find_track(folder: Path, track: TrackName) -> Path | None:
    """Return the on-disk file for a track, preferring WAV over compressed audio."""
    for name in _AUDIO_NAMES[track]:
        candidate = folder / name
        if candidate.is_file():
            return candidate
    return None


def track_files(folder: Path) -> dict[str, str]:
    """Map ``mic`` / ``system`` to the file name that is actually present."""
    found: dict[str, str] = {}
    for track in ("mic", "system"):
        path = find_track(folder, track)
        if path is not None:
            found[track] = path.name
    return found


def is_compressed(folder: Path) -> bool:
    """True when audio is opus/flac only and the WAV masters are gone."""
    has_wav = any((folder / name).is_file() for name in ("mic.wav", "system.wav"))
    has_other = any(
        (folder / name).is_file()
        for name in ("mic.opus", "system.opus", "mic.ogg", "system.ogg", "mic.flac", "system.flac")
    )
    return has_other and not has_wav


def analyze_level(path: Path) -> LevelReport | None:
    """Peak and RMS of a 16-bit WAV. None when the file is not 16-bit PCM."""
    if not path.is_file():
        return None
    peak = 0
    sum_sq = 0
    count = 0
    try:
        with wave.open(str(path), "rb") as handle:
            if handle.getsampwidth() != 2:
                return None
            while True:
                raw = handle.readframes(65536)
                if not raw:
                    break
                samples = _samples_from_bytes(raw)
                for sample in samples:
                    magnitude = abs(sample)
                    if magnitude > peak:
                        peak = magnitude
                    sum_sq += sample * sample
                    count += 1
    except (wave.Error, OSError):
        return None
    if count == 0:
        return None
    rms = (sum_sq / count) ** 0.5
    return LevelReport(peak_pct=peak / _FULL_SCALE * 100.0, rms_pct=rms / _FULL_SCALE * 100.0)


def tail_level(path: Path, *, window_s: float = 0.25) -> LevelReport | None:
    """Peak and RMS of the last ``window_s`` of a growing WAV.

    pw-record keeps the file open and the header size is often stale, so this
    reads the tail of the data payload instead of trusting ``nframes``.
    """
    located = _wav_data_offset(path)
    if located is None:
        return None
    offset, channels, width = located
    if width != 2 or channels < 1:
        return None
    try:
        size = path.stat().st_size
    except OSError:
        return None
    payload = max(0, size - offset)
    frame = channels * width
    if frame <= 0 or payload < frame:
        return None
    window_bytes = int(window_s * 48000) * frame
    take = min(payload - (payload % frame), max(frame, window_bytes))
    start = size - take
    try:
        with path.open("rb") as handle:
            handle.seek(start)
            raw = handle.read(take)
    except OSError:
        return None
    samples = _samples_from_bytes(raw)
    return _report(samples)


def levels_for(folder: Path) -> Levels:
    """Live or final meters for both tracks, as fractions of full scale."""
    mic = _fraction(tail_level(folder / "mic.wav") or analyze_level(folder / "mic.wav"))
    system = _fraction(tail_level(folder / "system.wav") or analyze_level(folder / "system.wav"))
    return Levels(mic_peak=mic[0], mic_rms=mic[1], system_peak=system[0], system_rms=system[1])


def level_verdict_line(label: str, report: LevelReport | None) -> str:
    """One terminal line, same wording and thresholds as v0."""
    if report is None:
        return f"    {label}: рівень — не вдалось прочитати (не 16-біт WAV?)"
    base = f"    {label}: peak {report.peak_pct:5.1f}%  RMS {report.rms_pct:5.1f}%  "
    if report.peak_pct > 98.0:
        verdict = "⚠ КЛІПІНГ — зменш гучність мікрофона і перезапиши"
    elif report.peak_pct < 5.0:
        verdict = "⚠ ДУЖЕ ТИХО — говори ближче до мікрофона / підніми гучність"
    elif report.rms_pct < 1.0:
        verdict = "⚠ низький RMS — можлива тиша/шум замість голосу, перевір файл"
    else:
        verdict = "✓ ОК"
    return base + verdict


def peaks(path: Path, buckets: int = 200) -> PeakData:
    """Min/max envelope normalised to -1..1. ``buckets`` is clamped to 1..4000.

    Samples are folded into buckets while reading, so a long recording is not
    held in memory.
    """
    count = max(1, min(int(buckets), 4000))
    info = wav_info(path)
    if info is not None:
        return _peaks_wav(path, info, count)
    duration = media_duration(path)
    expected = max(1, round(duration * 16000))
    return _peaks_stream(_ffmpeg_chunks(path), expected, count, duration)


def iter_mono(path: Path) -> _SampleIter:
    """Yield mono 16-bit samples, averaging channels. Decodes non-WAV via ffmpeg."""
    if path.suffix.lower() == ".wav":
        return _WavMono(path)
    return _FfmpegMono(path)


def encode_opus(source: Path, dest: Path, *, bitrate: str = "32k") -> None:
    """Encode ``source`` to Opus with ffmpeg."""
    _require_ffmpeg()
    dest.parent.mkdir(parents=True, exist_ok=True)
    _run_ffmpeg(
        [
            "-i",
            str(source),
            "-c:a",
            "libopus",
            "-b:a",
            bitrate,
            str(dest),
        ]
    )


def compress_folder(folder: Path, *, bitrate: str = "32k", keep_wav: bool = True) -> list[Path]:
    """Encode each WAV track to Opus. Returns the opus paths that were written."""
    written: list[Path] = []
    for stem in ("mic", "system"):
        wav_path = folder / f"{stem}.wav"
        if not wav_path.is_file():
            continue
        opus_path = folder / f"{stem}.opus"
        encode_opus(wav_path, opus_path, bitrate=bitrate)
        written.append(opus_path)
        if not keep_wav:
            wav_path.unlink()
    return written


def ensure_mix(folder: Path, cache_path: Path) -> Path:
    """Build a mixed WAV preview in ``cache_path`` and return it.

    A single track is copied (WAV) or decoded into the cache. The cache is
    rebuilt when a source is newer. Nothing is written into ``folder``.
    """
    mic = find_track(folder, "mic")
    system = find_track(folder, "system")
    sources = [path for path in (mic, system) if path is not None]
    if not sources:
        raise AudioError("session has no audio")
    if len(sources) == 1 and sources[0].suffix.lower() == ".wav":
        return sources[0]
    newest = max(path.stat().st_mtime for path in sources)
    if cache_path.is_file() and cache_path.stat().st_mtime >= newest:
        return cache_path
    _require_ffmpeg()
    cache_path.parent.mkdir(parents=True, exist_ok=True)
    if len(sources) == 1:
        _run_ffmpeg(["-i", str(sources[0]), "-c:a", "pcm_s16le", str(cache_path)])
        return cache_path
    _run_ffmpeg(
        [
            "-i",
            str(sources[0]),
            "-i",
            str(sources[1]),
            "-filter_complex",
            "[0:a][1:a]amix=inputs=2:duration=longest:normalize=0",
            "-c:a",
            "pcm_s16le",
            str(cache_path),
        ]
    )
    return cache_path


class _SampleIter:
    def __iter__(self) -> _SampleIter:
        return self

    def __next__(self) -> int:
        raise NotImplementedError


class _WavMono(_SampleIter):
    def __init__(self, path: Path) -> None:
        try:
            # Owned until iteration finishes; a context manager would close it now.
            self._handle = wave.open(str(path), "rb")  # noqa: SIM115
        except (wave.Error, OSError) as exc:
            raise AudioError(f"cannot read {path}: {exc}") from exc
        if self._handle.getsampwidth() != 2:
            self._handle.close()
            raise AudioError(f"{path} is not 16-bit PCM")
        self._channels = self._handle.getnchannels()
        self._buffer: list[int] = []

    def __next__(self) -> int:
        if not self._buffer:
            raw = self._handle.readframes(8192)
            if not raw:
                self._handle.close()
                raise StopIteration
            samples = list(_samples_from_bytes(raw))
            if self._channels <= 1:
                self._buffer = samples
            else:
                width = self._channels
                mixed: list[int] = []
                for index in range(0, len(samples) - width + 1, width):
                    frame = samples[index : index + width]
                    mixed.append(int(sum(frame) / width))
                self._buffer = mixed
        if not self._buffer:
            self._handle.close()
            raise StopIteration
        return self._buffer.pop(0)

    def __del__(self) -> None:
        handle = getattr(self, "_handle", None)
        if handle is not None:
            handle.close()


class _FfmpegMono(_SampleIter):
    def __init__(self, path: Path, rate: int | None = None) -> None:
        _require_ffmpeg()
        command = ["ffmpeg", "-v", "error", "-i", str(path), "-f", "s16le", "-ac", "1"]
        if rate is not None:
            command.extend(["-ar", str(rate)])
        command.append("-")
        try:
            self._proc = subprocess.Popen(
                command,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
            )
        except OSError as exc:
            raise AudioError(f"ffmpeg failed: {exc}") from exc
        self._buffer = array("h")

    def __next__(self) -> int:
        if not self._buffer:
            stdout = self._proc.stdout
            if stdout is None:
                raise StopIteration
            raw = stdout.read(8192)
            if not raw:
                self._proc.wait(timeout=30)
                raise StopIteration
            self._buffer = _samples_from_bytes(raw)
        if not self._buffer:
            raise StopIteration
        value = int(self._buffer.pop(0))
        return value

    def __del__(self) -> None:
        proc = getattr(self, "_proc", None)
        if proc is not None and proc.poll() is None:
            proc.kill()


def _samples_from_bytes(raw: bytes) -> array[int]:
    usable = raw[: len(raw) - (len(raw) % 2)]
    samples: array[int] = array("h")
    samples.frombytes(usable)
    if sys.byteorder == "big":
        samples.byteswap()
    return samples


def _report(samples: array[int] | list[int]) -> LevelReport | None:
    count = len(samples)
    if count == 0:
        return None
    peak = 0
    sum_sq = 0
    for sample in samples:
        magnitude = abs(int(sample))
        if magnitude > peak:
            peak = magnitude
        sum_sq += int(sample) * int(sample)
    rms = (sum_sq / count) ** 0.5
    return LevelReport(peak_pct=peak / _FULL_SCALE * 100.0, rms_pct=rms / _FULL_SCALE * 100.0)


def _fraction(report: LevelReport | None) -> tuple[float, float]:
    if report is None:
        return (0.0, 0.0)
    return (report.peak_pct / 100.0, report.rms_pct / 100.0)


def _wav_data_offset(path: Path) -> tuple[int, int, int] | None:
    """Return ``(data_offset, channels, sample_width_bytes)`` or None."""
    try:
        with path.open("rb") as handle:
            header = handle.read(12)
            if len(header) < 12 or header[0:4] != b"RIFF" or header[8:12] != b"WAVE":
                return None
            channels = 1
            width = 2
            while True:
                chunk = handle.read(8)
                if len(chunk) < 8:
                    return None
                chunk_id, size = struct.unpack("<4sI", chunk)
                if chunk_id == b"fmt ":
                    fmt = handle.read(size)
                    if len(fmt) >= 16:
                        channels = struct.unpack_from("<H", fmt, 2)[0] or 1
                        bits = struct.unpack_from("<H", fmt, 14)[0]
                        width = max(1, bits // 8)
                    if size % 2:
                        handle.read(1)
                elif chunk_id == b"data":
                    return (handle.tell(), channels, width)
                else:
                    handle.seek(size + (size % 2), 1)
    except (OSError, struct.error):
        return None


_CHUNK_FRAMES = 1 << 18
_PEAK_CACHE: dict[tuple[str, int, int, int], PeakData] = {}
_PEAK_CACHE_MAX = 64


def _peaks_wav(path: Path, info: WavInfo, buckets: int) -> PeakData:
    """Min/max envelope of a 16-bit WAV.

    Each bucket is folded with the C ``min``/``max`` builtins over the raw
    interleaved samples, so a multi-channel file shows the envelope of all
    channels together. Results are cached by path, size, mtime, and bucket count.
    """
    if info.frames <= 0 or info.sampwidth != 2:
        return PeakData(duration_s=info.duration_s, peaks=[])
    try:
        stat = path.stat()
    except OSError as exc:
        raise AudioError(f"cannot read {path}: {exc}") from exc
    key = (str(path), stat.st_size, stat.st_mtime_ns, buckets)
    cached = _PEAK_CACHE.get(key)
    if cached is not None:
        return cached
    per_bucket = max(1, math.ceil(info.frames / buckets))
    envelope: list[list[float]] = []
    try:
        with wave.open(str(path), "rb") as handle:
            remaining = info.frames
            while remaining > 0:
                want = min(per_bucket, remaining)
                lo: int | None = None
                hi: int | None = None
                left = want
                while left > 0:
                    raw = handle.readframes(min(left, _CHUNK_FRAMES))
                    if not raw:
                        remaining = 0
                        break
                    samples = _samples_from_bytes(raw)
                    left -= len(raw) // (2 * max(1, handle.getnchannels()))
                    if not samples:
                        continue
                    chunk_lo = min(samples)
                    chunk_hi = max(samples)
                    lo = chunk_lo if lo is None else min(lo, chunk_lo)
                    hi = chunk_hi if hi is None else max(hi, chunk_hi)
                if lo is not None and hi is not None:
                    envelope.append([lo / _FULL_SCALE, hi / _FULL_SCALE])
                remaining -= want
    except (wave.Error, OSError) as exc:
        raise AudioError(f"cannot read {path}: {exc}") from exc
    data = PeakData(duration_s=info.duration_s, peaks=envelope)
    if len(_PEAK_CACHE) >= _PEAK_CACHE_MAX:
        _PEAK_CACHE.pop(next(iter(_PEAK_CACHE)))
    _PEAK_CACHE[key] = data
    return data


def _peaks_stream(
    chunks: _SampleIter | object,
    expected: int,
    buckets: int,
    duration: float,
) -> PeakData:
    per_bucket = max(1, math.ceil(expected / buckets))
    envelope: list[list[float]] = []
    lo = 0
    hi = 0
    filled = 0
    started = False
    iterator = chunks if isinstance(chunks, _SampleIter) else iter(())
    for sample in iterator:
        if not started:
            lo = sample
            hi = sample
            started = True
        else:
            lo = min(lo, sample)
            hi = max(hi, sample)
        filled += 1
        if filled >= per_bucket:
            envelope.append([lo / _FULL_SCALE, hi / _FULL_SCALE])
            started = False
            filled = 0
    if started:
        envelope.append([lo / _FULL_SCALE, hi / _FULL_SCALE])
    return PeakData(duration_s=duration, peaks=envelope)


def _ffmpeg_chunks(path: Path) -> _FfmpegMono:
    return _FfmpegMono(path, rate=16000)


def _require_ffmpeg() -> None:
    if shutil.which("ffmpeg") is None:
        raise AudioError("ffmpeg is not installed")


def _run_ffmpeg(args: list[str]) -> None:
    try:
        result = subprocess.run(
            ["ffmpeg", "-y", "-hide_banner", "-loglevel", "error", *args],
            capture_output=True,
            check=False,
            timeout=600,
        )
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise AudioError(f"ffmpeg failed: {exc}") from exc
    if result.returncode != 0:
        detail = result.stderr.decode("utf-8", errors="replace").strip()
        raise AudioError(detail or f"ffmpeg exited {result.returncode}")
