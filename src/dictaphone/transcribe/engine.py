"""faster-whisper wrapper. The library is imported lazily so tests can run without it."""

from __future__ import annotations

import importlib
import threading
from collections.abc import Callable, Iterable, Iterator
from pathlib import Path
from typing import cast

from dictaphone.core.audio import media_duration
from dictaphone.transcribe.base import RawSegment, RawWord, TranscriptionCancelled
from dictaphone.transcribe.cuda import (
    preload_nvidia_libs,
    probe_device,
    resolve_compute_type,
    resolve_model,
)

_CACHE: dict[tuple[str, str, str], object] = {}
_CACHE_LOCK = threading.Lock()


class WhisperEngine:
    """One faster-whisper model, loaded on first use and reused for the same key."""

    name = "faster-whisper"

    def __init__(self, model: str, device: str, compute_type: str) -> None:
        resolved, error = probe_device(device)
        if device == "cuda" and (resolved != "cuda" or error):
            raise RuntimeError(error or "CUDA is not available")
        self.device = resolved
        self.model = resolve_model(model, resolved)
        self.compute_type = resolve_compute_type(self.device, compute_type)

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
        model = _cached_model(self.model, self.device, self.compute_type)
        duration = media_duration(path)
        kwargs: dict[str, object] = {
            "language": language,
            "beam_size": beam_size,
            "vad_filter": vad_filter,
            "word_timestamps": word_timestamps,
        }
        if vad_filter:
            kwargs["vad_parameters"] = {"min_silence_duration_ms": vad_min_silence_ms}
        if prompt:
            kwargs["initial_prompt"] = prompt
        segments_obj = _invoke(model, str(path), kwargs)
        found: list[RawSegment] = []
        for item in segments_obj:
            if should_cancel is not None and should_cancel():
                closer = getattr(segments_obj, "close", None)
                if callable(closer):
                    closer()
                raise TranscriptionCancelled()
            segment = _read_segment(item, word_timestamps=word_timestamps)
            found.append(segment)
            if on_progress is not None:
                fraction = 1.0 if duration <= 0 else min(1.0, segment.end / duration)
                on_progress(fraction)
        if on_progress is not None:
            on_progress(1.0)
        return found


def _cached_model(model: str, device: str, compute_type: str) -> object:
    if device == "cuda":
        preload_nvidia_libs()
    key = (model, device, compute_type)
    with _CACHE_LOCK:
        cached = _CACHE.get(key)
        if cached is not None:
            return cached
        loaded = _build_model(model, device, compute_type)
        _CACHE[key] = loaded
        return loaded


def _build_model(model: str, device: str, compute_type: str) -> object:
    try:
        module = importlib.import_module("faster_whisper")
    except ImportError as exc:
        raise RuntimeError(
            "faster-whisper is not installed. Install the gpu or cpu extra."
        ) from exc
    factory = getattr(module, "WhisperModel", None)
    if not callable(factory):
        raise RuntimeError("faster_whisper.WhisperModel is missing")
    try:
        created: object = cast(object, factory(model, device=device, compute_type=compute_type))
    except Exception as exc:
        raise RuntimeError(f"failed to load model {model} on {device}: {exc}") from exc
    return created


def _invoke(model: object, path: str, kwargs: dict[str, object]) -> Iterator[object]:
    method = getattr(model, "transcribe", None)
    if not callable(method):
        raise RuntimeError("whisper model has no transcribe method")
    try:
        result: object = cast(object, method(path, **kwargs))
    except Exception as exc:
        raise RuntimeError(f"transcription failed: {exc}") from exc
    if isinstance(result, tuple) and result:
        segments: object = result[0]
    else:
        segments = result
    if isinstance(segments, Iterable) and not isinstance(segments, (str, bytes)):
        return iter(cast(Iterable[object], segments))
    raise RuntimeError("whisper returned no segment iterator")


def _read_segment(item: object, *, word_timestamps: bool) -> RawSegment:
    start = _number(getattr(item, "start", 0.0))
    end = _number(getattr(item, "end", start))
    if end < start:
        end = start
    text_value: object = cast(object, getattr(item, "text", ""))
    text = text_value.strip() if isinstance(text_value, str) else str(text_value).strip()
    words: tuple[RawWord, ...] = ()
    if word_timestamps:
        words = tuple(_read_words(getattr(item, "words", None)))
    return RawSegment(start, end, text, words)


def _read_words(value: object) -> list[RawWord]:
    if not isinstance(value, Iterable) or isinstance(value, (str, bytes)):
        return []
    found: list[RawWord] = []
    for item in value:
        token: object = cast(object, getattr(item, "word", ""))
        text = token.strip() if isinstance(token, str) else str(token).strip()
        if not text:
            continue
        start = _number(getattr(item, "start", 0.0))
        end = _number(getattr(item, "end", start))
        found.append(RawWord(start, end if end >= start else start, text))
    return found


def _number(value: object) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return 0.0
    return float(value)
