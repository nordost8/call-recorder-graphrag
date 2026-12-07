"""Index, full-text search, and delete rules."""

from __future__ import annotations

from pathlib import Path

from dictaphone.core.audio import write_wav
from dictaphone.core.models import DialogueTurn, Segment, Transcript
from dictaphone.core.store import Store


def _folder(root: Path, session_id: str) -> Path:
    folder = root / session_id
    folder.mkdir(parents=True)
    write_wav(folder / "mic.wav", seconds=0.2, channels=1)
    write_wav(folder / "system.wav", seconds=0.2, channels=2)
    return folder


def test_search_finds_ukrainian_text(store: Store, tmp_path: Path) -> None:
    folder = _folder(tmp_path / "ext", "20260101_120000")
    store.ingest_folder(folder)
    store.save_transcript(
        Transcript(
            session_id="20260101_120000",
            model="tiny",
            device="cpu",
            created_at="2026-01-01T00:00:00+00:00",
            language_mic="uk",
            language_system="auto",
            segments=(Segment(track="mic", start=0.0, end=1.0, text="привіт світ", speaker="me"),),
            dialogue=(
                DialogueTurn(speaker="me", track="mic", start=0.0, end=1.0, text="привіт світ"),
            ),
        ),
        write_sidecar=False,
    )
    hits = store.search("привіт")
    assert len(hits) == 1
    assert hits[0].session_id == "20260101_120000"
    assert "привіт" in hits[0].text
    assert store.search("") == []
    listed, total = store.list_sessions(query="привіт")
    assert total == 1
    assert listed[0].has_transcript is True


def test_enqueue_is_idempotent_while_active(store: Store, tmp_path: Path) -> None:
    folder = _folder(store.data_dir, "20260102_120000")
    store.ingest_folder(folder)
    first = store.enqueue_job("20260102_120000", "{}")
    second = store.enqueue_job("20260102_120000", "{}")
    assert first.id == second.id
    assert first.status == "queued"


def test_delete_inside_data_dir_moves_to_trash(store: Store) -> None:
    session_id = "20260103_120000"
    folder = _folder(store.data_dir, session_id)
    store.ingest_folder(folder)
    assert store.delete(session_id) is True
    assert not folder.exists()
    assert store.get(session_id) is None
    trash = store.data_dir / ".trash"
    assert any(path.name.startswith(session_id) for path in trash.iterdir())


def test_patch_keeps_wav_bytes(store: Store) -> None:
    session_id = "20260104_120000"
    folder = _folder(store.data_dir, session_id)
    wav = folder / "mic.wav"
    before = (wav.stat().st_mtime_ns, wav.read_bytes())
    store.ingest_folder(folder)
    store.patch(session_id, title="Renamed", tags=["a"])
    assert wav.stat().st_mtime_ns == before[0]
    assert wav.read_bytes() == before[1]
    assert store.require(session_id).title == "Renamed"
