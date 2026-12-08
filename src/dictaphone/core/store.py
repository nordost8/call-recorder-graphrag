"""Session folders plus a SQLite index with FTS5 search.

The index lives in the state directory, not next to the audio. Importing an
existing tree only reads that tree and writes the index, so a v0 folder can be
indexed without changing a single byte inside it.
"""

from __future__ import annotations

import json
import logging
import re
import shutil
import sqlite3
import threading
import uuid
from pathlib import Path
from typing import cast

from dictaphone.core.audio import find_track, is_compressed, media_duration, track_files
from dictaphone.core.config import Config
from dictaphone.core.ids import valid_session_id
from dictaphone.core.models import (
    ImportReport,
    Job,
    JobStatus,
    SearchHit,
    Segment,
    Session,
    Speaker,
    TrackName,
    Transcript,
    session_status,
)
from dictaphone.core.sidecar import (
    SidecarError,
    read_meta,
    read_transcript,
    write_meta,
    write_transcript,
)
from dictaphone.core.timeutil import new_session_id, now_iso, parse_session_stamp

_LOG = logging.getLogger(__name__)
_TOKEN = re.compile(r"\w+", re.UNICODE)
_JOB_STATUSES: frozenset[str] = frozenset({"queued", "running", "done", "failed", "cancelled"})

_SCHEMA = """
CREATE TABLE IF NOT EXISTS sessions (
    id TEXT PRIMARY KEY,
    folder TEXT NOT NULL,
    title TEXT NOT NULL,
    started_at TEXT NOT NULL,
    duration_s REAL NOT NULL,
    devices_json TEXT NOT NULL,
    agent TEXT NOT NULL,
    languages_json TEXT NOT NULL,
    tags_json TEXT NOT NULL,
    notes TEXT NOT NULL,
    has_transcript INTEGER NOT NULL DEFAULT 0,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS sessions_started ON sessions(started_at);
CREATE TABLE IF NOT EXISTS segments (
    id INTEGER PRIMARY KEY,
    session_id TEXT NOT NULL,
    track TEXT NOT NULL,
    speaker TEXT NOT NULL,
    start_s REAL NOT NULL,
    end_s REAL NOT NULL,
    text TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS segments_session ON segments(session_id);
CREATE VIRTUAL TABLE IF NOT EXISTS segments_fts USING fts5(
    text,
    session_id UNINDEXED
);
CREATE TABLE IF NOT EXISTS jobs (
    id TEXT PRIMARY KEY,
    session_id TEXT NOT NULL,
    status TEXT NOT NULL,
    progress REAL NOT NULL,
    error TEXT,
    options_json TEXT NOT NULL,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS jobs_status ON jobs(status, created_at);
"""


class SessionNotFound(KeyError):
    """No session with that id is in the index."""


class JobNotFound(KeyError):
    """No job with that id is in the index."""


