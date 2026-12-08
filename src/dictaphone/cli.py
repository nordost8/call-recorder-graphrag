"""Command line: record, serve, transcribe, and inspect the library."""

from __future__ import annotations

import argparse
import contextlib
import os
import select
import shutil
import signal
import subprocess
import sys
import threading
import time
from pathlib import Path
from typing import cast

from fastapi import FastAPI

from dictaphone.agent.agent import Agent
from dictaphone.agent.control import HttpControl, LocalControl
from dictaphone.agent.queue import Outbox
from dictaphone.capture import get_backend
from dictaphone.capture.base import CaptureBackend, RunningCapture
from dictaphone.capture.pipewire import PipeWireError
from dictaphone.core.audio import (
    AudioError,
    analyze_level,
    compress_folder,
    level_verdict_line,
    media_duration,
)
from dictaphone.core.config import (
    Config,
    ConfigError,
    load_config,
    render_toml,
    set_value,
    with_overrides,
)
from dictaphone.core.export import ExportFormat, ExportView, export_transcript
from dictaphone.core.hub import Command
from dictaphone.core.lifecycle import after_session_saved
from dictaphone.core.sidecar import write_meta
from dictaphone.core.silence import SilenceWatch
from dictaphone.core.store import SessionNotFound, Store
from dictaphone.core.timeutil import now_iso, parse_age
from dictaphone.server.app import create_app
from dictaphone.server.auth import ensure_remote_token
from dictaphone.server.state import AppState
from dictaphone.transcribe.base import Engine
from dictaphone.transcribe.fake import FakeEngine
from dictaphone.transcribe.service import resolve_options, transcribe_session

_MIC_LABEL = "МІКРОФОН"
_SYS_LABEL = "СИСТЕМА "


def main(argv: list[str] | None = None) -> int:
    """Run one command. Returns a process status code."""
    parser = _parser()
    ns = parser.parse_args(argv)
    try:
        config = _load(ns)
        command = _text(ns, "command")
        if command == "up":
            return _cmd_up(config, ns)
        if command == "server":
            return _cmd_server(config, ns)
        if command == "agent":
            return _cmd_agent(config, ns)
        if command == "record":
            return _cmd_record(config, ns)
        if command == "transcribe":
            return _cmd_transcribe(config, ns)
        if command == "list":
            return _cmd_list(config, ns)
        if command == "show":
            return _cmd_show(config, ns)
        if command == "export":
            return _cmd_export(config, ns)
        if command == "compress":
            return _cmd_compress(config, ns)
        if command == "import":
            return _cmd_import(config, ns)
        if command == "devices":
            return _cmd_devices(config, ns)
        if command == "doctor":
            return _cmd_doctor(config, ns)
        if command == "config":
            return _cmd_config(config, ns)
        if command == "mcp":
            return _cmd_mcp(config, ns)
        if command == "install-desktop":
            return _cmd_install_desktop()
        if command == "graph":
            return _cmd_graph(config, ns)
        if command == "ask":
            return _cmd_ask(config, ns)
    except ConfigError as exc:
        print(f"config: {exc}", file=sys.stderr)
        return 2
    except BrokenPipeError:
        return 0
    print(f"unknown command {command}", file=sys.stderr)
    return 2


def console_entry() -> None:
    """Setuptools entry point. Propagates the status code."""
    sys.exit(main())


