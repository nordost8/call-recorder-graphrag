"""REST routes under ``/api/v1``."""

from __future__ import annotations

import asyncio
import json
import shutil
import uuid
from collections.abc import Iterator
from pathlib import Path
from typing import cast

from fastapi import APIRouter, FastAPI, File, Form, HTTPException, Query, Request, UploadFile
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import JSONResponse, Response, StreamingResponse
from pydantic import BaseModel

from dictaphone import __version__
from dictaphone.core.audio import AudioError, compress_folder, ensure_mix, find_track, peaks
from dictaphone.core.config import Config, ConfigError, apply_settings, public_settings, save_config
from dictaphone.core.export import ExportFormat, ExportView, export_transcript
from dictaphone.core.hub import AgentStateName, Command
from dictaphone.core.ids import valid_session_id
from dictaphone.core.lifecycle import after_session_saved
from dictaphone.core.models import TRACKS, Levels, Session, TrackName
from dictaphone.core.sidecar import write_meta
from dictaphone.core.store import SessionNotFound, Store
from dictaphone.core.timeutil import now_iso
from dictaphone.graph.extract import ExtractionError
from dictaphone.graph.service import (
    GraphUnavailable,
    answer_json,
    ask,
    entity_json,
    fact_json,
    index_session,
    make_answerer,
    make_complete,
    pending_sessions,
)
from dictaphone.graph.store import EntityNotFound, graph_for
from dictaphone.server.events import format_sse, wait_frame
from dictaphone.server.files import audio_response
from dictaphone.server.serialize import (
    agent_json,
    command_json,
    hit_json,
    job_json,
    session_json,
    status_json,
    transcript_json,
)
from dictaphone.server.state import AppState
from dictaphone.summary import SummaryError, read_summary, write_summary
from dictaphone.transcribe.base import KNOWN_MODELS
from dictaphone.transcribe.cuda import probe_device
from dictaphone.transcribe.service import options_json

_router = APIRouter(prefix="/api/v1")
_AUDIO_SUFFIXES = {".wav": ".wav", ".opus": ".opus", ".ogg": ".ogg", ".flac": ".flac"}
_EXPORT_TYPES = {
    "txt": "text/plain; charset=utf-8",
    "md": "text/markdown; charset=utf-8",
    "srt": "application/x-subrip; charset=utf-8",
    "vtt": "text/vtt; charset=utf-8",
    "json": "application/json; charset=utf-8",
}


class RegisterBody(BaseModel):
    name: str = "agent"
    backend: str = "pipewire"


class LevelsBody(BaseModel):
    mic_peak: float = 0.0
    mic_rms: float = 0.0
    system_peak: float = 0.0
    system_rms: float = 0.0


class ActivityBody(BaseModel):
    state: str = "idle"
    session_id: str = ""


class RecordStartBody(BaseModel):
    agent_id: str | None = None
    title: str = ""
    mic: str | None = None
    system: str | None = None


class RecordStopBody(BaseModel):
    agent_id: str | None = None


class PatchBody(BaseModel):
    title: str | None = None
    notes: str | None = None
    tags: list[str] | None = None
    languages: dict[str, str] | None = None


def register_routes(app: FastAPI) -> None:
    """Attach the v1 router."""
    app.include_router(_router)


def _deps(request: Request) -> AppState:
    deps = request.app.state.deps
    if not isinstance(deps, AppState):
        raise HTTPException(status_code=500, detail="server is not initialised")
    return deps


def _check_session_id(session_id: str) -> None:
    if not valid_session_id(session_id):
        raise HTTPException(status_code=400, detail="invalid session id")


def _check_token_id(value: str, label: str) -> None:
    if not value or len(value) > 80 or any(ch in value for ch in "/\\"):
        raise HTTPException(status_code=400, detail=f"invalid {label}")


def _activity_state(value: str) -> AgentStateName:
    if value == "idle":
        return "idle"
    if value == "recording":
        return "recording"
    raise HTTPException(status_code=400, detail="state must be idle or recording")