class Store:
    """SQLite-backed index over session folders."""

    def __init__(
        self,
        data_dir: Path,
        state_dir: Path,
        *,
        languages: dict[str, str] | None = None,
    ) -> None:
        self.data_dir = data_dir
        self.state_dir = state_dir
        self.db_path = state_dir / "index.sqlite"
        self.default_languages = {"mic": "uk", "system": "auto"}
        if languages:
            for key in ("mic", "system"):
                value = languages.get(key)
                if isinstance(value, str) and value:
                    self.default_languages[key] = value
        self._lock = threading.RLock()

    @classmethod
    def open(cls, config: Config) -> Store:
        """Create directories if needed and open (or create) the index."""
        config.state_dir.mkdir(parents=True, exist_ok=True)
        config.data_dir.mkdir(parents=True, exist_ok=True)
        store = cls(
            config.data_dir,
            config.state_dir,
            languages={
                "mic": config.transcription.language_mic,
                "system": config.transcription.language_system,
            },
        )
        store.migrate()
        return store

    def migrate(self) -> None:
        with self._lock, self._connect() as conn:
            conn.execute("PRAGMA journal_mode = WAL")
            conn.executescript(_SCHEMA)

    def allocate_session_id(self) -> str:
        """Pick a v0-style id that does not collide with the index or data dir."""
        base = new_session_id()
        candidate = base
        for suffix in range(1, 100):
            if self.get(candidate) is None and not (self.data_dir / candidate).exists():
                return candidate
            candidate = f"{base}_{suffix:02d}"
        return f"{base}_{uuid.uuid4().hex[:6]}"

    def get(self, session_id: str) -> Session | None:
        with self._lock, self._connect() as conn:
            row = conn.execute("SELECT * FROM sessions WHERE id = ?", (session_id,)).fetchone()
            if row is None:
                return None
            active = _active_ids(conn)
            return self._session_from_row(row, session_id in active)

    def require(self, session_id: str) -> Session:
        session = self.get(session_id)
        if session is None:
            raise SessionNotFound(session_id)
        return session

    def list_sessions(
        self,
        *,
        query: str = "",
        limit: int = 50,
        offset: int = 0,
    ) -> tuple[list[Session], int]:
        limit = max(1, min(limit, 200))
        offset = max(0, offset)
        with self._lock, self._connect() as conn:
            active = _active_ids(conn)
            rows = conn.execute("SELECT * FROM sessions ORDER BY started_at DESC").fetchall()
            matched = rows
            text = query.strip()
            if text:
                ids = _matching_ids(conn, text)
                matched = [row for row in rows if _cell_str(row, "id") in ids]
            page = matched[offset : offset + limit]
            sessions = [self._session_from_row(row, _cell_str(row, "id") in active) for row in page]
            return sessions, len(matched)

    def pending_ids(self) -> list[str]:
        """Sessions that have audio and no transcript yet."""
        with self._lock, self._connect() as conn:
            rows = conn.execute(
                "SELECT id FROM sessions WHERE has_transcript = 0 ORDER BY started_at"
            ).fetchall()
            return [_cell_str(row, "id") for row in rows]

    def ingest_folder(self, folder: Path, *, preserve_edits: bool = False) -> Session:
        """Index one session directory. Reads the folder and writes only the index.

        When ``preserve_edits`` is set and the folder has no ``meta.json``, title,
        notes, tags, and languages already stored for this id are kept.
        """
        folder = folder.resolve()
        session_id = folder.name
        if not valid_session_id(session_id):
            raise ValueError(f"invalid session id {session_id!r}")
        meta = read_meta(folder)
        transcript = read_transcript(folder)
        existing = self.get(session_id) if preserve_edits else None
        now = now_iso()
        title = _pick_str(meta, "title", existing.title if existing else "", session_id)
        notes = _pick_str(meta, "notes", existing.notes if existing else "", "")
        agent = _pick_str(meta, "agent", existing.agent if existing else "", "")
        started = _pick_str(
            meta,
            "started_at",
            existing.started_at if existing else "",
            _started_default(session_id, folder),
        )
        devices = _pick_dict(meta, "devices", existing.devices if existing else None)
        languages = _pick_dict(
            meta,
            "languages",
            existing.languages if existing else self.default_languages,
        )
        tags = _pick_tags(meta, existing.tags if existing else [])
        duration = _folder_duration(folder)
        if duration <= 0 and existing is not None:
            duration = existing.duration_s
        created = existing.created_at if existing else now
        with self._lock, self._connect() as conn:
            conn.execute(
                """
                INSERT INTO sessions (
                    id, folder, title, started_at, duration_s, devices_json, agent,
                    languages_json, tags_json, notes, has_transcript, created_at, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(id) DO UPDATE SET
                    folder = excluded.folder,
                    title = excluded.title,
                    started_at = excluded.started_at,
                    duration_s = excluded.duration_s,
                    devices_json = excluded.devices_json,
                    agent = excluded.agent,
                    languages_json = excluded.languages_json,
                    tags_json = excluded.tags_json,
                    notes = excluded.notes,
                    updated_at = excluded.updated_at
                """,
                (
                    session_id,
                    str(folder),
                    title,
                    started,
                    duration,
                    json.dumps(devices, sort_keys=True),
                    agent,
                    json.dumps(languages, sort_keys=True),
                    json.dumps(tags),
                    notes,
                    1 if existing is not None and existing.has_transcript else 0,
                    created,
                    now,
                ),
            )
        if transcript is not None:
            transcript = Transcript(
                session_id=session_id,
                model=transcript.model,
                device=transcript.device,
                created_at=transcript.created_at or now,
                language_mic=transcript.language_mic,
                language_system=transcript.language_system,
                segments=transcript.segments,
                dialogue=transcript.dialogue,
            )
            self.save_transcript(transcript, write_sidecar=False)
        session = self.get(session_id)
        if session is None:
            raise SessionNotFound(session_id)
        return session

    def import_tree(self, source: Path) -> ImportReport:
        """Index every session folder under ``source`` without modifying it."""
        indexed: list[str] = []
        skipped: list[str] = []
        warnings: list[str] = []
        for folder in discover_sessions(source):
            if not valid_session_id(folder.name):
                skipped.append(folder.name)
                warnings.append(f"{folder.name}: invalid session id")
                continue
            try:
                session = self.ingest_folder(folder, preserve_edits=True)
            except (OSError, SidecarError, ValueError) as exc:
                skipped.append(folder.name)
                warnings.append(f"{folder.name}: {exc}")
                continue
            indexed.append(session.id)
        return ImportReport(
            indexed=tuple(indexed), skipped=tuple(skipped), warnings=tuple(warnings)
        )

    def patch(
        self,
        session_id: str,
        *,
        title: str | None = None,
        notes: str | None = None,
        tags: list[str] | None = None,
        languages: dict[str, str] | None = None,
    ) -> Session:
        """Update metadata in the index. Rewrite ``meta.json`` only when it already exists."""
        session = self.require(session_id)
        new_title = session.title if title is None else title
        new_notes = session.notes if notes is None else notes
        new_tags = session.tags if tags is None else tags
        new_languages = dict(session.languages)
        if languages:
            for key, value in languages.items():
                if key in {"mic", "system"}:
                    new_languages[key] = value
        now = now_iso()
        with self._lock, self._connect() as conn:
            conn.execute(
                """
                UPDATE sessions
                SET title = ?, notes = ?, tags_json = ?, languages_json = ?, updated_at = ?
                WHERE id = ?
                """,
                (
                    new_title,
                    new_notes,
                    json.dumps(new_tags),
                    json.dumps(new_languages, sort_keys=True),
                    now,
                    session_id,
                ),
            )
        folder = Path(session.folder)
        meta_path = folder / "meta.json"
        if meta_path.is_file():
            current = read_meta(folder) or {}
            current["title"] = new_title
            current["notes"] = new_notes
            current["tags"] = list(new_tags)
            current["languages"] = new_languages
            write_meta(folder, current)
        return self.require(session_id)

    def delete(self, session_id: str) -> bool:
        """Drop the index row. Move the folder to ``data_dir/.trash`` when it lives there.

        Returns True when the folder was moved. Folders outside the data directory
        are unindexed and left on disk.
        """
        session = self.require(session_id)
        folder = Path(session.folder)
        moved = False
        try:
            resolved = folder.resolve()
            root = self.data_dir.resolve()
        except OSError:
            resolved = folder
            root = self.data_dir
        if resolved != root and _is_inside(resolved, root) and resolved.is_dir():
            trash = root / ".trash"
            trash.mkdir(parents=True, exist_ok=True)
            dest = trash / session_id
            if dest.exists():
                dest = trash / f"{session_id}-{uuid.uuid4().hex[:8]}"
            shutil.move(str(resolved), str(dest))
            moved = True
        with self._lock, self._connect() as conn:
            _delete_segments(conn, session_id)
            conn.execute("DELETE FROM jobs WHERE session_id = ?", (session_id,))
            conn.execute("DELETE FROM sessions WHERE id = ?", (session_id,))
        return moved

    def save_transcript(self, transcript: Transcript, *, write_sidecar: bool = True) -> None:
        """Replace segments and the FTS index. Optionally write ``transcript.json``."""
        self.require(transcript.session_id)
        now = now_iso()
        with self._lock, self._connect() as conn:
            _delete_segments(conn, transcript.session_id)
            for segment in transcript.segments:
                cursor = conn.execute(
                    """
                    INSERT INTO segments (session_id, track, speaker, start_s, end_s, text)
                    VALUES (?, ?, ?, ?, ?, ?)
                    """,
                    (
                        transcript.session_id,
                        segment.track,
                        segment.speaker,
                        segment.start,
                        segment.end,
                        segment.text,
                    ),
                )
                row_id = cursor.lastrowid
                if not isinstance(row_id, int):
                    continue
                conn.execute(
                    "INSERT INTO segments_fts(rowid, text, session_id) VALUES (?, ?, ?)",
                    (row_id, segment.text, transcript.session_id),
                )
            conn.execute(
                "UPDATE sessions SET has_transcript = 1, updated_at = ? WHERE id = ?",
                (now, transcript.session_id),
            )
        if write_sidecar:
            session = self.require(transcript.session_id)
            try:
                write_transcript(Path(session.folder), transcript)
            except OSError:
                _LOG.warning(
                    "could not write transcript.json for %s", transcript.session_id, exc_info=True
                )

    def transcript_for(self, session_id: str) -> Transcript | None:
        session = self.get(session_id)
        if session is None or not session.has_transcript:
            return None
        try:
            loaded = read_transcript(Path(session.folder))
        except SidecarError:
            loaded = None
        if loaded is not None:
            return loaded
        with self._lock, self._connect() as conn:
            rows = conn.execute(
                """
                SELECT track, speaker, start_s, end_s, text
                FROM segments WHERE session_id = ? ORDER BY start_s, id
                """,
                (session_id,),
            ).fetchall()
        segments: list[Segment] = []
        for row in rows:
            track = _cell_str(row, "track")
            speaker = _cell_str(row, "speaker")
            if track not in {"mic", "system"} or speaker not in {"me", "them"}:
                continue
            segments.append(
                Segment(
                    track=cast(TrackName, track),
                    start=_cell_float(row, "start_s"),
                    end=_cell_float(row, "end_s"),
                    text=_cell_str(row, "text"),
                    speaker=cast(Speaker, speaker),
                )
            )
        from dictaphone.core.dialogue import merge_dialogue

        languages = session.languages
        return Transcript(
            session_id=session_id,
            model="",
            device="",
            created_at=session.updated_at,
            language_mic=languages.get("mic", "auto"),
            language_system=languages.get("system", "auto"),
            segments=tuple(segments),
            dialogue=tuple(merge_dialogue(segments, gap_s=0.8)),
        )

    def search(self, query: str, *, limit: int = 50) -> list[SearchHit]:
        match = fts_query(query)
        if match is None:
            return []
        return self.search_match(match, limit=limit, ranked=False)

    def search_match(self, match: str, *, limit: int = 50, ranked: bool = True) -> list[SearchHit]:
        """Run a prepared FTS5 expression. ``ranked`` orders by BM25, best first."""
        limit = max(1, min(limit, 200))
        order = "ORDER BY rank" if ranked else ""
        sql = """
            SELECT segments.id AS id, segments.session_id AS session_id,
                   segments.track AS track, segments.speaker AS speaker,
                   segments.start_s AS start_s, segments.end_s AS end_s,
                   segments.text AS text,
                   snippet(segments_fts, 0, '[', ']', '…', 12) AS snippet
            FROM segments_fts
            JOIN segments ON segments.id = segments_fts.rowid
            WHERE segments_fts MATCH ?
            {order}
            LIMIT ?
        """
        with self._lock, self._connect() as conn:
            try:
                rows = conn.execute(sql.format(order=order), (match, limit)).fetchall()
            except sqlite3.OperationalError:
                _LOG.warning("fts query failed for %r", match, exc_info=True)
                return []
        hits: list[SearchHit] = []
        for row in rows:
            hits.append(
                SearchHit(
                    session_id=_cell_str(row, "session_id"),
                    segment_id=int(_cell_float(row, "id")),
                    track=_cell_str(row, "track"),
                    speaker=_cell_str(row, "speaker"),
                    start=_cell_float(row, "start_s"),
                    end=_cell_float(row, "end_s"),
                    text=_cell_str(row, "text"),
                    snippet=_cell_str(row, "snippet"),
                )
            )
        return hits

    def enqueue_job(self, session_id: str, options_json: str) -> Job:
        self.require(session_id)
        existing = self.active_job(session_id)
        if existing is not None:
            return existing
        now = now_iso()
        job_id = uuid.uuid4().hex
        with self._lock, self._connect() as conn:
            conn.execute(
                """
                INSERT INTO jobs (id, session_id, status, progress, error, options_json,
                                  created_at, updated_at)
                VALUES (?, ?, 'queued', 0, NULL, ?, ?, ?)
                """,
                (job_id, session_id, options_json, now, now),
            )
        job = self.get_job(job_id)
        if job is None:
            raise JobNotFound(job_id)
        return job

    def active_job(self, session_id: str) -> Job | None:
        with self._lock, self._connect() as conn:
            row = conn.execute(
                """
                SELECT * FROM jobs
                WHERE session_id = ? AND status IN ('queued', 'running')
                ORDER BY created_at LIMIT 1
                """,
                (session_id,),
            ).fetchone()
            return _job_from_row(row) if row is not None else None

    def get_job(self, job_id: str) -> Job | None:
        with self._lock, self._connect() as conn:
            row = conn.execute("SELECT * FROM jobs WHERE id = ?", (job_id,)).fetchone()
            return _job_from_row(row) if row is not None else None

    def require_job(self, job_id: str) -> Job:
        job = self.get_job(job_id)
        if job is None:
            raise JobNotFound(job_id)
        return job

    def list_jobs(self, *, limit: int = 50) -> list[Job]:
        limit = max(1, min(limit, 200))
        with self._lock, self._connect() as conn:
            rows = conn.execute(
                "SELECT * FROM jobs ORDER BY created_at DESC LIMIT ?",
                (limit,),
            ).fetchall()
        return [_job_from_row(row) for row in rows]

    def claim_next_job(self) -> Job | None:
        """Mark the oldest queued job as running and return it."""
        now = now_iso()
        with self._lock, self._connect() as conn:
            row = conn.execute(
                """
                UPDATE jobs
                SET status = 'running', updated_at = ?
                WHERE id = (
                    SELECT id FROM jobs WHERE status = 'queued' ORDER BY created_at LIMIT 1
                )
                RETURNING *
                """,
                (now,),
            ).fetchone()
            return _job_from_row(row) if row is not None else None

    def update_progress(self, job_id: str, progress: float) -> None:
        now = now_iso()
        bounded = max(0.0, min(float(progress), 1.0))
        with self._lock, self._connect() as conn:
            conn.execute(
                """
                UPDATE jobs SET progress = ?, updated_at = ?
                WHERE id = ? AND status = 'running'
                """,
                (bounded, now, job_id),
            )

    def finish_job(
        self,
        job_id: str,
        *,
        status: JobStatus,
        progress: float,
        error: str | None,
    ) -> None:
        now = now_iso()
        with self._lock, self._connect() as conn:
            conn.execute(
                """
                UPDATE jobs
                SET status = ?, progress = ?, error = ?, updated_at = ?
                WHERE id = ? AND status = 'running'
                """,
                (status, max(0.0, min(progress, 1.0)), error, now, job_id),
            )

    def cancel_job(self, job_id: str) -> Job | None:
        """Cancel a queued or running job. Finished jobs are returned unchanged."""
        now = now_iso()
        with self._lock, self._connect() as conn:
            conn.execute(
                """
                UPDATE jobs SET status = 'cancelled', updated_at = ?
                WHERE id = ? AND status IN ('queued', 'running')
                """,
                (now, job_id),
            )
        return self.get_job(job_id)

    def _connect(self) -> sqlite3.Connection:
        conn = sqlite3.connect(self.db_path, timeout=30.0)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA foreign_keys = ON")
        conn.execute("PRAGMA busy_timeout = 5000")
        return conn

    def _session_from_row(self, row: sqlite3.Row, transcribing: bool) -> Session:
        folder = Path(_cell_str(row, "folder"))
        tracks = track_files(folder) if folder.is_dir() else {}
        compressed = is_compressed(folder) if folder.is_dir() else False
        has_transcript = _cell_int(row, "has_transcript") != 0
        return Session(
            id=_cell_str(row, "id"),
            title=_cell_str(row, "title"),
            started_at=_cell_str(row, "started_at"),
            duration_s=_cell_float(row, "duration_s"),
            devices=_load_str_dict(_cell_str(row, "devices_json")),
            agent=_cell_str(row, "agent"),
            languages=_load_str_dict(_cell_str(row, "languages_json")),
            tags=_load_str_list(_cell_str(row, "tags_json")),
            notes=_cell_str(row, "notes"),
            status=session_status(
                transcribing=transcribing,
                has_transcript=has_transcript,
                compressed=compressed,
            ),
            tracks=tracks,
            folder=str(folder),
            has_transcript=has_transcript,
            created_at=_cell_str(row, "created_at"),
            updated_at=_cell_str(row, "updated_at"),
        )