def _parser() -> argparse.ArgumentParser:
    common = argparse.ArgumentParser(add_help=False)
    # SUPPRESS so a flag before the subcommand is not wiped by the subparser
    # copy of the same option (argparse applies subparser defaults last).
    common.add_argument("--config", default=argparse.SUPPRESS, help="path to config.toml")
    common.add_argument("--data-dir", default=argparse.SUPPRESS, help="recordings directory")
    common.add_argument("--state-dir", default=argparse.SUPPRESS, help="index, spool, and cache")
    parser = argparse.ArgumentParser(
        prog="dictaphone",
        description="Two-track recorder, local transcription, and a REST API.",
        parents=[common],
    )
    sub = parser.add_subparsers(dest="command", required=True)

    up = sub.add_parser("up", parents=[common], help="server and local agent in one process")
    _bind_flags(up)
    up.add_argument("--backend", default=None)
    up.add_argument("--no-browser", action="store_true")
    up.add_argument("--record", action="store_true", help="start recording as soon as it is up")
    up.add_argument("--engine", choices=("whisper", "fake"), default="whisper")

    server = sub.add_parser("server", parents=[common], help="REST API only")
    _bind_flags(server)
    server.add_argument("--open-browser", action="store_true")
    server.add_argument("--engine", choices=("whisper", "fake"), default="whisper")

    agent = sub.add_parser("agent", parents=[common], help="capture agent for a remote server")
    agent.add_argument("--server", default=None, help="server base URL")
    agent.add_argument("--token", default=None)
    agent.add_argument("--backend", default=None)

    record = sub.add_parser("record", parents=[common], help="terminal recorder (ENTER stops)")
    record.add_argument("--seconds", type=int, default=None)
    record.add_argument("--mic", default=None)
    record.add_argument("--sink", default=None)
    record.add_argument("--system", default=None, help="alias of --sink")
    record.add_argument("--backend", default=None)
    record.add_argument("--list", action="store_true", help="list devices and exit")

    transcribe = sub.add_parser("transcribe", parents=[common], help="transcribe one session")
    transcribe.add_argument("session", nargs="?")
    transcribe.add_argument("--all-pending", action="store_true")
    transcribe.add_argument("--engine", choices=("whisper", "fake"), default="whisper")
    transcribe.add_argument("--model", default=None)

    listing = sub.add_parser("list", parents=[common], help="list indexed sessions")
    listing.add_argument("--query", "-q", default="")
    listing.add_argument("--limit", type=int, default=50)

    show = sub.add_parser("show", parents=[common], help="show one session")
    show.add_argument("session")

    export = sub.add_parser("export", parents=[common], help="print a transcript")
    export.add_argument("session")
    export.add_argument("--format", required=True, choices=("txt", "md", "srt", "vtt", "json"))
    export.add_argument("--view", default=None, choices=("dialogue", "mic", "system"))
    export.add_argument("--track", default=None, choices=("mic", "system"))

    compress = sub.add_parser("compress", parents=[common], help="encode WAV tracks to Opus")
    compress.add_argument("session", nargs="?")
    compress.add_argument("--older-than", default=None, help="age like 7d, 12h, 30m")

    importer = sub.add_parser("import", parents=[common], help="index existing session folders")
    importer.add_argument("path", nargs="?")

    devices = sub.add_parser("devices", parents=[common], help="list capture devices")
    devices.add_argument("--backend", default=None)

    doctor = sub.add_parser("doctor", parents=[common], help="check tools, disk, and CUDA")
    doctor.add_argument("--typecheck", action="store_true", help="run mypy --strict")

    config = sub.add_parser("config", parents=[common], help="show or edit config.toml")
    config.add_argument("action", choices=("path", "show", "set"))
    config.add_argument("key", nargs="?")
    config.add_argument("value", nargs="?")

    mcp = sub.add_parser("mcp", parents=[common], help="MCP server over stdio")
    mcp.add_argument("--server", default=None, help="Dictaphone base URL")
    mcp.add_argument("--token", default=None, help="bearer token when the server requires one")

    graph = sub.add_parser("graph", parents=[common], help="knowledge graph of the calls")
    graph.add_argument("action", choices=("build", "entities", "show", "tasks"))
    graph.add_argument("target", nargs="*", help="session ids (build) or entity id (show)")
    graph.add_argument("--force", action="store_true", help="re-extract unchanged sessions")
    graph.add_argument("--query", "-q", default="")
    graph.add_argument("--limit", type=int, default=30)
    graph.add_argument("--model", default=None, help="override summary.model")

    ask = sub.add_parser("ask", parents=[common], help="ask a question about past calls")
    ask.add_argument("question", nargs="+")
    ask.add_argument("--context", action="store_true", help="print the retrieved context")
    ask.add_argument("--no-llm", action="store_true", help="retrieve only, do not answer")

    sub.add_parser(
        "install-desktop",
        parents=[common],
        help="write a desktop entry for this install",
    )
    return parser


