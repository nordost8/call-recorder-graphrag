"""Windows WASAPI loopback capture.

Phase B will record the default microphone and the default output loopback with
PyAudioWPatch into two WAV files. It is not implemented in this build, and it
would be untested even once it lands. Calling it fails immediately instead of
writing silence.
"""

from __future__ import annotations

from dictaphone.capture.base import CaptureBackend


def wasapi_backend() -> CaptureBackend:
    """Raise: the Windows backend is not in this build."""
    raise NotImplementedError(
        "The WASAPI backend is not included in this build (Phase B). "
        "It will use PyAudioWPatch loopback and is untested. See docs/SPEC.md."
    )