def discover_sessions(source: Path) -> list[Path]:
    """Session directories in ``source`` (or ``source`` itself), one level deep."""
    if _is_session_dir(source):
        return [source]
    if not source.is_dir():
        return []
    found: list[Path] = []
    for child in sorted(source.iterdir(), key=lambda item: item.name):
        if child.name.startswith("."):
            continue
        if _is_session_dir(child):
            found.append(child)
    return found


def fts_query(text: str) -> str | None:
    """Turn user text into a quoted AND query. Raw FTS syntax is not accepted."""
    tokens = _TOKEN.findall(text)
    if not tokens:
        return None
    return " AND ".join('"' + token.replace('"', "") + '"' for token in tokens)


def _is_session_dir(path: Path) -> bool:
    if not path.is_dir():
        return False
    return find_track(path, "mic") is not None or find_track(path, "system") is not None


def _folder_duration(folder: Path) -> float:
    durations = [
        media_duration(path)
        for path in (find_track(folder, "mic"), find_track(folder, "system"))
        if path
    ]
    return max(durations) if durations else 0.0


def _started_default(session_id: str, folder: Path) -> str:
    parsed = parse_session_stamp(session_id)
    if parsed is not None:
        return parsed.isoformat(timespec="seconds")
    try:
        from datetime import datetime

        return (
            datetime.fromtimestamp(folder.stat().st_mtime)
            .astimezone()
            .isoformat(timespec="seconds")
        )
    except OSError:
        return now_iso()