def _unit(value: float) -> float:
    if value < 0.0:
        return 0.0
    if value > 1.0:
        return 1.0
    return value


def _parse_object(raw: bytes) -> dict[str, object]:
    if not raw.strip():
        return {}
    try:
        loaded: object = cast(object, json.loads(raw.decode("utf-8")))
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise HTTPException(status_code=400, detail="invalid JSON") from exc
    if not isinstance(loaded, dict):
        raise HTTPException(status_code=400, detail="expected a JSON object")
    out: dict[str, object] = {}
    for key, value in loaded.items():
        if isinstance(key, str):
            out[key] = cast(object, value)
    return out


def _export_format(value: str) -> ExportFormat:
    if value not in {"txt", "md", "srt", "vtt", "json"}:
        raise HTTPException(status_code=400, detail="format must be txt, md, srt, vtt, or json")
    return cast(ExportFormat, value)


def _export_view(value: str) -> ExportView:
    if value not in {"dialogue", "mic", "system"}:
        raise HTTPException(status_code=400, detail="view must be dialogue, mic, or system")
    return cast(ExportView, value)


def _track_name(value: str) -> TrackName:
    if value not in TRACKS:
        raise HTTPException(status_code=400, detail="track must be mic or system")
    return value


@_router.get("/health")
def health() -> dict[str, str]:
    """Liveness probe. Requires a token when the bind is not loopback."""
    return {"status": "ok"}


@_router.get("/info")
def info(request: Request) -> dict[str, object]:
    """Version, engine, and the model catalogue."""
    deps = _deps(request)
    device = deps.engine_device
    note = ""
    if deps.engine_name not in {"fake", "unavailable"}:
        device, note = probe_device(device)
    payload: dict[str, object] = {
        "version": __version__,
        "engine": deps.engine_name,
        "device": device,
        "model": deps.engine_model,
        "models": list(KNOWN_MODELS),
    }
    if note:
        payload["device_note"] = note
    return payload


@_router.get("/sessions")
def list_sessions(
    request: Request,
    q: str = "",
    limit: int = Query(50, ge=1, le=200),
    offset: int = Query(0, ge=0),
) -> dict[str, object]:
    """List sessions, optionally filtered by a search string."""
    store = _deps(request).store
    sessions, total = store.list_sessions(query=q, limit=limit, offset=offset)
    return {
        "sessions": [session_json(session) for session in sessions],
        "total": total,
        "limit": limit,
        "offset": offset,
    }


@_router.get("/sessions/{session_id}")
def get_session(session_id: str, request: Request) -> dict[str, object]:
    store = _deps(request).store
    session = store.get(session_id) if valid_session_id(session_id) else None
    if session is None:
        if not valid_session_id(session_id):
            raise HTTPException(status_code=400, detail="invalid session id")
        raise HTTPException(status_code=404, detail="session not found")
    return session_json(session)


@_router.patch("/sessions/{session_id}")
def patch_session(session_id: str, body: PatchBody, request: Request) -> dict[str, object]:
    store = _deps(request).store
    _check_session_id(session_id)
    try:
        session = store.patch(
            session_id,
            title=body.title,
            notes=body.notes,
            tags=body.tags,
            languages=body.languages,
        )
    except SessionNotFound:
        raise HTTPException(status_code=404, detail="session not found") from None
    _deps(request).emit("session", {"change": "updated", "id": session_id})
    return session_json(session)


@_router.delete("/sessions/{session_id}", status_code=204)
def delete_session(session_id: str, request: Request) -> Response:
    store = _deps(request).store
    _check_session_id(session_id)
    try:
        store.delete(session_id)
    except SessionNotFound:
        raise HTTPException(status_code=404, detail="session not found") from None
    graph_for(store.state_dir).forget_session(session_id)
    _deps(request).emit("session", {"change": "deleted", "id": session_id})
    return Response(status_code=204)


