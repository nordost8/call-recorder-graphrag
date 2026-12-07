"""The ``auto`` model follows the resolved device."""

from __future__ import annotations

from dictaphone.transcribe.cuda import resolve_model


def test_auto_model_depends_on_device() -> None:
    assert resolve_model("auto", "cuda") == "large-v3-turbo"
    assert resolve_model("auto", "cpu") == "small"
    assert resolve_model("", "cpu") == "small"
    assert resolve_model("medium", "cuda") == "medium"
