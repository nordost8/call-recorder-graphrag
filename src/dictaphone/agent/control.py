"""How an agent talks to a server: HTTP, or the in-process hub."""

from __future__ import annotations

import json
import time
from collections.abc import Callable
from pathlib import Path
from typing import BinaryIO, Protocol, cast

import httpx

from dictaphone.core.audio import find_track
from dictaphone.core.config import Config
from dictaphone.core.hub import AgentStateName, Command, Hub
from dictaphone.core.lifecycle import after_session_saved
from dictaphone.core.models import TRACKS, Levels
from dictaphone.core.sidecar import read_meta, write_meta
from dictaphone.core.store import Store
from dictaphone.core.timeutil import now_iso
from dictaphone.server.files import media_type_for
from dictaphone.server.state import Publish

Sleeper = Callable[[float], None]


class ControlError(RuntimeError):
    """The server rejected a call, or the network failed after retries."""

    def __init__(self, message: str, status: int = 0) -> None:
        super().__init__(message)
        self.status = status


class ControlPlane(Protocol):
    """The calls an agent makes. Local and HTTP implementations share this shape."""

    def register(self, name: str, backend: str) -> str:
        """Register and return the agent id."""

    def poll(self, timeout: float) -> list[Command]:
        """Wait up to ``timeout`` seconds for commands."""

    def post_levels(self, levels: Levels) -> None:
        """Publish the latest meters."""

    def post_activity(self, state: AgentStateName, session_id: str) -> None:
        """Tell the server whether this agent is recording."""

    def deliver(
        self,
        folder: Path,
        session_id: str,
        title: str,
        devices: dict[str, str],
    ) -> None:
        """Make the finished recording visible to the server."""


class HttpControl:
    """Remote agent. Uploads multipart audio and retries with backoff."""

    def __init__(
        self,
        base_url: str,
        token: str = "",
        *,
        client: httpx.Client | None = None,
        sleeper: Sleeper = time.sleep,
        attempts: int = 5,
    ) -> None:
        self.base_url = base_url.rstrip("/")
        self.token = token
        self._owns_client = client is None
        self._client = client or httpx.Client(base_url=self.base_url, timeout=70.0)
        self._sleeper = sleeper
        self._attempts = max(1, attempts)
        self.agent_id = ""

    def close(self) -> None:
        if self._owns_client:
            self._client.close()

    def register(self, name: str, backend: str) -> str:
        payload = self._request(
            "POST",
            "/api/v1/agents/register",
            json_body={"name": name, "backend": backend},
        )
        agent_id = payload.get("id")
        if not isinstance(agent_id, str) or not agent_id:
            raise ControlError("register response has no id")
        self.agent_id = agent_id
        return agent_id

    def poll(self, timeout: float) -> list[Command]:
        if not self.agent_id:
            raise ControlError("agent is not registered")
        payload = self._request(
            "GET",
            f"/api/v1/agents/{self.agent_id}/commands",
            params={"timeout": str(timeout)},
            timeout=timeout + 5.0,
        )
        raw = payload.get("commands")
        if not isinstance(raw, list):
            return []
        commands: list[Command] = []
        for item in raw:
            command = _command(item)
            if command is not None:
                commands.append(command)
        return commands

    def post_levels(self, levels: Levels) -> None:
        self._request(
            "POST",
            f"/api/v1/agents/{self.agent_id}/levels",
            json_body={
                "mic_peak": levels.mic_peak,
                "mic_rms": levels.mic_rms,
                "system_peak": levels.system_peak,
                "system_rms": levels.system_rms,
            },
        )

    def post_activity(self, state: AgentStateName, session_id: str) -> None:
        self._request(
            "POST",
            f"/api/v1/agents/{self.agent_id}/activity",
            json_body={"state": state, "session_id": session_id},
        )

    def deliver(
        self,
        folder: Path,
        session_id: str,
        title: str,
        devices: dict[str, str],
    ) -> None:
        self.upload_with_retry(folder, session_id, title, devices)

    def upload_with_retry(
        self,
        folder: Path,
        session_id: str,
        title: str,
        devices: dict[str, str],
    ) -> None:
        """POST the tracks. HTTP 409 counts as success. 4xx other than 409 is final."""
        delay = 0.5
        last: Exception | None = None
        for attempt in range(self._attempts):
            try:
                self._upload_once(folder, session_id, title, devices)
                return
            except ControlError as exc:
                if exc.status == 409:
                    return
                last = exc
                if exc.status and exc.status < 500 and exc.status != 429:
                    raise
            except httpx.HTTPError as exc:
                last = exc
            if attempt + 1 < self._attempts:
                self._sleeper(delay)
                delay = min(delay * 2, 8.0)
        if last is None:
            raise ControlError("upload failed")
        raise last

    def _upload_once(
        self,
        folder: Path,
        session_id: str,
        title: str,
        devices: dict[str, str],
    ) -> None:
        files: list[tuple[str, tuple[str, BinaryIO, str]]] = []
        handles: list[BinaryIO] = []
        try:
            for track in TRACKS:
                path = find_track(folder, track)
                if path is None:
                    continue
                opened = path.open("rb")
                handles.append(opened)
                files.append((track, (path.name, opened, media_type_for(path))))
            if not files:
                raise ControlError(f"{session_id} has no audio to upload")
            data = {
                "session_id": session_id,
                "title": title or session_id,
                "agent": "remote",
                "devices": json.dumps(devices, sort_keys=True),
            }
            response = self._client.post(
                "/api/v1/sessions",
                data=data,
                files=files,
                headers=self._headers(),
            )
        finally:
            for stream in handles:
                stream.close()
        if response.status_code == 409:
            raise ControlError("session already exists", status=409)
        if response.status_code >= 400:
            raise ControlError(
                f"upload failed ({response.status_code})",
                status=response.status_code,
            )

    def _request(
        self,
        method: str,
        path: str,
        *,
        json_body: dict[str, object] | None = None,
        params: dict[str, str] | None = None,
        timeout: float | None = None,
    ) -> dict[str, object]:
        try:
            response = self._client.request(
                method,
                path,
                headers=self._headers(),
                json=json_body,
                params=params,
                timeout=timeout,
            )
        except httpx.HTTPError as exc:
            raise ControlError(str(exc)) from exc
        if response.status_code >= 400:
            raise ControlError(
                f"{method} {path} failed ({response.status_code})",
                status=response.status_code,
            )
        return _object(response)

    def _headers(self) -> dict[str, str]:
        if not self.token:
            return {}
        return {"Authorization": f"Bearer {self.token}"}