@_router.post("/sessions", status_code=201)
async def upload_session(
    request: Request,
    session_id: str = Form(""),
    title: str = Form(""),
    notes: str = Form(""),
    tags: str = Form(""),
    agent: str = Form("upload"),
    devices: str = Form(""),
    languages: str = Form(""),
    mic: UploadFile | None = File(None),
    system: UploadFile | None = File(None),
) -> JSONResponse:
    """Accept a multipart upload from a remote agent."""
    deps = _deps(request)
    store = deps.store
    chosen = session_id.strip()
    if chosen:
        _check_session_id(chosen)
        if store.get(chosen) is not None:
            raise HTTPException(status_code=409, detail="session already exists")
    else:
        chosen = store.allocate_session_id()
    dest = store.data_dir / chosen
    if dest.exists():
        if not dest.is_dir():
            raise HTTPException(status_code=409, detail="session path is not a directory")
        session = store.ingest_folder(dest, preserve_edits=True)
        return JSONResponse(session_json(session), status_code=201)
    incoming = store.state_dir / "incoming" / f"{chosen}-{uuid.uuid4().hex[:8]}"
    try:
        saved = await _write_uploads(incoming, mic, system)
        if not saved:
            raise HTTPException(status_code=400, detail="upload at least one of mic or system")
        meta: dict[str, object] = {
            "title": title.strip() or chosen,
            "started_at": now_iso(),
            "devices": _object_or_empty(devices),
            "agent": agent.strip(),
            "languages": _languages_or_default(languages, deps.config()),
            "tags": _tag_list(tags),
            "notes": notes,
        }
        write_meta(incoming, meta)
        dest.parent.mkdir(parents=True, exist_ok=True)
        shutil.move(str(incoming), str(dest))
    finally:
        if incoming.exists():
            shutil.rmtree(incoming, ignore_errors=True)
    session = store.ingest_folder(dest)
    after_session_saved(store, deps.config(), session.id, emit=deps.emit)
    deps.emit("session", {"change": "created", "id": session.id})
    return JSONResponse(session_json(session), status_code=201)


async def _write_uploads(
    folder: Path,
    mic: UploadFile | None,
    system: UploadFile | None,
) -> list[str]:
    saved: list[str] = []
    for track, upload in (("mic", mic), ("system", system)):
        if upload is None or not (upload.filename or "").strip():
            continue
        name = _stored_name(track, upload.filename or "")
        folder.mkdir(parents=True, exist_ok=True)
        written = await run_in_threadpool(_copy_upload, upload, folder / name)
        if written == 0:
            raise HTTPException(status_code=400, detail=f"{track} is empty")
        saved.append(name)
    return saved


def _copy_upload(upload: UploadFile, dest: Path) -> int:
    """Stream the spooled upload to ``dest`` in 1 MiB chunks; return the byte count.

    A long call is about 1 GB of stereo WAV, so the file is never read into
    memory, and the copy runs off the event loop so SSE keeps flowing.
    """
    upload.file.seek(0)
    written = 0
    with dest.open("wb") as handle:
        while True:
            chunk = upload.file.read(1 << 20)
            if not chunk:
                break
            handle.write(chunk)
            written += len(chunk)
    return written


def _stored_name(track: str, filename: str) -> str:
    suffix = Path(filename).suffix.lower()
    mapped = _AUDIO_SUFFIXES.get(suffix)
    if mapped is None:
        raise HTTPException(status_code=400, detail=f"{track} must be wav, opus, ogg, or flac")
    return f"{track}{mapped}"


def _tag_list(text: str) -> list[str]:
    stripped = text.strip()
    if not stripped:
        return []
    if stripped.startswith("["):
        try:
            loaded: object = cast(object, json.loads(stripped))
        except json.JSONDecodeError as exc:
            raise HTTPException(
                status_code=400, detail="tags must be a comma list or JSON array"
            ) from exc
        if not isinstance(loaded, list):
            raise HTTPException(status_code=400, detail="tags must be a JSON array")
        tags: list[str] = []
        for item in loaded:
            if isinstance(item, str) and item.strip():
                tags.append(item.strip())
        return tags
    return [part.strip() for part in stripped.split(",") if part.strip()]


