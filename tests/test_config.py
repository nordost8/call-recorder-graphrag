"""Config file, environment, and explicit path precedence."""

from __future__ import annotations

from pathlib import Path

import pytest

from dictaphone.core.config import ConfigError, load_config, set_value


def test_missing_file_uses_defaults(tmp_path: Path) -> None:
    config = load_config(
        tmp_path / "missing.toml",
        data_dir=tmp_path / "data",
        state_dir=tmp_path / "state",
        environ={},
    )
    assert config.host == "127.0.0.1"
    assert config.port == 8765
    assert config.transcription.model == "small"
    assert config.transcription.language_mic == "uk"
    assert config.dialogue.merge_gap_s == 0.8
    assert config.data_dir == tmp_path / "data"


def test_toml_is_loaded(tmp_path: Path) -> None:
    path = tmp_path / "config.toml"
    path.write_text('port = 1111\nhost = "0.0.0.0"\n', encoding="utf-8")
    config = load_config(path, environ={})
    assert config.port == 1111
    assert config.host == "0.0.0.0"


def test_env_beats_file(tmp_path: Path) -> None:
    path = tmp_path / "config.toml"
    path.write_text("port = 1111\n", encoding="utf-8")
    config = load_config(
        path, environ={"DICTAPHONE_PORT": "2222", "DICTAPHONE_OPEN_BROWSER": "yes"}
    )
    assert config.port == 2222
    assert config.open_browser is True


def test_bool_coercion(tmp_path: Path) -> None:
    config = load_config(tmp_path / "missing.toml", environ={"DICTAPHONE_OPEN_BROWSER": "0"})
    assert config.open_browser is False


def test_generic_env_key(tmp_path: Path) -> None:
    config = load_config(
        tmp_path / "missing.toml",
        environ={"DICTAPHONE__transcription__beam_size": "4"},
    )
    assert config.transcription.beam_size == 4


def test_explicit_paths_beat_env(tmp_path: Path) -> None:
    explicit = tmp_path / "explicit"
    config = load_config(
        tmp_path / "missing.toml",
        data_dir=explicit,
        environ={"DICTAPHONE_DATA_DIR": str(tmp_path / "from-env")},
    )
    assert config.data_dir == explicit


def test_set_roundtrip(tmp_path: Path) -> None:
    config = load_config(
        tmp_path / "config.toml",
        data_dir=tmp_path / "data",
        state_dir=tmp_path / "state",
        environ={},
    )
    updated = set_value(config, "transcription.beam_size", "3")
    assert updated.transcription.beam_size == 3
    again = load_config(updated.path, environ={})
    assert again.transcription.beam_size == 3
    assert updated.path.stat().st_mode & 0o777 == 0o600


def test_bad_port_raises(tmp_path: Path) -> None:
    with pytest.raises(ConfigError):
        load_config(tmp_path / "missing.toml", environ={"DICTAPHONE_PORT": "nope"})
