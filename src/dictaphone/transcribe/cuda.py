"""Locate CUDA libraries shipped as pip wheels and report GPU availability.

``ctranslate2`` (via faster-whisper) loads ``libcublas`` and ``libcudnn`` by
soname. The NVIDIA wheels unpack those libraries inside site-packages, which
the dynamic linker does not search. Loading them with ``RTLD_GLOBAL`` before
``ctranslate2`` is imported makes the already-resident libraries satisfy the
soname lookup. ``LD_LIBRARY_PATH`` is also extended so child processes see them.
"""

from __future__ import annotations

import ctypes
import importlib.util
import os
import threading
from pathlib import Path

_LOCK = threading.RLock()
_PRELOADED: list[str] | None = None
_PROBE: dict[str, tuple[str, str]] = {}

_WHEEL_MODULES = (
    "nvidia.cublas.lib",
    "nvidia.cudnn.lib",
    "nvidia.cuda_nvrtc.lib",
)


def preload_nvidia_libs() -> list[str]:
    """Load pip NVIDIA shared libraries into this process. Safe to call twice."""
    global _PRELOADED
    with _LOCK:
        if _PRELOADED is not None:
            return list(_PRELOADED)
        loaded: list[str] = []
        directories: list[str] = []
        for module_name in _WHEEL_MODULES:
            for directory in _library_dirs(module_name):
                directories.append(str(directory))
                for library in sorted(directory.glob("lib*.so*")):
                    if not library.is_file() or library.is_symlink():
                        continue
                    try:
                        ctypes.CDLL(str(library), mode=ctypes.RTLD_GLOBAL)
                    except OSError:
                        continue
                    loaded.append(str(library))
        _extend_library_path(directories)
        _PRELOADED = loaded
        return list(loaded)


def cuda_device_count() -> tuple[int, str]:
    """Return ``(count, error)``. ``error`` is empty when the probe ran."""
    try:
        import importlib

        module = importlib.import_module("ctranslate2")
        counter = getattr(module, "get_cuda_device_count", None)
        if not callable(counter):
            return 0, "ctranslate2 has no get_cuda_device_count"
        count = counter()
    except Exception as exc:
        return 0, f"{type(exc).__name__}: {exc}"
    if isinstance(count, int):
        return count, ""
    return 0, f"unexpected CUDA device count {count!r}"


def probe_device(requested: str) -> tuple[str, str]:
    """Resolve ``auto`` / ``cuda`` / ``cpu``. Each requested value is cached."""
    with _LOCK:
        cached = _PROBE.get(requested)
        if cached is not None:
            return cached
        resolved = _probe_device(requested)
        _PROBE[requested] = resolved
        return resolved


def _probe_device(requested: str) -> tuple[str, str]:
    if requested == "cpu":
        return "cpu", ""
    if requested not in {"auto", "cuda"}:
        return requested, ""
    preload_nvidia_libs()
    count, error = cuda_device_count()
    if count > 0:
        return "cuda", ""
    if requested == "cuda":
        return "cuda", error or "CUDA was requested but no device is visible"
    return "cpu", error


GPU_AUTO_MODEL = "large-v3-turbo"
CPU_AUTO_MODEL = "small"


def resolve_model(requested: str, device: str) -> str:
    """Pick the model for ``auto``: large-v3-turbo on CUDA, small on CPU.

    On an RTX 4060 both take about 20 s for a 7-minute two-track call once
    loaded, and turbo is clearly more accurate. On CPU turbo is several times
    slower than small.
    """
    if requested not in {"", "auto"}:
        return requested
    return GPU_AUTO_MODEL if device == "cuda" else CPU_AUTO_MODEL


def resolve_compute_type(device: str, requested: str) -> str:
    """Pick float16 on CUDA and int8 on CPU when the setting is ``auto``."""
    if requested != "auto":
        return requested
    if device == "cuda":
        return "float16"
    return "int8"


def _library_dirs(module_name: str) -> list[Path]:
    try:
        spec = importlib.util.find_spec(module_name)
    except (ModuleNotFoundError, ValueError):
        return []
    if spec is None:
        return []
    found: list[Path] = []
    if spec.submodule_search_locations is not None:
        found.extend(Path(item) for item in spec.submodule_search_locations)
    elif spec.origin:
        found.append(Path(spec.origin).parent)
    return [path for path in found if path.is_dir()]


def _extend_library_path(directories: list[str]) -> None:
    if not directories:
        return
    current = os.environ.get("LD_LIBRARY_PATH", "")
    parts = [part for part in current.split(":") if part]
    for directory in directories:
        if directory not in parts:
            parts.insert(0, directory)
    os.environ["LD_LIBRARY_PATH"] = ":".join(parts)