def _object_or_empty(text: str) -> dict[str, str]:
    stripped = text.strip()
    if not stripped:
        return {}
    try:
        loaded: object = cast(object, json.loads(stripped))
    except json.JSONDecodeError as exc:
        raise HTTPException(status_code=400, detail="devices must be a JSON object") from exc
    if not isinstance(loaded, dict):
        raise HTTPException(status_code=400, detail="devices must be a JSON object")
    out: dict[str, str] = {}
    for key, value in loaded.items():
        if isinstance(key, str) and isinstance(value, str):
            out[key] = value
    return out


def _languages_or_default(text: str, config: Config) -> dict[str, str]:
    defaults = {
        "mic": config.transcription.language_mic,
        "system": config.transcription.language_system,
    }
    stripped = text.strip()
    if not stripped:
        return defaults
    parsed = _object_or_empty(stripped)
    for key in ("mic", "system"):
        value = parsed.get(key)
        if value:
            defaults[key] = value
    return defaults


@_router.get("/sessions/{session_id}/audio/{track}")
def get_audio(session_id: str, track: str, request: Request) -> Response:
    """Stream a track or the mixed preview. Honours a single Range header."""
    store = _deps(request).store
    session = _require_session(store, session_id)
    folder = Path(session.folder)
    if track == "mix":
        cache = store.state_dir / "previews" / f"{session_id}.wav"
        try:
            path = ensure_mix(folder, cache)
        except AudioError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        return audio_response(path, request)
    if track not in TRACKS:
        raise HTTPException(status_code=400, detail="track must be mic, system, or mix")
    found = find_track(folder, track)
    if found is None:
        raise HTTPException(status_code=404, detail="track not found")
    return audio_response(found, request)


def _require_session(store: Store, session_id: str) -> Session:
    _check_session_id(session_id)
    try:
        return store.require(session_id)
    except SessionNotFound:
        raise HTTPException(status_code=404, detail="session not found") from None


@_router.get("/sessions/{session_id}/peaks")
def get_peaks(
    session_id: str,
    request: Request,
    track: str = "mic",
    buckets: int = Query(200, ge=1, le=4000),
) -> dict[str, object]:
    store = _deps(request).store
    session = _require_session(store, session_id)
    name = _track_name(track)
    path = find_track(Path(session.folder), name)
    if path is None:
        raise HTTPException(status_code=404, detail="track not found")
    try:
        data = peaks(path, buckets)
    except AudioError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    return {"track": name, "duration_s": data.duration_s, "peaks": data.peaks}


@_router.post("/sessions/{session_id}/transcribe")
async def transcribe(session_id: str, request: Request) -> JSONResponse:
    """Queue a job, or return the one that is already queued or running."""
    deps = _deps(request)
    _check_session_id(session_id)
    try:
        deps.store.require(session_id)
    except SessionNotFound:
        raise HTTPException(status_code=404, detail="session not found") from None
    body = _parse_object(await request.body())
    existing = deps.store.active_job(session_id)
    if existing is not None:
        return JSONResponse(job_json(existing), status_code=200)
    job = deps.store.enqueue_job(session_id, options_json(body))
    deps.emit(
        "job",
        {"id": job.id, "session_id": session_id, "status": job.status, "progress": job.progress},
    )
    return JSONResponse(job_json(job), status_code=202)


@_router.get("/sessions/{session_id}/transcript")
def get_transcript(session_id: str, request: Request) -> dict[str, object]:
    store = _deps(request).store
    _check_session_id(session_id)
    if store.get(session_id) is None:
        raise HTTPException(status_code=404, detail="session not found")
    transcript = store.transcript_for(session_id)
    if transcript is None:
        raise HTTPException(status_code=404, detail="transcript not found")
    return transcript_json(transcript)