class LocalControl:
    """In-process agent. Indexes the folder directly and does not upload."""

    def __init__(
        self,
        hub: Hub,
        store: Store,
        config: Config | Callable[[], Config],
        publish: Publish | None = None,
        *,
        name: str = "local",
    ) -> None:
        self._hub = hub
        self._store = store
        self._publish = publish
        self._name = name
        if isinstance(config, Config):
            frozen = config

            def _read() -> Config:
                return frozen

            self._config = _read
        else:
            self._config = config
        self.agent_id = ""

    def register(self, name: str, backend: str) -> str:
        self.agent_id = self._hub.register(name, backend)
        return self.agent_id

    def poll(self, timeout: float) -> list[Command]:
        if not self.agent_id:
            raise ControlError("agent is not registered")
        try:
            return self._hub.poll(self.agent_id, timeout)
        except KeyError as exc:
            raise ControlError("agent is not registered") from exc

    def post_levels(self, levels: Levels) -> None:
        try:
            self._hub.set_levels(self.agent_id, levels)
        except KeyError as exc:
            raise ControlError("agent is not registered") from exc

    def post_activity(self, state: AgentStateName, session_id: str) -> None:
        try:
            self._hub.mark(self.agent_id, state, session_id)
        except KeyError as exc:
            raise ControlError("agent is not registered") from exc

    def deliver(
        self,
        folder: Path,
        session_id: str,
        title: str,
        devices: dict[str, str],
    ) -> None:
        config = self._config()
        current = read_meta(folder) or {}
        current["title"] = title or _str_field(current.get("title")) or session_id
        current["devices"] = devices
        current.setdefault("started_at", now_iso())
        current.setdefault("agent", self._name)
        current.setdefault(
            "languages",
            {
                "mic": config.transcription.language_mic,
                "system": config.transcription.language_system,
            },
        )
        current.setdefault("tags", [])
        current.setdefault("notes", "")
        write_meta(folder, current)
        existed = self._store.get(session_id) is not None
        self._store.ingest_folder(folder, preserve_edits=existed)
        if not existed:
            after_session_saved(self._store, config, session_id, emit=self._publish)


def _str_field(value: object) -> str:
    if isinstance(value, str):
        return value
    return ""


def _command(value: object) -> Command | None:
    if not isinstance(value, dict):
        return None
    kind = value.get("type")
    mic = value.get("mic")
    system = value.get("system")
    session_id = _str_field(value.get("session_id"))
    title = _str_field(value.get("title"))
    mic_name = mic if isinstance(mic, str) else None
    system_name = system if isinstance(system, str) else None
    if kind == "start":
        return Command(
            type="start",
            session_id=session_id,
            title=title,
            mic=mic_name,
            system=system_name,
        )
    if kind == "stop":
        return Command(
            type="stop", session_id=session_id, title=title, mic=mic_name, system=system_name
        )
    return None


def _object(response: httpx.Response) -> dict[str, object]:
    try:
        loaded: object = cast(object, response.json())
    except json.JSONDecodeError as exc:
        raise ControlError("response was not JSON") from exc
    if not isinstance(loaded, dict):
        return {}
    out: dict[str, object] = {}
    for key, value in loaded.items():
        if isinstance(key, str):
            out[key] = cast(object, value)
    return out
