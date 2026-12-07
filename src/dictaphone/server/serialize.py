"""JSON shapes for API responses."""

from __future__ import annotations

import json
from typing import cast

from dictaphone.core.hub import AgentInfo, Command, RecordStatus
from dictaphone.core.models import Job, SearchHit, Session, Transcript


def transcript_json(transcript: Transcript) -> dict[str, object]:
    """Transcript document returned by ``GET /transcript``."""
    return {
        "session_id": transcript.session_id,
        "model": transcript.model,
        "device": transcript.device,
        "created_at": transcript.created_at,
        "language_mic": transcript.language_mic,
        "language_system": transcript.language_system,
        "segments": [
            {
                "track": segment.track,
                "speaker": segment.speaker,
                "start": segment.start,
                "end": segment.end,
                "text": segment.text,
                "words": [
                    {"start": word.start, "end": word.end, "text": word.text}
                    for word in segment.words
                ],
            }
            for segment in transcript.segments
        ],
        "dialogue": [
            {
                "speaker": turn.speaker,
                "track": turn.track,
                "start": turn.start,
                "end": turn.end,
                "text": turn.text,
            }
            for turn in transcript.dialogue
        ],
    }


def session_json(session: Session) -> dict[str, object]:
    """Public session object."""
    return {
        "id": session.id,
        "title": session.title,
        "started_at": session.started_at,
        "duration_s": session.duration_s,
        "devices": dict(session.devices),
        "agent": session.agent,
        "languages": dict(session.languages),
        "tags": list(session.tags),
        "notes": session.notes,
        "status": session.status,
        "tracks": dict(session.tracks),
        "folder": session.folder,
        "has_transcript": session.has_transcript,
        "created_at": session.created_at,
        "updated_at": session.updated_at,
    }


def job_json(job: Job) -> dict[str, object]:
    """Public job object, with ``options`` parsed when the stored JSON is an object."""
    return {
        "id": job.id,
        "session_id": job.session_id,
        "status": job.status,
        "progress": job.progress,
        "error": job.error,
        "options": _options(job.options_json),
        "created_at": job.created_at,
        "updated_at": job.updated_at,
    }


def hit_json(hit: SearchHit) -> dict[str, object]:
    """One full-text hit."""
    return {
        "session_id": hit.session_id,
        "segment_id": hit.segment_id,
        "track": hit.track,
        "speaker": hit.speaker,
        "start": hit.start,
        "end": hit.end,
        "text": hit.text,
        "snippet": hit.snippet,
    }


def command_json(command: Command) -> dict[str, object]:
    """Command delivered to an agent."""
    return {
        "type": command.type,
        "session_id": command.session_id,
        "title": command.title,
        "mic": command.mic,
        "system": command.system,
    }


def agent_json(agent: AgentInfo) -> dict[str, object]:
    """Connected agent."""
    return {
        "id": agent.id,
        "name": agent.name,
        "backend": agent.backend,
        "last_seen": agent.last_seen,
        "state": agent.state,
        "session_id": agent.session_id,
        "levels": _levels(
            agent.levels.mic_peak,
            agent.levels.mic_rms,
            agent.levels.system_peak,
            agent.levels.system_rms,
        ),
    }


def status_json(status: RecordStatus) -> dict[str, object]:
    """Current recording, as far as the server knows."""
    return {
        "state": status.state,
        "session_id": status.session_id or None,
        "agent_id": status.agent_id or None,
        "levels": _levels(
            status.levels.mic_peak,
            status.levels.mic_rms,
            status.levels.system_peak,
            status.levels.system_rms,
        ),
    }


def _levels(
    mic_peak: float, mic_rms: float, system_peak: float, system_rms: float
) -> dict[str, float]:
    return {
        "mic_peak": mic_peak,
        "mic_rms": mic_rms,
        "system_peak": system_peak,
        "system_rms": system_rms,
    }


def _options(text: str) -> dict[str, object]:
    try:
        loaded: object = cast(object, json.loads(text))
    except json.JSONDecodeError:
        return {}
    if not isinstance(loaded, dict):
        return {}
    out: dict[str, object] = {}
    for key, value in loaded.items():
        if isinstance(key, str):
            out[key] = value
    return out
