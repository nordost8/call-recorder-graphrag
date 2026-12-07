"""Disk queue of recordings that still need to be delivered."""

from __future__ import annotations

import json
from dataclasses import dataclass
from pathlib import Path
from typing import cast


@dataclass(frozen=True)
class OutboxItem:
    session_id: str
    folder: str
    title: str
    devices: dict[str, str]
    attempts: int


class Outbox:
    """One JSON file per session under ``root``."""

    def __init__(self, root: Path) -> None:
        self.root = root

    def put(self, item: OutboxItem) -> None:
        self.root.mkdir(parents=True, exist_ok=True)
        path = self._path(item.session_id)
        payload = {
            "session_id": item.session_id,
            "folder": item.folder,
            "title": item.title,
            "devices": dict(item.devices),
            "attempts": item.attempts,
        }
        path.write_text(json.dumps(payload, sort_keys=True), encoding="utf-8")

    def discard(self, session_id: str) -> None:
        path = self._path(session_id)
        if path.is_file():
            path.unlink()

    def items(self) -> list[OutboxItem]:
        if not self.root.is_dir():
            return []
        found: list[OutboxItem] = []
        for path in sorted(self.root.glob("*.json")):
            item = _read(path)
            if item is not None:
                found.append(item)
        return found

    def bump(self, session_id: str) -> None:
        current = _read(self._path(session_id))
        if current is None:
            return
        self.put(
            OutboxItem(
                session_id=current.session_id,
                folder=current.folder,
                title=current.title,
                devices=current.devices,
                attempts=current.attempts + 1,
            )
        )

    def _path(self, session_id: str) -> Path:
        safe = session_id.replace("/", "_")
        return self.root / f"{safe}.json"


def _read(path: Path) -> OutboxItem | None:
    if not path.is_file():
        return None
    try:
        loaded: object = cast(object, json.loads(path.read_text(encoding="utf-8")))
    except (OSError, json.JSONDecodeError):
        return None
    if not isinstance(loaded, dict):
        return None
    session_id = loaded.get("session_id")
    folder = loaded.get("folder")
    title = loaded.get("title")
    attempts = loaded.get("attempts")
    devices = loaded.get("devices")
    if not isinstance(session_id, str) or not isinstance(folder, str):
        return None
    if not isinstance(title, str):
        title = session_id
    if isinstance(attempts, bool) or not isinstance(attempts, int):
        attempts = 0
    parsed: dict[str, str] = {}
    if isinstance(devices, dict):
        for key, value in devices.items():
            if isinstance(key, str) and isinstance(value, str):
                parsed[key] = value
    return OutboxItem(
        session_id=session_id,
        folder=folder,
        title=title,
        devices=parsed,
        attempts=attempts,
    )