@_router.get("/sessions/{session_id}/export")
def export_session(
    session_id: str,
    request: Request,
    format: str = Query(..., alias="format"),
    view: str = "",
    track: str = "",
) -> Response:
    deps = _deps(request)
    _check_session_id(session_id)
    session = deps.store.get(session_id)
    if session is None:
        raise HTTPException(status_code=404, detail="session not found")
    transcript = deps.store.transcript_for(session_id)
    if transcript is None:
        raise HTTPException(status_code=404, detail="transcript not found")
    chosen = view or track or "dialogue"
    text = export_transcript(
        transcript,
        format=_export_format(format),
        view=_export_view(chosen),
        title=session.title,
        gap_s=deps.config().dialogue.merge_gap_s,
    )
    return Response(content=text, media_type=_EXPORT_TYPES[format])


@_router.post("/sessions/{session_id}/compress")
def compress_session(session_id: str, request: Request) -> dict[str, object]:
    """Encode WAV tracks to Opus using the saved audio settings."""
    deps = _deps(request)
    session = _require_session(deps.store, session_id)
    config = deps.config()
    folder = Path(session.folder)
    try:
        written = compress_folder(
            folder,
            bitrate=config.audio.opus_bitrate,
            keep_wav=config.audio.keep_wav,
        )
    except AudioError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    updated = deps.store.ingest_folder(folder, preserve_edits=True)
    deps.emit("session", {"change": "updated", "id": session_id})
    return {"session": session_json(updated), "written": [path.name for path in written]}


@_router.get("/sessions/{session_id}/summary")
def get_summary(session_id: str, request: Request) -> dict[str, str]:
    """Return summary.md, or 404 when this session has none."""
    session = _require_session(_deps(request).store, session_id)
    text = read_summary(Path(session.folder))
    if text is None:
        raise HTTPException(status_code=404, detail="summary not found")
    return {"session_id": session_id, "text": text}


@_router.post("/sessions/{session_id}/summarize")
async def post_summary(session_id: str, request: Request) -> dict[str, str]:
    """Run the configured summary provider and store summary.md."""
    from dictaphone import summary as summaries

    deps = _deps(request)
    session = _require_session(deps.store, session_id)
    settings = deps.config().summary
    if settings.provider == "off":
        raise HTTPException(status_code=409, detail="summaries are off")
    transcript = deps.store.transcript_for(session_id)
    if transcript is None:
        raise HTTPException(status_code=404, detail="transcript not found")
    try:
        text = await asyncio.to_thread(summaries.summarize, transcript, settings)
    except SummaryError as exc:
        raise HTTPException(status_code=502, detail=str(exc)) from exc
    try:
        write_summary(Path(session.folder), text)
    except OSError as exc:
        raise HTTPException(status_code=500, detail="could not write summary.md") from exc
    deps.emit("summary.ready", {"id": session_id})
    return {"session_id": session_id, "text": text}


@_router.get("/search")
def search(
    request: Request, q: str = "", limit: int = Query(50, ge=1, le=200)
) -> dict[str, object]:
    hits = _deps(request).store.search(q, limit=limit)
    return {"hits": [hit_json(hit) for hit in hits]}


@_router.get("/jobs")
def list_jobs(request: Request, limit: int = Query(50, ge=1, le=200)) -> dict[str, object]:
    jobs = _deps(request).store.list_jobs(limit=limit)
    return {"jobs": [job_json(job) for job in jobs]}


@_router.get("/jobs/{job_id}")
def get_job(job_id: str, request: Request) -> dict[str, object]:
    _check_token_id(job_id, "job id")
    job = _deps(request).store.get_job(job_id)
    if job is None:
        raise HTTPException(status_code=404, detail="job not found")
    return job_json(job)