def _bind_flags(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("--host", default=None)
    parser.add_argument("--port", type=int, default=None)
    parser.add_argument("--token", default=None)


def _load(ns: argparse.Namespace) -> Config:
    data = _opt_path(ns, "data_dir")
    state = _opt_path(ns, "state_dir")
    path = _opt_path(ns, "config")
    return load_config(path, data_dir=data, state_dir=state)


def _cmd_up(config: Config, ns: argparse.Namespace) -> int:
    config = _bound(config, ns)
    config, created = ensure_remote_token(config)
    if created:
        print(f"auth token (saved to {config.path}): {config.token}", flush=True)
        print("  browsers: open the server URL and paste it on the sign-in page", flush=True)
    store = Store.open(config)
    open_browser = config.open_browser and not _flag(ns, "no_browser")
    app = create_app(
        config,
        store=store,
        engine=_optional_engine(ns),
        open_browser=open_browser,
    )
    deps = _deps(app.state.deps)
    backend = _backend(config, ns)
    agent = Agent(
        backend,
        LocalControl(deps.hub, deps.store, deps.config, deps.publish, name="local"),
        Outbox(config.state_dir / "outbox"),
        data_dir=config.data_dir,
        spool_dir=config.state_dir / "spool",
        local=True,
        name="local",
        auto_stop_silence_s=config.audio.auto_stop_silence_min * 60.0,
    )
    agent_id = agent.register()
    if _flag(ns, "record"):
        # Queued before the agent thread starts, so capture begins on its first poll.
        session_id = deps.store.allocate_session_id()
        deps.hub.push(agent_id, Command(type="start", session_id=session_id))
        print(f"recording {session_id}; stop it in the panel", flush=True)
    stop = threading.Event()
    thread = threading.Thread(target=agent.run, args=(stop,), name="dictaphone-agent", daemon=True)
    thread.start()
    try:
        _serve(config, app)
    finally:
        stop.set()
        thread.join(timeout=5)
    return 0


def _cmd_server(config: Config, ns: argparse.Namespace) -> int:
    config = _bound(config, ns)
    config, created = ensure_remote_token(config)
    if created:
        print(f"auth token (saved to {config.path}): {config.token}", flush=True)
        print("  browsers: open the server URL and paste it on the sign-in page", flush=True)
    app = create_app(
        config,
        engine=_optional_engine(ns),
        open_browser=_flag(ns, "open_browser"),
    )
    _serve(config, app)
    return 0


def _serve(config: Config, app: FastAPI) -> None:
    import uvicorn

    uvicorn.run(app, host=config.host, port=config.port)


def _cmd_agent(config: Config, ns: argparse.Namespace) -> int:
    url = _text(ns, "server") or config.agent_server_url
    token = _text(ns, "token")
    if not token:
        token = config.token
    control = HttpControl(url, token)
    backend = _backend(config, ns)
    agent = Agent(
        backend,
        control,
        Outbox(config.state_dir / "outbox"),
        data_dir=config.data_dir,
        spool_dir=config.state_dir / "spool",
        local=False,
        name="remote",
        auto_stop_silence_s=config.audio.auto_stop_silence_min * 60.0,
    )
    stop = threading.Event()

    def _stop(_signum: int, _frame: object) -> None:
        stop.set()

    signal.signal(signal.SIGINT, _stop)
    try:
        agent.register()
        print(f"agent {agent.agent_id} -> {url}", flush=True)
        agent.run(stop)
    except KeyboardInterrupt:
        stop.set()
    finally:
        control.close()
    return 0


def _cmd_record(config: Config, ns: argparse.Namespace) -> int:
    backend = _backend(config, ns)
    if _flag(ns, "list"):
        return _print_devices(backend)
    system = _text(ns, "system")
    sink = _text(ns, "sink")
    if system and sink and system != sink:
        print("pass only one of --system and --sink", file=sys.stderr)
        return 2
    seconds_raw = cast(object, getattr(ns, "seconds", None))
    seconds = seconds_raw if isinstance(seconds_raw, int) else None
    if seconds is not None and seconds < 0:
        print("--seconds must be >= 0", file=sys.stderr)
        return 2
    try:
        mic_target, system_target = _targets(backend, _text(ns, "mic"), system or sink)
    except (PipeWireError, OSError, RuntimeError, ValueError) as exc:
        _device_error(exc)
        return 1
    store = Store.open(config)
    session_id = store.allocate_session_id()
    folder = config.data_dir / session_id
    print(f"  мікрофон node : {mic_target}")
    print(f"  система  node : {system_target}")
    try:
        capture = backend.start(folder, mic_target, system_target)
    except (PipeWireError, OSError, RuntimeError, NotImplementedError, ValueError) as exc:
        _device_error(exc)
        return 1
    return _run_capture(config, store, capture, session_id, seconds)


def _run_capture(
    config: Config,
    store: Store,
    capture: RunningCapture,
    session_id: str,
    seconds: int | None,
) -> int:
    folder = capture.session_dir
    mic_path = folder / "mic.wav"
    system_path = folder / "system.wav"
    print("\n  ● ЗАПИС ІДЕ")
    print(f"    мікрофон → {mic_path}")
    print(f"    система  → {system_path}")
    print("    (для голосового клонування: 15-30с, тихе приміщення, розмовний темп,")
    print("     без музики й луни, рівна гучність без крику/шепоту)")
    interrupted = False
    died = False
    try:
        if seconds is None:
            limit_s = config.audio.auto_stop_silence_min * 60.0
            if limit_s > 0:
                minutes = config.audio.auto_stop_silence_min
                print(f"  (авто-стоп після {minutes} хв тиші на обох доріжках)")
            if _wait_enter_or_silence(capture, SilenceWatch(limit_s)):
                print("\n  ■ Довга тиша на обох доріжках, запис зупинено автоматично.")
        else:
            print(f"\n  (авто-стоп через {seconds} c)")
            died = _wait_seconds(capture, seconds)
    except KeyboardInterrupt:
        interrupted = True
    except EOFError:
        interrupted = False
    capture.stop()
    suffix = " (Ctrl+C)" if interrupted else ""
    print(f"\n  ■ ЗУПИНЕНО{suffix}")
    _print_track(_MIC_LABEL, mic_path)
    _print_track(_SYS_LABEL, system_path)
    print(f"\n  Папка запису: {folder}\n")
    if seconds is None:
        with contextlib.suppress(KeyboardInterrupt, EOFError):
            input("  ↵ ENTER, щоб закрити...")
    mic_ok = mic_path.is_file() and mic_path.stat().st_size > 0
    system_ok = system_path.is_file() and system_path.stat().st_size > 0
    if not mic_ok and not system_ok:
        print("ПОМИЛКА: обидва треки порожні", file=sys.stderr)
        return 1
    write_meta(
        folder,
        {
            "title": session_id,
            "started_at": now_iso(),
            "devices": {"mic": capture.mic_target, "system": capture.system_target},
            "agent": "record",
            "languages": {
                "mic": config.transcription.language_mic,
                "system": config.transcription.language_system,
            },
            "tags": [],
            "notes": "",
        },
    )
    store.ingest_folder(folder)
    after_session_saved(store, config, session_id)
    if died and not interrupted:
        print("ПОМИЛКА: запис зупинився раніше часу", file=sys.stderr)
        return 1
    return 0


def _wait_enter_or_silence(capture: RunningCapture, watch: SilenceWatch) -> bool:
    """Block until ENTER, a dead recorder, or the silence limit. True on silence.

    Without a usable ``select`` on stdin (Windows consoles, pipes) this falls
    back to a plain ``input()`` and the silence watch is not applied.
    """
    prompt = "\n  ↵ Натисни ENTER, щоб зупинити запис..."
    if watch.limit_s <= 0 or os.name != "posix" or not sys.stdin.isatty():
        input(prompt)
        return False
    print(prompt, end="", flush=True)
    watch_stdin = True
    while True:
        if watch_stdin:
            ready, _w, _x = select.select([sys.stdin], [], [], 1.0)
            if ready:
                if sys.stdin.readline():
                    return False
                watch_stdin = False  # EOF: only the silence limit can stop it now
        else:
            time.sleep(1.0)
        if capture.unexpected_exit():
            return False
        if watch.feed(capture.levels()):
            return True


def _wait_seconds(capture: RunningCapture, seconds: int) -> bool:
    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline:
        if capture.unexpected_exit():
            return True
        time.sleep(min(0.2, max(0.0, deadline - time.monotonic())))
    return bool(capture.unexpected_exit())


def _print_track(label: str, path: Path) -> None:
    duration = media_duration(path) if path.is_file() else 0.0
    size_mb = path.stat().st_size / 1e6 if path.is_file() else 0.0
    print(f"    {label} : {duration:6.1f} c  {size_mb:6.1f} MB  {path}")
    print(level_verdict_line(label, analyze_level(path)))


def _targets(backend: CaptureBackend, mic: str, system: str) -> tuple[str, str]:
    default_mic, default_system = backend.defaults()
    return mic or default_mic, system or default_system


def _device_error(exc: BaseException) -> None:
    print(f"ПОМИЛКА: {exc}", file=sys.stderr)
    print("Підказка: запусти з --list, щоб побачити пристрої.", file=sys.stderr)


def _cmd_transcribe(config: Config, ns: argparse.Namespace) -> int:
    store = Store.open(config)
    if _flag(ns, "all_pending"):
        ids = store.pending_ids()
    else:
        session = _text(ns, "session")
        if not session:
            print("pass a session id or --all-pending", file=sys.stderr)
            return 2
        ids = [session]
    if not ids:
        print("nothing to transcribe")
        return 0
    engine_name = _text(ns, "engine") or "whisper"
    model = _text(ns, "model")
    overrides: dict[str, object] = {}
    if model:
        overrides["model"] = model
    options = resolve_options(config, overrides)
    failed = False
    for session_id in ids:
        try:
            engine = _engine(engine_name, options.model, options.device, options.compute_type)
            transcribe_session(
                store,
                engine,
                session_id,
                options,
                gap_s=config.dialogue.merge_gap_s,
                drop_bleed=config.dialogue.drop_mic_bleed,
            )
        except (SessionNotFound, RuntimeError, OSError) as exc:
            print(f"{session_id}: {exc}", file=sys.stderr)
            failed = True
            continue
        print(session_id)
    return 1 if failed else 0


def _engine(name: str, model: str, device: str, compute_type: str) -> Engine:
    if name == "fake":
        return FakeEngine()
    from dictaphone.transcribe.engine import WhisperEngine

    return WhisperEngine(model, device, compute_type)


def _cmd_list(config: Config, ns: argparse.Namespace) -> int:
    store = Store.open(config)
    limit = _int(ns, "limit", 50)
    sessions, total = store.list_sessions(query=_text(ns, "query"), limit=limit)
    print(f"{total} session(s)")
    for session in sessions:
        print(f"{session.id}  {session.status:12}  {session.duration_s:7.1f}s  {session.title}")
    return 0


def _cmd_show(config: Config, ns: argparse.Namespace) -> int:
    store = Store.open(config)
    session_id = _text(ns, "session")
    try:
        session = store.require(session_id)
    except SessionNotFound:
        print(f"session not found: {session_id}", file=sys.stderr)
        return 1
    print(f"{session.id}  {session.status}  {session.duration_s:.1f}s")
    print(session.title)
    print(session.folder)
    transcript = store.transcript_for(session_id)
    if transcript is not None:
        print(export_transcript(transcript, format="txt", title=session.title), end="")
    return 0


def _cmd_export(config: Config, ns: argparse.Namespace) -> int:
    store = Store.open(config)
    session_id = _text(ns, "session")
    try:
        session = store.require(session_id)
    except SessionNotFound:
        print(f"session not found: {session_id}", file=sys.stderr)
        return 1
    transcript = store.transcript_for(session_id)
    if transcript is None:
        print("transcript not found", file=sys.stderr)
        return 1
    view_text = _text(ns, "view") or _text(ns, "track") or "dialogue"
    view = cast(ExportView, view_text)
    fmt = cast(ExportFormat, _text(ns, "format"))
    print(
        export_transcript(
            transcript,
            format=fmt,
            view=view,
            title=session.title,
            gap_s=config.dialogue.merge_gap_s,
        ),
        end="",
    )
    return 0


def _cmd_compress(config: Config, ns: argparse.Namespace) -> int:
    store = Store.open(config)
    session_id = _text(ns, "session")
    older = _text(ns, "older_than")
    if not session_id and not older:
        print("pass a session id or --older-than", file=sys.stderr)
        return 2
    if session_id:
        try:
            sessions = [store.require(session_id)]
        except SessionNotFound:
            print(f"session not found: {session_id}", file=sys.stderr)
            return 1
    else:
        sessions = []
        offset = 0
        while True:
            page, total = store.list_sessions(limit=200, offset=offset)
            sessions.extend(page)
            offset += len(page)
            if not page or offset >= total:
                break
    cutoff = None
    if older:
        try:
            cutoff = time.time() - parse_age(older).total_seconds()
        except ValueError as exc:
            print(str(exc), file=sys.stderr)
            return 2
    count = 0
    for session in sessions:
        if cutoff is not None and _started_epoch(session.started_at) > cutoff:
            continue
        try:
            written = compress_folder(
                Path(session.folder),
                bitrate=config.audio.opus_bitrate,
                keep_wav=config.audio.keep_wav,
            )
        except AudioError as exc:
            print(f"{session.id}: {exc}", file=sys.stderr)
            return 1
        if written:
            store.ingest_folder(Path(session.folder), preserve_edits=True)
            count += 1
            print(session.id)
    print(f"compressed {count}")
    return 0


def _cmd_import(config: Config, ns: argparse.Namespace) -> int:
    source_text = _text(ns, "path")
    source = Path(source_text).expanduser() if source_text else config.data_dir
    store = Store.open(config)
    report = store.import_tree(source)
    print(f"indexed {len(report.indexed)}")
    for session_id in report.indexed:
        print(f"  {session_id}")
    for warning in report.warnings:
        print(f"warning: {warning}", file=sys.stderr)
    return 0


def _cmd_devices(config: Config, ns: argparse.Namespace) -> int:
    return _print_devices(_backend(config, ns))


def _print_devices(backend: CaptureBackend) -> int:
    try:
        devices = backend.list_devices()
    except (PipeWireError, OSError, RuntimeError, NotImplementedError, ValueError) as exc:
        print(str(exc), file=sys.stderr)
        return 1
    for device in devices:
        mark = " default" if device.is_default else ""
        print(f"{device.kind:6} {device.name}  {device.description}{mark}")
    return 0


def _cmd_doctor(config: Config, ns: argparse.Namespace) -> int:
    ok = True
    tools = ["ffmpeg", "ffprobe"]
    if sys.platform.startswith("linux"):
        tools.extend(["pw-record", "wpctl"])
    for tool in tools:
        found = shutil.which(tool)
        if found:
            print(f"{tool}: ok ({found})")
        else:
            print(f"{tool}: MISSING")
            ok = False
    from dictaphone.transcribe.cuda import probe_device

    resolved, error = probe_device("auto")
    if resolved == "cuda" and not error:
        print("gpu: cuda available")
    else:
        detail = f" ({error})" if error else ""
        print(f"gpu: {resolved}{detail}")
    smi = shutil.which("nvidia-smi")
    if smi:
        result = subprocess.run(
            [smi, "--query-gpu=name,memory.total", "--format=csv,noheader"],
            capture_output=True,
            text=True,
            check=False,
        )
        line = result.stdout.strip().splitlines()
        if result.returncode == 0 and line:
            print(f"nvidia-smi: {line[0]}")
        else:
            print("nvidia-smi: present, query failed")
    for label, path in (("data_dir", config.data_dir), ("state_dir", config.state_dir)):
        probe = path if path.exists() else path.parent
        if not probe.exists():
            probe = Path("/")
        try:
            usage = shutil.disk_usage(probe)
        except OSError as exc:
            print(f"disk {label}: {exc}")
            continue
        print(f"disk {label}: {usage.free / 1e9:.1f} GB free ({probe})")
    cache = Path.home() / ".cache" / "huggingface" / "hub"
    state = "present" if cache.is_dir() else "absent"
    print(f"model cache: {cache} ({state})")
    print("wasapi: implemented (PyAudioWPatch loopback + microphone); UNTESTED on real Windows")
    if sys.platform == "win32":
        import importlib

        try:
            importlib.import_module("pyaudiowpatch")
        except ImportError:
            print("wasapi package: missing (pip install 'dictaphone[windows]')")
        else:
            print("wasapi package: PyAudioWPatch imports")
    print("macos capture: roadmap, not implemented")
    if _flag(ns, "typecheck") and not _typecheck():
        ok = False
    return 0 if ok else 1


def _cmd_graph(config: Config, ns: argparse.Namespace) -> int:
    from dictaphone.graph.extract import ExtractionError
    from dictaphone.graph.service import (
        GraphUnavailable,
        index_session,
        make_complete,
        pending_sessions,
    )
    from dictaphone.graph.store import EntityNotFound, graph_for
    from dictaphone.graph.text import format_clock
    from dictaphone.summary import SummaryError

    store = Store.open(config)
    graph = graph_for(config.state_dir)
    action = _text(ns, "action")
    targets: list[str] = list(getattr(ns, "target", []) or [])
    limit = _int(ns, "limit", 30)
    if action == "build":
        try:
            complete, model = make_complete(config.summary, model=_text(ns, "model"))
        except GraphUnavailable as exc:
            print(f"graph: {exc}", file=sys.stderr)
            return 2
        ids = targets or pending_sessions(store, graph)
        if not ids:
            print("every transcribed session is already in the graph")
            return 0
        failed = 0
        for number, session_id in enumerate(ids, start=1):
            started = time.monotonic()
            try:
                record = index_session(
                    store, graph, session_id, complete, model=model, force=_flag(ns, "force")
                )
            except (ExtractionError, SummaryError) as exc:
                failed += 1
                print(f"[{number}/{len(ids)}] {session_id}: failed: {exc}", file=sys.stderr)
                continue
            took = time.monotonic() - started
            if record is None:
                print(f"[{number}/{len(ids)}] {session_id}: no transcript")
            else:
                print(
                    f"[{number}/{len(ids)}] {session_id}: "
                    f"{record.entities} entities, {record.facts} facts ({took:.0f}s)"
                )
        stats = graph.stats()
        print(
            f"graph: {stats['entities']} entities, {stats['facts']} facts, "
            f"{stats['sessions']} sessions"
        )
        return 1 if failed else 0
    if action == "entities":
        for entity in graph.list_entities(query=_text(ns, "query"), limit=limit):
            print(
                f"{entity.id:5}  {entity.kind:12}  {entity.sessions:3} calls  "
                f"{entity.name}" + (f"  ({', '.join(entity.aliases)})" if entity.aliases else "")
            )
        return 0
    if action == "show":
        if not targets or not targets[0].isdigit():
            print("pass an entity id (see: dictaphone graph entities)", file=sys.stderr)
            return 2
        try:
            entity = graph.entity(int(targets[0]))
        except EntityNotFound:
            print(f"entity not found: {targets[0]}", file=sys.stderr)
            return 1
        print(f"{entity.name}  [{entity.kind}]  {entity.sessions} calls")
        if entity.description:
            print(entity.description)
        for fact in graph.facts_for_entity(entity.id, limit=limit):
            print(f"  {fact.said_on[:10]} {fact.session_id} {format_clock(fact.at_s)}  {fact.text}")
        return 0
    for fact in graph.tasks(limit=limit):
        due = f"  (due: {fact.due})" if fact.due else ""
        print(f"{fact.said_on[:10]} {fact.session_id} {format_clock(fact.at_s)}  {fact.text}{due}")
    return 0


def _cmd_ask(config: Config, ns: argparse.Namespace) -> int:
    from dictaphone.graph.service import (
        GraphUnavailable,
        ask,
        make_answerer,
        render_context,
    )
    from dictaphone.graph.store import graph_for

    question = " ".join(getattr(ns, "question", []) or [])
    store = Store.open(config)
    complete = None
    if not _flag(ns, "no_llm"):
        try:
            complete = make_answerer(config.summary)
        except GraphUnavailable as exc:
            print(f"(no answer: {exc}; showing the retrieved context)", file=sys.stderr)
    result = ask(graph_for(config.state_dir), store, question, complete)
    titles = {item.session_id: item.session_id for item in result.context}
    if result.answer:
        print(result.answer)
        print()
    elif result.error:
        print(f"no answer: {result.error}", file=sys.stderr)
    if _flag(ns, "context") or not result.answer:
        print(render_context(result.context, titles))
    return 0 if result.context else 1


def _cmd_mcp(config: Config, ns: argparse.Namespace) -> int:
    try:
        from dictaphone.mcp.server import run
    except ImportError as exc:
        print(
            f"dictaphone mcp needs the mcp extra (pip install 'dictaphone[mcp]'): {exc}",
            file=sys.stderr,
        )
        return 2
    url = _text(ns, "server") or config.agent_server_url
    token = _text(ns, "token") or config.token
    return run(url, token)


def _cmd_install_desktop() -> int:
    from dictaphone.desktop import install_desktop

    path = install_desktop()
    print(path)
    return 0


def _optional_engine(ns: argparse.Namespace) -> Engine | None:
    if _text(ns, "engine") != "fake":
        return None
    return FakeEngine()


def _typecheck() -> bool:
    root = _source_root()
    if root is None:
        print("typecheck: source checkout not found", file=sys.stderr)
        return False
    result = subprocess.run(
        [sys.executable, "-m", "mypy", "--strict", "src"],
        cwd=root,
        check=False,
    )
    return result.returncode == 0


def _source_root() -> Path | None:
    starts = [Path.cwd(), Path(__file__).resolve()]
    for start in starts:
        for candidate in [start, *start.parents]:
            if (candidate / "pyproject.toml").is_file() and (
                candidate / "src" / "dictaphone"
            ).is_dir():
                return candidate
    return None


def _cmd_config(config: Config, ns: argparse.Namespace) -> int:
    action = _text(ns, "action")
    if action == "path":
        print(config.path)
        return 0
    if action == "show":
        print(render_toml(config), end="")
        return 0
    key = _text(ns, "key")
    if not key or _missing(ns, "value"):
        print("usage: dictaphone config set KEY VALUE", file=sys.stderr)
        return 2
    updated = set_value(config, key, _text(ns, "value"))
    print(f"set {key} in {updated.path}")
    return 0


def _backend(config: Config, ns: argparse.Namespace) -> CaptureBackend:
    name = _text(ns, "backend") or config.backend
    return get_backend(name)


def _bound(config: Config, ns: argparse.Namespace) -> Config:
    port = _optional_int(ns, "port")
    return with_overrides(
        config,
        host=_text(ns, "host") or None,
        port=port,
        token=_text(ns, "token") or None,
        backend=_text(ns, "backend") or None,
    )


def _deps(value: object) -> AppState:
    if not isinstance(value, AppState):
        raise RuntimeError("server state is missing")
    return value


def _started_epoch(text: str) -> float:
    from datetime import datetime

    try:
        parsed = datetime.fromisoformat(text)
    except ValueError:
        return 0.0
    if parsed.tzinfo is None:
        parsed = parsed.astimezone()
    return parsed.timestamp()


def _opt_path(ns: argparse.Namespace, name: str) -> Path | None:
    text = _text(ns, name)
    if not text:
        return None
    return Path(text).expanduser()


def _text(ns: argparse.Namespace, name: str) -> str:
    value = cast(object, getattr(ns, name, ""))
    if value is None:
        return ""
    if isinstance(value, str):
        return value
    return ""


def _flag(ns: argparse.Namespace, name: str) -> bool:
    return bool(cast(object, getattr(ns, name, False)))


def _int(ns: argparse.Namespace, name: str, default: int) -> int:
    value = cast(object, getattr(ns, name, default))
    if isinstance(value, int) and not isinstance(value, bool):
        return value
    return default


def _optional_int(ns: argparse.Namespace, name: str) -> int | None:
    value = cast(object, getattr(ns, name, None))
    if isinstance(value, int) and not isinstance(value, bool):
        return value
    return None


def _missing(ns: argparse.Namespace, name: str) -> bool:
    return cast(object, getattr(ns, name, None)) is None