def _pick_str(meta: dict[str, object] | None, key: str, existing: str, default: str) -> str:
    if meta is not None and isinstance(meta.get(key), str):
        return str(meta[key])
    if existing:
        return existing
    return default


def _pick_dict(
    meta: dict[str, object] | None,
    key: str,
    existing: dict[str, str] | None,
) -> dict[str, str]:
    if meta is not None:
        raw = meta.get(key)
        parsed = _as_str_dict(raw)
        if parsed:
            return parsed
    if existing:
        return dict(existing)
    return {}


def _pick_tags(meta: dict[str, object] | None, existing: list[str]) -> list[str]:
    if meta is not None and isinstance(meta.get("tags"), list):
        tags: list[str] = []
        raw_tags = meta["tags"]
        if isinstance(raw_tags, list):
            for item in raw_tags:
                if isinstance(item, str) and item.strip():
                    tags.append(item.strip())
        return tags
    return list(existing)


def _matching_ids(conn: sqlite3.Connection, text: str) -> set[str]:
    like = f"%{_escape_like(text)}%"
    found: set[str] = set()
    rows = conn.execute(
        """
        SELECT id FROM sessions
        WHERE title LIKE ? ESCAPE '\\'
           OR notes LIKE ? ESCAPE '\\'
           OR tags_json LIKE ? ESCAPE '\\'
        """,
        (like, like, like),
    ).fetchall()
    for row in rows:
        found.add(_cell_str(row, "id"))
    match = fts_query(text)
    if match is None:
        return found
    try:
        fts_rows = conn.execute(
            """
            SELECT DISTINCT segments.session_id AS session_id
            FROM segments_fts
            JOIN segments ON segments.id = segments_fts.rowid
            WHERE segments_fts MATCH ?
            """,
            (match,),
        ).fetchall()
    except sqlite3.OperationalError:
        return found
    for row in fts_rows:
        found.add(_cell_str(row, "session_id"))
    return found