@_router.delete("/jobs/{job_id}")
def cancel_job(job_id: str, request: Request) -> dict[str, object]:
    """Cancel a queued or running job. Finished jobs answer 409."""
    deps = _deps(request)
    _check_token_id(job_id, "job id")
    job = deps.store.get_job(job_id)
    if job is None:
        raise HTTPException(status_code=404, detail="job not found")
    if job.status in {"done", "failed"}:
        raise HTTPException(status_code=409, detail=f"job is {job.status}")
    if job.status != "cancelled":
        deps.store.cancel_job(job_id)
        deps.worker.request_cancel(job_id)
        job = deps.store.get_job(job_id)
    if job is None:
        raise HTTPException(status_code=404, detail="job not found")
    deps.emit(
        "job",
        {
            "id": job.id,
            "session_id": job.session_id,
            "status": job.status,
            "progress": job.progress,
        },
    )
    return job_json(job)


@_router.get("/agents")
def list_agents(request: Request) -> dict[str, object]:
    return {"agents": [agent_json(agent) for agent in _deps(request).hub.agents()]}


@_router.post("/agents/register", status_code=201)
def register_agent(body: RegisterBody, request: Request) -> dict[str, object]:
    hub = _deps(request).hub
    name = body.name.strip() or "agent"
    backend = body.backend.strip() or "pipewire"
    agent_id = hub.register(name, backend)
    info = hub.get(agent_id)
    if info is None:
        raise HTTPException(status_code=500, detail="agent was not stored")
    return agent_json(info)


@_router.get("/agents/{agent_id}/commands")
async def poll_commands(
    agent_id: str,
    request: Request,
    timeout: float = Query(25, ge=0, le=60),
) -> dict[str, object]:
    """Long-poll the agent's command queue."""
    _check_token_id(agent_id, "agent id")
    hub = _deps(request).hub
    try:
        commands = await asyncio.to_thread(hub.poll, agent_id, timeout)
    except KeyError:
        raise HTTPException(status_code=404, detail="agent not found") from None
    return {"commands": [command_json(command) for command in commands]}


@_router.post("/agents/{agent_id}/levels")
def post_levels(agent_id: str, body: LevelsBody, request: Request) -> dict[str, bool]:
    _check_token_id(agent_id, "agent id")
    levels = Levels(
        mic_peak=_unit(body.mic_peak),
        mic_rms=_unit(body.mic_rms),
        system_peak=_unit(body.system_peak),
        system_rms=_unit(body.system_rms),
    )
    try:
        _deps(request).hub.set_levels(agent_id, levels)
    except KeyError:
        raise HTTPException(status_code=404, detail="agent not found") from None
    return {"ok": True}


@_router.post("/agents/{agent_id}/activity")
def post_activity(agent_id: str, body: ActivityBody, request: Request) -> dict[str, object]:
    _check_token_id(agent_id, "agent id")
    state = _activity_state(body.state)
    try:
        _deps(request).hub.mark(agent_id, state, body.session_id)
    except KeyError:
        raise HTTPException(status_code=404, detail="agent not found") from None
    return status_json(_deps(request).hub.status())


@_router.post("/record/start", status_code=202)
def record_start(body: RecordStartBody, request: Request) -> JSONResponse:
    """Ask an agent to start. The session row appears when the upload lands."""
    deps = _deps(request)
    agent_id = body.agent_id or deps.hub.default_agent_id()
    if agent_id is None:
        raise HTTPException(status_code=409, detail="no agent is connected")
    _check_token_id(agent_id, "agent id")
    if deps.hub.get(agent_id) is None:
        raise HTTPException(status_code=404, detail="agent not found")
    session_id = deps.store.allocate_session_id()
    command = Command(
        type="start",
        session_id=session_id,
        title=body.title.strip(),
        mic=body.mic,
        system=body.system,
    )
    try:
        deps.hub.push(agent_id, command)
    except KeyError:
        raise HTTPException(status_code=404, detail="agent not found") from None
    return JSONResponse(
        {"session_id": session_id, "agent_id": agent_id, "state": "starting"},
        status_code=202,
    )


