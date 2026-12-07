"""REST routes: sessions, jobs, search, auth, and Range."""

from __future__ import annotations

import threading
import time
from dataclasses import replace
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from dictaphone.core.audio import write_wav
from dictaphone.core.config import Config
from dictaphone.core.store import Store
from dictaphone.server.app import create_app
from dictaphone.server.state import AppState
from dictaphone.transcribe.base import RawSegment, TranscriptionCancelled
from dictaphone.transcribe.fake import FakeEngine


def _wav(path: Path) -> None:
    write_wav(path, seconds=0.2, channels=1, freq=440.0)


def test_health_docs_and_info(client: TestClient) -> None:
    assert client.get("/api/v1/health").json() == {"status": "ok"}
    docs = client.get("/docs")
    assert docs.status_code == 200
    info = client.get("/api/v1/info").json()
    assert info["engine"] == "fake"
    assert info["device"] == "cpu"
    assert "tiny" in info["models"]


def test_session_crud_upload_range_and_search(client: TestClient, tmp_path: Path) -> None:
    wav = tmp_path / "mic.wav"
    _wav(wav)
    with wav.open("rb") as handle:
        created = client.post(
            "/api/v1/sessions",
            data={"title": "Hello", "tags": "a, b"},
            files={"mic": ("mic.wav", handle, "audio/wav")},
        )
    assert created.status_code == 201
    body = created.json()
    session_id = body["id"]
    assert body["title"] == "Hello"
    assert body["tags"] == ["a", "b"]

    patched = client.patch(
        f"/api/v1/sessions/{session_id}", json={"title": "Renamed", "notes": "n"}
    )
    assert patched.status_code == 200
    assert patched.json()["title"] == "Renamed"

    audio = client.get(f"/api/v1/sessions/{session_id}/audio/mic", headers={"Range": "bytes=0-3"})
    assert audio.status_code == 206
    assert audio.content == b"RIFF"
    assert audio.headers["content-range"].startswith("bytes 0-3/")

    peaks = client.get(f"/api/v1/sessions/{session_id}/peaks?buckets=4")
    assert peaks.status_code == 200
    assert peaks.json()["peaks"]

    queued = client.post(f"/api/v1/sessions/{session_id}/transcribe", json={})
    assert queued.status_code == 202
    job_id = queued.json()["id"]
    status = ""
    for _ in range(50):
        job = client.get(f"/api/v1/jobs/{job_id}").json()
        status = str(job["status"])
        if status in {"done", "failed", "cancelled"}:
            break
        time.sleep(0.05)
    assert status == "done"
    transcript = client.get(f"/api/v1/sessions/{session_id}/transcript")
    assert transcript.status_code == 200
    assert transcript.json()["segments"][0]["text"] == "mic:uk"
    exported = client.get(f"/api/v1/sessions/{session_id}/export?format=txt")
    assert "Me:" in exported.text
    hits = client.get("/api/v1/search", params={"q": "mic"}).json()["hits"]
    assert hits and hits[0]["session_id"] == session_id

    assert client.delete(f"/api/v1/sessions/{session_id}").status_code == 204
    assert client.get(f"/api/v1/sessions/{session_id}").status_code == 404


def test_transcribe_is_idempotent_while_queued(config: Config, store: Store) -> None:
    folder = config.data_dir / "20260101_010101"
    folder.mkdir(parents=True)
    _wav(folder / "mic.wav")
    store.ingest_folder(folder)
    app = create_app(config, store=store, engine=FakeEngine(), start_worker=False)
    with TestClient(app) as client:
        first = client.post("/api/v1/sessions/20260101_010101/transcribe", json={})
        second = client.post("/api/v1/sessions/20260101_010101/transcribe", json={})
        assert first.status_code == 202
        assert second.status_code == 200
        assert first.json()["id"] == second.json()["id"]
        cancelled = client.delete(f"/api/v1/jobs/{first.json()['id']}")
        assert cancelled.status_code == 200
        assert cancelled.json()["status"] == "cancelled"
        again = client.post("/api/v1/sessions/20260101_010101/transcribe", json={})
        assert again.status_code == 202
        claimed = store.claim_next_job()
        assert claimed is not None
        store.finish_job(claimed.id, status="done", progress=1.0, error=None)
        rejected = client.delete(f"/api/v1/jobs/{claimed.id}")
        assert rejected.status_code == 409


def test_cancel_running_job_and_reject_finished(config: Config, store: Store) -> None:
    folder = config.data_dir / "20260102_010101"
    folder.mkdir(parents=True)
    _wav(folder / "mic.wav")
    store.ingest_folder(folder)

    class Blocking(FakeEngine):
        def __init__(self) -> None:
            self.entered = threading.Event()

        def transcribe_file(self, path: Path, **kwargs: object) -> list[RawSegment]:
            del path
            should_cancel = kwargs.get("should_cancel")
            self.entered.set()
            while True:
                if callable(should_cancel) and should_cancel():
                    raise TranscriptionCancelled()
                time.sleep(0.02)

    engine = Blocking()
    app = create_app(config, store=store, engine=engine, start_worker=True)
    with TestClient(app) as client:
        queued = client.post("/api/v1/sessions/20260102_010101/transcribe", json={})
        job_id = queued.json()["id"]
        assert engine.entered.wait(2)
        cancelled = client.delete(f"/api/v1/jobs/{job_id}")
        assert cancelled.status_code == 200
        assert cancelled.json()["status"] == "cancelled"
        deadline = time.monotonic() + 2
        status = ""
        while time.monotonic() < deadline:
            status = str(client.get(f"/api/v1/jobs/{job_id}").json()["status"])
            if status == "cancelled":
                break
            time.sleep(0.05)
        assert status == "cancelled"