def _escape_like(text: str) -> str:
    return text.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")


def _active_ids(conn: sqlite3.Connection) -> set[str]:
    rows = conn.execute(
        "SELECT session_id FROM jobs WHERE status IN ('queued', 'running')"
    ).fetchall()
    return {_cell_str(row, "session_id") for row in rows}


def _delete_segments(conn: sqlite3.Connection, session_id: str) -> None:
    rows = conn.execute("SELECT id FROM segments WHERE session_id = ?", (session_id,)).fetchall()
    for row in rows:
        conn.execute("DELETE FROM segments_fts WHERE rowid = ?", (_cell_int(row, "id"),))
    conn.execute("DELETE FROM segments WHERE session_id = ?", (session_id,))


def _job_from_row(row: sqlite3.Row) -> Job:
    status = _cell_str(row, "status")
    if status not in _JOB_STATUSES:
        status = "failed"
    error = row["error"]
    return Job(
        id=_cell_str(row, "id"),
        session_id=_cell_str(row, "session_id"),
        status=cast(JobStatus, status),
        progress=_cell_float(row, "progress"),
        error=error if isinstance(error, str) else None,
        options_json=_cell_str(row, "options_json"),
        created_at=_cell_str(row, "created_at"),
        updated_at=_cell_str(row, "updated_at"),
    )


