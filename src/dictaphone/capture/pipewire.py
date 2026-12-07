"""PipeWire capture: microphone and system monitor as two WAV files.

This is the v0 recorder. ``pw-record`` writes the files; ``wpctl`` resolves the
default source and sink. The system track uses ``stream.capture.sink=true`` so
it hears the sink (the other side of a call) and not the microphone.
"""

from __future__ import annotations

import json
import re
import subprocess
from pathlib import Path
from typing import cast

from dictaphone.capture.base import Device, DeviceKind, RunningCapture
from dictaphone.core.audio import levels_for
from dictaphone.core.models import Levels

_NODE_NAME_RE = re.compile(r'node\.name\s*=\s*"([^"]+)"')


class PipeWireError(RuntimeError):
    """PipeWire tooling failed or returned something we cannot use."""


def parse_wpctl_node_name(text: str) -> str | None:
    """Return ``node.name`` from ``wpctl inspect`` output."""
    match = _NODE_NAME_RE.search(text)
    if match is None:
        return None
    return match.group(1)


def parse_pw_dump(payload: object) -> list[Device]:
    """Pull Audio/Source and Audio/Sink nodes out of ``pw-dump`` JSON."""
    if not isinstance(payload, list):
        return []
    devices: list[Device] = []
    for item in payload:
        if not isinstance(item, dict):
            continue
        if item.get("type") != "PipeWire:Interface:Node":
            continue
        info = item.get("info")
        if not isinstance(info, dict):
            continue
        props = info.get("props")
        if not isinstance(props, dict):
            continue
        media = props.get("media.class")
        name = props.get("node.name")
        if not isinstance(name, str) or not name:
            continue
        kind: DeviceKind
        if media == "Audio/Source":
            kind = "source"
        elif media == "Audio/Sink":
            kind = "sink"
        else:
            continue
        description = props.get("node.description")
        text = description if isinstance(description, str) and description else name
        devices.append(
            Device(
                id=str(item.get("id", "")),
                name=name,
                description=text,
                kind=kind,
                is_default=False,
            )
        )
    return devices


class _PipeWireRunning:
    def __init__(
        self,
        session_dir: Path,
        mic_target: str,
        system_target: str,
        mic_proc: subprocess.Popen[bytes],
        system_proc: subprocess.Popen[bytes],
    ) -> None:
        self.session_dir = session_dir
        self.mic_target = mic_target
        self.system_target = system_target
        self._procs: list[tuple[str, subprocess.Popen[bytes]]] = [
            ("microphone", mic_proc),
            ("system", system_proc),
        ]
        self._stopped = False

    def levels(self) -> Levels:
        return levels_for(self.session_dir)

    def unexpected_exit(self) -> list[str]:
        if self._stopped:
            return []
        dead: list[str] = []
        for label, proc in self._procs:
            if proc.poll() is not None:
                dead.append(label)
        return dead

    def stop(self) -> None:
        if self._stopped:
            return
        self._stopped = True
        for _label, proc in self._procs:
            if proc.poll() is None:
                proc.terminate()
        for _label, proc in self._procs:
            try:
                proc.wait(timeout=5)
            except subprocess.TimeoutExpired:
                proc.kill()
                proc.wait(timeout=5)


class PipeWireBackend:
    """v0 two-track PipeWire recorder."""

    name = "pipewire"

    def list_devices(self) -> list[Device]:
        devices: list[Device] = []
        try:
            result = subprocess.run(
                ["pw-dump"],
                capture_output=True,
                text=True,
                check=True,
                timeout=10,
            )
            payload: object = cast(object, json.loads(result.stdout))
            devices = parse_pw_dump(payload)
        except (
            OSError,
            subprocess.CalledProcessError,
            subprocess.TimeoutExpired,
            json.JSONDecodeError,
        ):
            devices = []
        try:
            mic, sink = self.defaults()
        except PipeWireError:
            mic, sink = "", ""
        if not devices:
            fallback: list[Device] = []
            if mic:
                fallback.append(Device(mic, mic, mic, "source", True))
            if sink:
                fallback.append(Device(sink, sink, sink, "sink", True))
            return fallback
        return [
            device.replace_default(device.name in {mic, sink} and device.name != "")
            for device in devices
        ]

    def defaults(self) -> tuple[str, str]:
        return (
            _wpctl_node_name("@DEFAULT_AUDIO_SOURCE@"),
            _wpctl_node_name("@DEFAULT_AUDIO_SINK@"),
        )

    def start(
        self,
        session_dir: Path,
        mic: str | None,
        system: str | None,
    ) -> RunningCapture:
        mic_target = mic
        system_target = system
        if mic_target is None or system_target is None:
            default_mic, default_system = self.defaults()
            mic_target = mic_target or default_mic
            system_target = system_target or default_system
        session_dir.mkdir(parents=True, exist_ok=True)
        mic_path = session_dir / "mic.wav"
        system_path = session_dir / "system.wav"
        try:
            mic_proc = _spawn_mic(mic_target, mic_path)
            system_proc = _spawn_system(system_target, system_path)
        except OSError as exc:
            raise PipeWireError(f"pw-record failed to start: {exc}") from exc
        return _PipeWireRunning(session_dir, mic_target, system_target, mic_proc, system_proc)


def _wpctl_node_name(special_id: str) -> str:
    try:
        result = subprocess.run(
            ["wpctl", "inspect", special_id],
            capture_output=True,
            text=True,
            check=True,
            timeout=10,
        )
    except (OSError, subprocess.CalledProcessError, subprocess.TimeoutExpired) as exc:
        raise PipeWireError(f"wpctl inspect {special_id} failed: {exc}") from exc
    name = parse_wpctl_node_name(result.stdout)
    if name is None:
        raise PipeWireError(f"node.name not found in wpctl output for {special_id}")
    return name


def _spawn_mic(target: str, path: Path) -> subprocess.Popen[bytes]:
    return subprocess.Popen(
        [
            "pw-record",
            "--target",
            target,
            "--channels",
            "1",
            "--rate",
            "48000",
            "--format",
            "s16",
            str(path),
        ]
    )


def _spawn_system(sink: str, path: Path) -> subprocess.Popen[bytes]:
    return subprocess.Popen(
        [
            "pw-record",
            "-P",
            "stream.capture.sink=true",
            "--target",
            sink,
            "--channels",
            "2",
            "--rate",
            "48000",
            str(path),
        ]
    )
