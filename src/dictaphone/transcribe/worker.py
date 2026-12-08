"""Single background thread that drains the transcription job queue."""

from __future__ import annotations

import logging
import threading
from collections.abc import Callable, Mapping
from pathlib import Path

from dictaphone.core.config import Config
from dictaphone.core.store import Store
from dictaphone.transcribe.base import EngineFactory, TranscriptionCancelled
from dictaphone.transcribe.service import load_options_json, resolve_options, transcribe_session

_LOG = logging.getLogger(__name__)
Publish = Callable[[str, Mapping[str, object]], None]


class Worker:
    """Claim queued jobs one at a time. Cancellation is checked between segments."""

    def __init__(
        self,
        store: Store,
        config: Config | Callable[[], Config],
        factory: EngineFactory,
        publish: Publish | None = None,
    ) -> None:
        self._store = store
        if isinstance(config, Config):
            frozen = config

            def _read() -> Config:
                return frozen

            self._config_source: Callable[[], Config] = _read
        else:
            self._config_source = config
        self._factory = factory
        self._publish = publish or (lambda _event, _payload: None)
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None
        self._flags: dict[str, threading.Event] = {}
        self._lock = threading.Lock()

    def start(self) -> None:
        if self._thread is not None and self._thread.is_alive():
            return
        self._stop.clear()
        self._thread = threading.Thread(
            target=self._loop, name="dictaphone-transcribe", daemon=True
        )
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()
        with self._lock:
            flags = list(self._flags.values())
        for flag in flags:
            flag.set()
        thread = self._thread
        if thread is not None:
            thread.join(timeout=5)

    def request_cancel(self, job_id: str) -> None:
        """Signal the running job, if this process is the one executing it."""
        with self._lock:
            flag = self._flags.get(job_id)
        if flag is not None:
            flag.set()

    def _loop(self) -> None:
        while not self._stop.is_set():
            job = self._store.claim_next_job()
            if job is None:
                self._stop.wait(0.05)
                continue
            self._run(job.id, job.session_id, job.options_json)

    def _run(self, job_id: str, session_id: str, options_json: str) -> None:
        flag = threading.Event()
        with self._lock:
            self._flags[job_id] = flag
        try:
            current = self._store.get_job(job_id)
            if current is None or current.status == "cancelled" or flag.is_set():
                return
            options = resolve_options(self._config_source(), load_options_json(options_json))
            engine = self._factory(options.model, options.device, options.compute_type)

            def on_progress(fraction: float) -> None:
                if flag.is_set():
                    raise TranscriptionCancelled()
                self._store.update_progress(job_id, fraction)
                self._publish(
                    "job",
                    {
                        "id": job_id,
                        "session_id": session_id,
                        "status": "running",
                        "progress": fraction,
                    },
                )

            transcribe_session(
                self._store,
                engine,
                session_id,
                options,
                gap_s=self._config_source().dialogue.merge_gap_s,
                drop_bleed=self._config_source().dialogue.drop_mic_bleed,
                on_progress=on_progress,
                should_cancel=flag.is_set,
            )
            self._store.finish_job(job_id, status="done", progress=1.0, error=None)
            self._publish(
                "job",
                {"id": job_id, "session_id": session_id, "status": "done", "progress": 1.0},
            )
            self._publish("transcript.ready", {"id": session_id, "job_id": job_id})
            self._maybe_summarize(session_id)
            self._maybe_graph(session_id)
        except TranscriptionCancelled:
            self._store.finish_job(job_id, status="cancelled", progress=0.0, error=None)
            self._publish(
                "job",
                {"id": job_id, "session_id": session_id, "status": "cancelled", "progress": 0.0},
            )
        except Exception as exc:
            _LOG.exception("transcription job %s failed", job_id)
            message = str(exc) or exc.__class__.__name__
            self._store.finish_job(job_id, status="failed", progress=0.0, error=message)
            self._publish(
                "job",
                {
                    "id": job_id,
                    "session_id": session_id,
                    "status": "failed",
                    "progress": 0.0,
                    "error": message,
                },
            )
        finally:
            with self._lock:
                self._flags.pop(job_id, None)

    def _maybe_summarize(self, session_id: str) -> None:
        """Write summary.md when a provider is configured. Failures stay in the log."""
        settings = self._config_source().summary
        if settings.provider == "off":
            return
        from dictaphone.summary import SummaryError, summarize, write_summary

        transcript = self._store.transcript_for(session_id)
        session = self._store.get(session_id)
        if transcript is None or session is None:
            return
        try:
            text = summarize(transcript, settings)
        except SummaryError:
            _LOG.warning("summary failed for %s", session_id, exc_info=True)
            return
        try:
            write_summary(Path(session.folder), text)
        except OSError:
            _LOG.warning("could not write summary.md for %s", session_id, exc_info=True)
            return
        self._publish("summary.ready", {"id": session_id})

    def _maybe_graph(self, session_id: str) -> None:
        """Add the session to the knowledge graph when a provider is configured."""
        settings = self._config_source().summary
        if settings.provider == "off" or not settings.graph:
            return
        from dictaphone.graph.extract import ExtractionError
        from dictaphone.graph.service import GraphUnavailable, index_session, make_complete
        from dictaphone.graph.store import graph_for
        from dictaphone.summary import SummaryError

        try:
            complete, model = make_complete(settings)
            record = index_session(
                self._store,
                graph_for(self._store.state_dir),
                session_id,
                complete,
                model=model,
            )
        except (GraphUnavailable, ExtractionError, SummaryError):
            _LOG.warning("knowledge graph failed for %s", session_id, exc_info=True)
            return
        if record is not None:
            self._publish(
                "graph.ready",
                {"id": session_id, "entities": record.entities, "facts": record.facts},
            )