def _cell_str(row: sqlite3.Row, key: str) -> str:
    value: object = cast(object, row[key])
    if isinstance(value, str):
        return value
    if value is None:
        return ""
    return str(value)


def _cell_int(row: sqlite3.Row, key: str) -> int:
    value: object = cast(object, row[key])
    if isinstance(value, bool) or not isinstance(value, (int, float, str)):
        return 0
    try:
        return int(value)
    except ValueError:
        return 0


def _cell_float(row: sqlite3.Row, key: str) -> float:
    value: object = cast(object, row[key])
    if isinstance(value, bool) or not isinstance(value, (int, float, str)):
        return 0.0
    try:
        return float(value)
    except ValueError:
        return 0.0


def _load_str_dict(text: str) -> dict[str, str]:
    try:
        loaded: object = cast(object, json.loads(text))
    except json.JSONDecodeError:
        return {}
    return _as_str_dict(loaded)


def _load_str_list(text: str) -> list[str]:
    try:
        loaded: object = cast(object, json.loads(text))
    except json.JSONDecodeError:
        return []
    if not isinstance(loaded, list):
        return []
    return [item for item in loaded if isinstance(item, str)]


def _as_str_dict(value: object) -> dict[str, str]:
    if not isinstance(value, dict):
        return {}
    out: dict[str, str] = {}
    for key, item in value.items():
        if isinstance(key, str) and isinstance(item, str):
            out[key] = item
    return out


def _is_inside(path: Path, root: Path) -> bool:
    try:
        path.relative_to(root)
    except ValueError:
        return False
    return True
