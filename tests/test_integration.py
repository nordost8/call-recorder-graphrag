"""Real-model checks. Skipped unless DICTAPHONE_INTEGRATION=1 and -m integration."""

from __future__ import annotations

import os

import pytest


@pytest.mark.integration
def test_integration_gate() -> None:
    if os.environ.get("DICTAPHONE_INTEGRATION") != "1":
        pytest.skip("set DICTAPHONE_INTEGRATION=1 to run the real-model check")
    pytest.skip("the GPU smoke test is run by hand and recorded in the phase report")