def test_finished_missing_and_settings(client: TestClient, config: Config) -> None:
    assert client.get("/api/v1/jobs/does-not-exist").status_code == 404
    assert client.get("/api/v1/sessions/not*valid").status_code == 400
    updated = client.put(
        "/api/v1/settings",
        json={
            "transcription": {"beam_size": 3},
            "webhooks": {"urls": ["http://example.invalid/hook"], "secret": "s"},
        },
    )
    assert updated.status_code == 200
    body = updated.json()
    assert body["transcription"]["beam_size"] == 3
    assert "token" not in body
    assert "s" in body["webhooks"]["secret"]
    deps = client.app.state.deps
    assert isinstance(deps, AppState)
    assert deps.config().transcription.beam_size == 3
    assert deps.webhooks.urls == ["http://example.invalid/hook"]
    saved = config.path.read_text(encoding="utf-8")
    assert "beam_size = 3" in saved


def test_remote_bind_requires_token(config: Config, store: Store) -> None:
    remote = replace(config, host="0.0.0.0", token="secret-token")
    app = create_app(remote, store=store, engine=FakeEngine(), start_worker=False)
    with TestClient(app) as client:
        assert client.get("/api/v1/health").status_code == 401
        assert client.get("/docs").status_code == 401
        headers = {"Authorization": "Bearer secret-token"}
        assert client.get("/api/v1/health", headers=headers).status_code == 200
        assert client.get("/docs", headers=headers).status_code == 200
        assert (
            client.get("/api/v1/health", headers={"Authorization": "Bearer wrong"}).status_code
            == 401
        )


def test_record_without_agent_is_conflict(client: TestClient) -> None:
    assert client.post("/api/v1/record/start", json={}).status_code == 409


def test_sse_hello(client: TestClient) -> None:
    with client.stream("GET", "/api/v1/events") as response:
        assert response.status_code == 200
        text = ""
        for line in response.iter_lines():
            text += line + "\n"
            if "hello" in line:
                break
    assert "event: hello" in text


def test_panel_is_served(client: TestClient) -> None:
    page = client.get("/")
    assert page.status_code == 200
    assert "app.js" in page.text
    assert client.get("/styles.css").status_code == 200
    script = client.get("/app.js")
    assert script.status_code == 200
    assert "import" in script.text


def test_webhook_fires_on_upload(client: TestClient, tmp_path: Path) -> None:
    deps = client.app.state.deps
    assert isinstance(deps, AppState)
    bodies: list[bytes] = []

    def transport(url: str, headers: dict[str, str], body: bytes, timeout: float) -> int:
        del url, timeout
        assert headers["X-Dictaphone-Signature"].startswith("sha256=")
        bodies.append(body)
        return 204

    deps.webhooks.urls = ["http://hooks.invalid/hook"]
    deps.webhooks.secret = "topsecret"
    deps.webhooks.transport = transport
    deps.webhooks.backoff_s = 0
    wav = tmp_path / "mic.wav"
    _wav(wav)
    with wav.open("rb") as handle:
        created = client.post(
            "/api/v1/sessions",
            data={"title": "Hooked"},
            files={"mic": ("mic.wav", handle, "audio/wav")},
        )
    assert created.status_code == 201
    assert deps.webhooks.flush(2)
    joined = b" ".join(bodies)
    assert b"session.created" in joined
    assert b"recording.finished" in joined


def test_summary_route_uses_provider(
    client: TestClient,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    wav = tmp_path / "mic.wav"
    _wav(wav)
    with wav.open("rb") as handle:
        created = client.post(
            "/api/v1/sessions",
            files={"mic": ("mic.wav", handle, "audio/wav")},
        )
    session_id = created.json()["id"]
    queued = client.post(f"/api/v1/sessions/{session_id}/transcribe", json={})
    job_id = queued.json()["id"]
    status = ""
    for _ in range(50):
        status = str(client.get(f"/api/v1/jobs/{job_id}").json()["status"])
        if status in {"done", "failed", "cancelled"}:
            break
        time.sleep(0.05)
    assert status == "done"
    assert client.get(f"/api/v1/sessions/{session_id}/summary").status_code == 404
    assert client.post(f"/api/v1/sessions/{session_id}/summarize").status_code == 409

    def fake_summarize(transcript: object, settings: object, **kwargs: object) -> str:
        del transcript, settings, kwargs
        return "Synthetic summary."

    monkeypatch.setattr("dictaphone.summary.summarize", fake_summarize)
    client.put("/api/v1/settings", json={"summary": {"provider": "ollama", "model": "tiny"}})
    summarised = client.post(f"/api/v1/sessions/{session_id}/summarize")
    assert summarised.status_code == 200
    assert summarised.json()["text"] == "Synthetic summary."
    assert "Synthetic summary." in client.get(f"/api/v1/sessions/{session_id}/summary").text
