"""Capture backends.

PipeWire is implemented. WASAPI is implemented and UNTESTED on real Windows.
macOS capture raises NotImplementedError (roadmap).
"""

from __future__ import annotations

import sys

from dictaphone.capture.base import CaptureBackend, Device, RunningCapture
from dictaphone.capture.fake import FakeBackend
from dictaphone.capture.macos import macos_backend
from dictaphone.capture.pipewire import PipeWireBackend
from dictaphone.capture.wasapi import wasapi_backend

__all__ = [
    "CaptureBackend",
    "Device",
    "FakeBackend",
    "PipeWireBackend",
    "RunningCapture",
    "get_backend",
]


def get_backend(name: str = "auto") -> CaptureBackend:
    """Return the capture backend named by config (``auto`` follows the OS)."""
    chosen = name
    if chosen == "auto":
        if sys.platform.startswith("linux"):
            chosen = "pipewire"
        elif sys.platform == "win32":
            chosen = "wasapi"
        elif sys.platform == "darwin":
            chosen = "macos"
        else:
            raise RuntimeError(f"no capture backend for platform {sys.platform}")
    if chosen == "pipewire":
        return PipeWireBackend()
    if chosen == "fake":
        return FakeBackend()
    if chosen == "wasapi":
        return wasapi_backend()
    if chosen == "macos":
        return macos_backend()
    raise ValueError(f"unknown capture backend {name!r}")
