"""CLI record, list, transcribe, and config."""

from __future__ import annotations

from pathlib import Path

import pytest

from dictaphone.cli import main
from dictaphone.core.audio import write_wav
from dictaphone.core.config import load_config
from dictaphone.core.store import Store


def _args(tmp_path: Path, *rest: str) -> list[str]:
    return [
        "--data-dir",
        str(tmp_path / "data"),
        "--state-dir",
        str(tmp_path / "state"),
        "--config",
        str(tmp_path / "config.toml"),
        *rest,
    ]


def _store(tmp_path: Path) -> Store:
    config = load_config(
        tmp_path / "config.toml",
        data_dir=tmp_path / "data",
        state_dir=tmp_path / "state",
        environ={},
    )
    return Store.open(config)


def test_record_fake_prints_verdict_and_indexes(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    code = main(_args(tmp_path, "record", "--backend", "fake", "--seconds", "0"))
    assert code == 0
    out = capsys.readouterr().out
    assert "ЗАПИС ІДЕ" in out
    assert "✓ ОК" in out
    assert "МІКРОФОН" in out
    folders = [
        path for path in (tmp_path / "data").iterdir() if path.is_dir() and path.name != ".trash"
    ]
    assert len(folders) == 1
    assert (folders[0] / "mic.wav").is_file()
    assert (folders[0] / "system.wav").is_file()
    sessions, total = _store(tmp_path).list_sessions()
    assert total == 1
    assert sessions[0].id == folders[0].name
    listed = main(_args(tmp_path, "list"))
    assert listed == 0
    assert folders[0].name in capsys.readouterr().out


def test_record_list_does_not_create_a_session(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    code = main(_args(tmp_path, "record", "--backend", "fake", "--list"))
    assert code == 0
    assert "mic0" in capsys.readouterr().out
    assert not (tmp_path / "data").exists()


def test_transcribe_and_export_fake(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    assert main(_args(tmp_path, "record", "--backend", "fake", "--seconds", "0")) == 0
    capsys.readouterr()
    session_id = _store(tmp_path).list_sessions()[0][0].id
    code = main(_args(tmp_path, "transcribe", session_id, "--engine", "fake"))
    assert code == 0
    exported = main(_args(tmp_path, "export", session_id, "--format", "txt"))
    assert exported == 0
    assert "mic:uk" in capsys.readouterr().out


def test_import_command(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    source = tmp_path / "src" / "20260202_020202"
    source.mkdir(parents=True)
    write_wav(source / "mic.wav", seconds=0.1)
    code = main(_args(tmp_path, "import", str(tmp_path / "src")))
    assert code == 0
    assert "20260202_020202" in capsys.readouterr().out
    assert not (source / "meta.json").exists()


def test_config_set(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    code = main(_args(tmp_path, "config", "set", "transcription.model", "tiny"))
    assert code == 0
    text = (tmp_path / "config.toml").read_text(encoding="utf-8")
    assert 'model = "tiny"' in text
    capsys.readouterr()


def test_devices_and_mcp(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    assert main(_args(tmp_path, "devices", "--backend", "fake")) == 0
    assert "Fake microphone" in capsys.readouterr().out
    code = main(_args(tmp_path, "doctor"))
    report = capsys.readouterr().out
    assert "UNTESTED on real Windows" in report
    assert code in {0, 1}
