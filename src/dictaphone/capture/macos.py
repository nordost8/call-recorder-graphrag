"""macOS capture is on the roadmap and is not implemented.

The author already has a working macOS capture system and will port it if the
project gets traction. The server, the API, and transcription do not need it.
"""

from __future__ import annotations

from dictaphone.capture.base import CaptureBackend


def macos_backend() -> CaptureBackend:
    """Raise: macOS capture is not implemented."""
    raise NotImplementedError(
        "macOS capture is on the roadmap and is not implemented. "
        "The server and API work on macOS; capture will be ported if the project "
        "gets traction. See docs/SPEC.md."
    )
