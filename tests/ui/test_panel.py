"""Browser walk through the panel. Skipped when Playwright has no Chromium.

Screenshots for the README are written when DICTAPHONE_SCREENSHOTS=1.
"""

from __future__ import annotations

import os
import re
import socket
import threading
import time
from pathlib import Path
from typing import Any

import httpx
import pytest
import uvicorn

from dictaphone.agent.agent import Agent
from dictaphone.agent.control import LocalControl
from dictaphone.agent.queue import Outbox
from dictaphone.capture import get_backend
from dictaphone.core.audio import write_wav
from dictaphone.core.config import Config
from dictaphone.core.dialogue import merge_dialogue
from dictaphone.core.models import Segment, Transcript
from dictaphone.core.store import Store
from dictaphone.server.app import create_app
from dictaphone.server.state import AppState
from dictaphone.transcribe.fake import FakeEngine

pytestmark = pytest.mark.ui


def test_panel_record_library_session_settings(
    config: Config,
    store: Store,
    tmp_path: Path,
) -> None:
    playwright = pytest.importorskip("playwright.sync_api")
    port = _free_port()
    app = create_app(config, store=store, engine=FakeEngine(), open_browser=False)
    server = uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=port, log_level="warning"))
    thread = threading.Thread(target=server.run, daemon=True)
    thread.start()
    base = f"http://127.0.0.1:{port}"
    _wait_healthy(base)
    deps = app.state.deps
    assert isinstance(deps, AppState)
    stop = threading.Event()
    agent = Agent(
        get_backend("fake"),
        LocalControl(deps.hub, deps.store, deps.config, deps.publish, name="local"),
        Outbox(config.state_dir / "outbox"),
        data_dir=config.data_dir,
        spool_dir=config.state_dir / "spool",
        local=True,
        name="local",
    )
    agent.register()
    threading.Thread(target=agent.run, args=(stop,), daemon=True).start()
    session_id = _seed(base, store, tmp_path)

    try:
        with playwright.sync_playwright() as pw:
            try:
                browser = pw.chromium.launch(headless=True)
            except Exception as exc:
                pytest.skip(f"playwright chromium is missing: {exc}")
            context = browser.new_context(
                viewport={"width": 1280, "height": 800},
                color_scheme="light",
                locale="en-US",
            )
            page = context.new_page()
            page.add_init_script("localStorage.setItem('dictaphone.lang', 'en')")
            page.goto(f"{base}/#/record", wait_until="networkidle")
            page.get_by_label("Title").fill("Browser take")
            page.get_by_role("button", name="Record").click()
            page.get_by_role("button", name="Stop").wait_for(timeout=5000)
            page.wait_for_function(
                """() => Number(document.querySelector('#track-me')
                    ?.getAttribute('aria-valuenow')) > 0""",
                timeout=5000,
            )
            page.wait_for_function(
                "() => document.querySelector('#timer')?.textContent !== '00:00'",
                timeout=3000,
            )
            if os.environ.get("DICTAPHONE_SCREENSHOTS") == "1":
                _shot(page, "record.png")
            page.get_by_role("button", name="Stop").click()
            page.get_by_role("button", name="Record").wait_for(timeout=5000)

            page.goto(f"{base}/#/library", wait_until="networkidle")
            page.get_by_role("link", name="Browser take").wait_for(timeout=8000)
            page.get_by_label("Search transcripts").fill("notes")
            page.locator("mark").first.wait_for()
            assert "notes" in page.locator("mark").first.inner_text().lower()
            if os.environ.get("DICTAPHONE_SCREENSHOTS") == "1":
                _shot(page, "library.png")

            page.goto(f"{base}/#/session/{session_id}", wait_until="networkidle")
            page.wait_for_function(
                "() => { const audio = document.querySelector('#player');"
                " return !!audio && audio.duration > 5; }"
            )
            line = page.get_by_role("button", name=re.compile("Please include"))
            line.click()
            current = page.evaluate("document.querySelector('#player').currentTime")
            assert current == pytest.approx(2.0, abs=0.15)
            page.locator("#wave").click(position={"x": 20, "y": 40})
            page.locator("#time").click()
            page.keyboard.press("ArrowRight")
            moved = page.evaluate("document.querySelector('#player').currentTime")
            assert moved >= 4
            page.keyboard.press("Space")
            page.wait_for_function("() => document.querySelector('#player')?.paused === false")
            page.keyboard.press("Space")
            page.wait_for_function("() => document.querySelector('#player')?.paused === true")
            page.get_by_label("Title").fill("Monday standup revised")
            page.get_by_label("Title").blur()
            page.get_by_text("Saved").wait_for()
            page.once("dialog", lambda dialog: dialog.dismiss())
            page.get_by_role("button", name="Delete").click()
            assert session_id in page.url
            if os.environ.get("DICTAPHONE_SCREENSHOTS") == "1":
                _shot(page, "session.png")

            page.goto(f"{base}/#/settings", wait_until="networkidle")
            page.get_by_label("Beam size").fill("3")
            page.get_by_role("button", name="Save settings").click()
            page.get_by_text("Saved").wait_for()
            assert page.get_by_label("Microphone language").input_value() == "uk"
            if os.environ.get("DICTAPHONE_SCREENSHOTS") == "1":
                _shot(page, "settings.png")

            page.set_viewport_size({"width": 390, "height": 844})
            page.goto(f"{base}/#/record", wait_until="networkidle")
            page.get_by_role("button", name="Record").wait_for()
            assert _fits(page)
            page.goto(f"{base}/#/session/{session_id}", wait_until="networkidle")
            assert _fits(page)
            context.close()
            browser.close()
    finally:
        stop.set()
        server.should_exit = True
        thread.join(timeout=5)


def _seed(base: str, store: Store, tmp_path: Path) -> str:
    wav = tmp_path / "mic.wav"
    system = tmp_path / "system.wav"
    write_wav(wav, seconds=8, freq=440)
    write_wav(system, seconds=8, freq=220, channels=2)
    with wav.open("rb") as mic_handle, system.open("rb") as system_handle:
        created = httpx.post(
            f"{base}/api/v1/sessions",
            data={"title": "Monday standup", "tags": "work"},
            files={
                "mic": ("mic.wav", mic_handle, "audio/wav"),
                "system": ("system.wav", system_handle, "audio/wav"),
            },
            timeout=10,
        )
    created.raise_for_status()
    session_id = str(created.json()["id"])
    segments = [
        Segment("mic", 0.4, 1.6, "I will send the notes after this call.", "me"),
        Segment("system", 2.0, 4.2, "Please include the date in the title.", "them"),
        Segment("mic", 4.6, 6.4, "Done. The title is Monday standup.", "me"),
    ]
    store.save_transcript(
        Transcript(
            session_id=session_id,
            model="fake",
            device="cpu",
            created_at="2026-01-01T00:00:00+00:00",
            language_mic="en",
            language_system="uk",
            segments=tuple(segments),
            dialogue=tuple(merge_dialogue(segments, gap_s=0.8)),
        )
    )
    return session_id


def _fits(page: Any) -> bool:
    wide = page.evaluate("() => document.documentElement.scrollWidth")
    view = page.evaluate("() => document.documentElement.clientWidth")
    return int(wide) <= int(view) + 1


def _shot(page: Any, name: str) -> None:
    root = Path(__file__).resolve().parents[2] / "docs" / "screenshots"
    root.mkdir(parents=True, exist_ok=True)
    page.screenshot(path=str(root / name), full_page=name in {"session.png", "settings.png"})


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
    raise RuntimeError("panel server did not start")


def _free_port() -> int:
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])
