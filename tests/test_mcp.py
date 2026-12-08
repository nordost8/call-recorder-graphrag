"""MCP tools against the API through the SDK's in-memory client."""

from __future__ import annotations

import asyncio
import socket
import threading
import time
from pathlib import Path

import httpx
import pytest
import uvicorn
from mcp import Client

from dictaphone.core.audio import write_wav
from dictaphone.core.config import Config
from dictaphone.core.dialogue import merge_dialogue
from dictaphone.core.models import Segment, Transcript
from dictaphone.core.store import Store
from dictaphone.mcp.server import build_server
from dictaphone.server.app import create_app
from dictaphone.summary import write_summary
from dictaphone.transcribe.fake import FakeEngine


def test_mcp_tools_round_trip(config: Config, store: Store, tmp_path: Path) -> None:
    port = _free_port()
    app = create_app(config, store=store, engine=FakeEngine(), start_worker=False)
    server = uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=port, log_level="warning"))
    thread = threading.Thread(target=server.run, daemon=True)
    thread.start()
    base = f"http://127.0.0.1:{port}"
    _wait_healthy(base)
    http = httpx.Client(base_url=base, timeout=10)
    try:
        wav = tmp_path / "mic.wav"
        write_wav(wav, seconds=0.2)
        with wav.open("rb") as handle:
            created = http.post(
                "/api/v1/sessions",
                data={"title": "Standup"},
                files={"mic": ("mic.wav", handle, "audio/wav")},
            )
        assert created.status_code == 201
        session_id = str(created.json()["id"])
        segment = Segment("mic", 0.2, 1.5, "Send the notes today.", "me")
        store.save_transcript(
            Transcript(
                session_id=session_id,
                model="fake",
                device="cpu",
                created_at="2026-01-01T00:00:00+00:00",
                language_mic="en",
                language_system="auto",
                segments=(segment,),
                dialogue=tuple(merge_dialogue([segment], gap_s=0.8)),
            )
        )
        session = store.require(session_id)
        write_summary(Path(session.folder), "Notes were promised.")
        mcp_server, _client = build_server(base, "", http=http)

        async def _call() -> None:
            async with Client(mcp_server) as mcp:
                listed = await mcp.list_tools()
                names = sorted(tool.name for tool in listed.tools)
                assert names == [
                    "ask_calls",
                    "find_entities",
                    "get_entity",
                    "get_summary",
                    "get_transcript",
                    "list_sessions",
                    "list_tasks",
                    "search_transcripts",
                ]
                entities = await mcp.call_tool("find_entities", {"query": ""})
                assert entities.is_error is False
                sessions = await mcp.call_tool("list_sessions", {"limit": 5})
                assert sessions.is_error is False
                assert "Standup" in sessions.content[0].text
                found = await mcp.call_tool("search_transcripts", {"query": "notes"})
                assert found.is_error is False
                assert "notes" in found.content[0].text.lower()
                transcript = await mcp.call_tool(
                    "get_transcript",
                    {"session_id": session_id, "format": "txt"},
                )
                assert transcript.is_error is False
                assert "Me:" in transcript.content[0].text
                summary = await mcp.call_tool("get_summary", {"session_id": session_id})
                assert summary.is_error is False
                assert "promised" in summary.content[0].text

        asyncio.run(_call())
    finally:
        http.close()
        server.should_exit = True
        thread.join(timeout=5)


def test_mcp_import_is_the_official_sdk() -> None:
    pytest.importorskip("mcp")
    from mcp.server import MCPServer

    assert MCPServer.__name__ == "MCPServer"


def _wait_healthy(base: str) -> None:
    deadline = time.monotonic() + 8
    while time.monotonic() < deadline:
        try:
            response = httpx.get(f"{base}/api/v1/health", timeout=0.4)
        except httpx.HTTPError:
            time.sleep(0.05)
            continue
        if response.status_code == 200:
            return
        time.sleep(0.05)
    raise RuntimeError("mcp test server did not start")


def _free_port() -> int:
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])