@_router.post("/record/stop")
def record_stop(body: RecordStopBody, request: Request) -> dict[str, object]:
    deps = _deps(request)
    agent_id = body.agent_id or deps.hub.default_agent_id()
    if agent_id is None:
        raise HTTPException(status_code=409, detail="no agent is connected")
    _check_token_id(agent_id, "agent id")
    try:
        deps.hub.push(agent_id, Command(type="stop"))
    except KeyError:
        raise HTTPException(status_code=404, detail="agent not found") from None
    return status_json(deps.hub.status())


@_router.get("/record/status")
def record_status(request: Request) -> dict[str, object]:
    return status_json(_deps(request).hub.status())


@_router.get("/settings")
def get_settings(request: Request) -> dict[str, object]:
    return public_settings(_deps(request).config())


@_router.put("/settings")
async def put_settings(request: Request) -> dict[str, object]:
    deps = _deps(request)
    payload = _parse_object(await request.body())
    try:
        updated = apply_settings(deps.config(), payload)
    except ConfigError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    save_config(updated)
    deps.config_holder["config"] = updated
    deps.webhooks.urls = list(updated.webhooks.urls)
    deps.webhooks.secret = updated.webhooks.secret
    return public_settings(updated)


@_router.get("/events")
async def events(request: Request) -> StreamingResponse:
    """Server-sent events: a hello frame, then bus events, with a comment ping."""
    bus = _deps(request).bus

    def frames() -> Iterator[str]:
        subscriber = bus.subscribe()
        try:
            yield format_sse("hello", {"service": "dictaphone", "version": __version__})
            while True:
                frame = wait_frame(subscriber, 15.0)
                if frame is None:
                    yield ": ping\n\n"
                    continue
                yield frame
        finally:
            bus.unsubscribe(subscriber)

    return StreamingResponse(frames(), media_type="text/event-stream")


class AskBody(BaseModel):
    question: str
    answer: bool = True


class MergeBody(BaseModel):
    into: int


class RenameBody(BaseModel):
    name: str
    kind: str | None = None


def _graph_session_info(store: Store, ids: set[str]) -> dict[str, dict[str, str]]:
    out: dict[str, dict[str, str]] = {}
    for session_id in ids:
        session = store.get(session_id)
        if session is not None:
            out[session_id] = {"title": session.title, "started_at": session.started_at}
    return out


@_router.get("/graph")
def graph_overview(request: Request, limit: int = Query(60, ge=1, le=300)) -> dict[str, object]:
    """The busiest entities and the edges between them, plus index counts."""
    deps = _deps(request)
    graph = graph_for(deps.store.state_dir)
    entities, edges = graph.overview(limit=limit)
    settings = deps.config().summary
    return {
        "stats": graph.stats(),
        "pending": len(pending_sessions(deps.store, graph)),
        "enabled": settings.provider != "off" and settings.graph,
        "provider": settings.provider,
        "nodes": [entity_json(entity) for entity in entities],
        "edges": [
            {"source": e.source, "target": e.target, "weight": e.weight, "label": e.label}
            for e in edges
        ],
    }


@_router.get("/graph/entities")
def graph_entities(
    request: Request,
    q: str = "",
    kind: str = "",
    limit: int = Query(100, ge=1, le=1000),
) -> dict[str, object]:
    graph = graph_for(_deps(request).store.state_dir)
    found = graph.list_entities(query=q, kind=kind, limit=limit)
    return {"entities": [entity_json(entity) for entity in found]}


@_router.get("/graph/entities/{entity_id}")
def graph_entity(entity_id: int, request: Request) -> dict[str, object]:
    """One entity with its facts (newest call first) and its neighbours."""
    deps = _deps(request)
    graph = graph_for(deps.store.state_dir)
    try:
        entity = graph.entity(entity_id)
    except EntityNotFound:
        raise HTTPException(status_code=404, detail="entity not found") from None
    facts = graph.facts_for_entity(entity_id, limit=200)
    return {
        "entity": entity_json(entity),
        "facts": [fact_json(fact) for fact in facts],
        "neighbors": [
            {**entity_json(other), "shared": shared}
            for other, shared in graph.neighbors(entity_id, limit=20)
        ],
        "sessions": _graph_session_info(deps.store, {fact.session_id for fact in facts}),
    }


