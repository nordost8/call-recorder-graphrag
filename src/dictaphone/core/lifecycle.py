"""What happens after a recording has landed in the store.

Auto-compress and auto-transcribe are off unless the config says otherwise.
Webhook names are emitted through the supplied callback; delivery itself is
Phase B.
"""

from __future__ import annotations

import logging
from collections.abc import Callable, Mapping
from pathlib import Path

from dictaphone.core.audio import AudioError, compress_folder
from dictaphone.core.config import Config
from dictaphone.core.store import Store
from dictaphone.transcribe.service import options_json

_LOG = logging.getLogger(__name__)
Emit = Callable[[str, Mapping[str, object]], None]


def after_session_saved(
    store: Store,
    config: Config,
    session_id: str,
    *,
    emit: Emit | None = None,
) -> str | None:
    """Notify listeners, maybe compress, maybe enqueue transcription.

    Returns the job id when a transcription was queued.
    """
    session = store.get(session_id)
    if session is None:
        return None
    if emit is not None:
        emit("session.created", {"id": session_id})
        emit("recording.finished", {"id": session_id})
    if config.audio.auto_compress:
        try:
            compress_folder(
                Path(session.folder),
                bitrate=config.audio.opus_bitrate,
                keep_wav=config.audio.keep_wav,
            )
        except AudioError:
            _LOG.warning("auto-compress failed for %s", session_id, exc_info=True)
        else:
            store.ingest_folder(Path(session.folder), preserve_edits=True)
    if not config.transcription.auto_transcribe:
        return None
    job = store.enqueue_job(session_id, options_json(None))
    return job.id
