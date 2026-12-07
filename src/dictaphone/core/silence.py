"""Stop a forgotten recording after a long stretch of silence on both tracks."""

from __future__ import annotations

import time
from collections.abc import Callable

from dictaphone.core.models import Levels

SILENCE_PEAK = 0.02


class SilenceWatch:
    """Feed live levels; ``feed`` returns True once both tracks stayed quiet for ``limit_s``.

    A track is quiet while its peak is under ``SILENCE_PEAK`` (2 % of full scale,
    above the noise floor of a muted or idle input and below speech). ``limit_s``
    of 0 disables the watch.
    """

    def __init__(self, limit_s: float, clock: Callable[[], float] = time.monotonic) -> None:
        self.limit_s = max(0.0, limit_s)
        self._clock = clock
        self._quiet_since: float | None = None

    def reset(self) -> None:
        self._quiet_since = None

    def feed(self, levels: Levels) -> bool:
        if self.limit_s <= 0:
            return False
        now = self._clock()
        if levels.mic_peak >= SILENCE_PEAK or levels.system_peak >= SILENCE_PEAK:
            self._quiet_since = None
            return False
        if self._quiet_since is None:
            self._quiet_since = now
        return now - self._quiet_since >= self.limit_s