@_router.post("/graph/entities/{entity_id}/merge")
def graph_merge(entity_id: int, body: MergeBody, request: Request) -> dict[str, object]:
    """Fold this entity into ``into``. Its name is kept as an alias."""
    graph = graph_for(_deps(request).store.state_dir)
    try:
        merged = graph.merge(entity_id, body.into)
    except EntityNotFound:
        raise HTTPException(status_code=404, detail="entity not found") from None
    return {"entity": entity_json(merged)}


@_router.patch("/graph/entities/{entity_id}")
def graph_rename(entity_id: int, body: RenameBody, request: Request) -> dict[str, object]:
    graph = graph_for(_deps(request).store.state_dir)
    try:
        renamed = graph.rename(entity_id, body.name, body.kind)
    except EntityNotFound:
        raise HTTPException(status_code=404, detail="entity not found") from None
    except ValueError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    return {"entity": entity_json(renamed)}


@_router.get("/graph/tasks")
def graph_tasks(request: Request, limit: int = Query(100, ge=1, le=500)) -> dict[str, object]:
    """Promises and to-dos found in calls, newest call first."""
    deps = _deps(request)
    graph = graph_for(deps.store.state_dir)
    facts = graph.tasks(limit=limit)
    return {
        "tasks": [fact_json(fact) for fact in facts],
        "sessions": _graph_session_info(deps.store, {fact.session_id for fact in facts}),
    }


@_router.get("/sessions/{session_id}/graph")
def session_graph(session_id: str, request: Request) -> dict[str, object]:
    """Facts extracted from one session, in call order."""
    deps = _deps(request)
    _require_session(deps.store, session_id)
    graph = graph_for(deps.store.state_dir)
    record = graph.indexed(session_id)
    return {
        "indexed": None
        if record is None
        else {"at": record.indexed_at, "model": record.model, "facts": record.facts},
        "facts": [fact_json(fact) for fact in graph.facts_for_session(session_id)],
    }


@_router.post("/sessions/{session_id}/graph")
async def build_session_graph(
    session_id: str, request: Request, force: bool = False
) -> dict[str, object]:
    """Extract (or re-extract) one session into the knowledge graph."""
    deps = _deps(request)
    _require_session(deps.store, session_id)
    if deps.store.transcript_for(session_id) is None:
        raise HTTPException(status_code=404, detail="transcript not found")
    try:
        complete, model = make_complete(deps.config().summary)
    except GraphUnavailable as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    graph = graph_for(deps.store.state_dir)
    try:
        record = await asyncio.to_thread(
            index_session, deps.store, graph, session_id, complete, model=model, force=force
        )
    except (ExtractionError, SummaryError) as exc:
        raise HTTPException(status_code=502, detail=str(exc)) from exc
    if record is None:
        raise HTTPException(status_code=404, detail="transcript not found")
    deps.emit("graph.ready", {"id": session_id, "entities": record.entities, "facts": record.facts})
    return {"session_id": session_id, "entities": record.entities, "facts": record.facts}


@_router.post("/ask")
async def ask_question(body: AskBody, request: Request) -> dict[str, object]:
    """Answer a question from the graph and the transcripts, with numbered citations.

    With ``answer: false`` (or no LLM provider) only the retrieved context is returned.
    """
    deps = _deps(request)
    question = body.question.strip()
    if not question:
        raise HTTPException(status_code=400, detail="question is empty")
    complete = None
    if body.answer:
        try:
            complete = make_answerer(deps.config().summary)
        except GraphUnavailable:
            complete = None
    graph = graph_for(deps.store.state_dir)
    result = await asyncio.to_thread(ask, graph, deps.store, question, complete)
    payload = answer_json(result)
    payload["sessions"] = _graph_session_info(
        deps.store, {item.session_id for item in result.context}
    )
    return payload
