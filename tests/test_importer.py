"""The importer reads v0 folders and never writes into them."""

from __future__ import annotations

import hashlib
from pathlib import Path

from dictaphone.core.audio import write_wav
from dictaphone.core.models import DialogueTurn, Segment, Transcript
from dictaphone.core.sidecar import write_transcript
from dictaphone.core.store import Store


def _snapshot(root: Path) -> dict[str, tuple[int, str]]:
    found: dict[str, tuple[int, str]] = {}
    for path in sorted(root.rglob("*")):
        if not path.is_file():
            continue
        digest = hashlib.sha256(path.read_bytes()).hexdigest()
        found[path.relative_to(root).as_posix()] = (path.stat().st_mtime_ns, digest)
    return found


def test_import_does_not_touch_source_files(store: Store, tmp_path: Path) -> None:
    source = tmp_path / "recordings"
    first = source / "20261005_181102"
    second = source / "20261006_090000"
    first.mkdir(parents=True)
    second.mkdir(parents=True)
    write_wav(first / "mic.wav", seconds=0.2, channels=1)
    write_wav(first / "system.wav", seconds=0.2, channels=2)
    write_wav(second / "mic.wav", seconds=0.15, channels=1)
    (second / "notes.txt").write_text("leave me", encoding="utf-8")
    write_transcript(
        first,
        Transcript(
            session_id="20261005_181102",
            model="tiny",
            device="cpu",
            created_at="2026-10-05T18:11:02+00:00",
            language_mic="uk",
            language_system="auto",
            segments=(
                Segment(track="mic", start=0.0, end=1.0, text="привіт з імпорту", speaker="me"),
            ),
            dialogue=(
                DialogueTurn(
                    speaker="me", track="mic", start=0.0, end=1.0, text="привіт з імпорту"
                ),
            ),
        ),
    )
    before = _snapshot(source)
    report = store.import_tree(source)
    after = _snapshot(source)
    assert before == after
    assert set(report.indexed) == {"20261005_181102", "20261006_090000"}
    assert not (first / "meta.json").exists()
    assert not (second / "meta.json").exists()
    assert store.require("20261005_181102").duration_s > 0
    assert store.search("привіт")
    store.patch("20261005_181102", title="Kept")
    assert _snapshot(source) == before
    store.import_tree(source)
    assert store.require("20261005_181102").title == "Kept"
    assert _snapshot(source) == before
    assert store.delete("20261005_181102") is False
    assert (first / "mic.wav").is_file()
    assert _snapshot(source) == before
