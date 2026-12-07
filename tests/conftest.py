"""Keep tests away from the user's home, config, and recordings."""

from __future__ import annotations

import os
from collections.abc import Iterator
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from dictaphone.core.config import Config, load_config
from dictaphone.core.store import Store
from dictaphone.server.app import create_app
from dictaphone.transcribe.fake import FakeEngine

_KEEP = {
    "DICTAPHONE_DATA_DIR",
    "DICTAPHONE_STATE_DIR",
    "DICTAPHONE_CONFIG",
    "DICTAPHONE_SCREENSHOTS",
}


@pytest.fixture(autouse=True)
def isolate_home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Point HOME and DICTAPHONE_* at the test directory."""
    browsers = Path.home() / ".cache" / "ms-playwright"
    if "PLAYWRIGHT_BROWSERS_PATH" not in os.environ and browsers.is_dir():
        monkeypatch.setenv("PLAYWRIGHT_BROWSERS_PATH", str(browsers))
    home = tmp_path / "home"
    home.mkdir()
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("XDG_CONFIG_HOME", str(home / ".config"))
    monkeypatch.setenv("XDG_DATA_HOME", str(home / ".local" / "share"))
    monkeypatch.setenv("DICTAPHONE_DATA_DIR", str(tmp_path / "data"))
    monkeypatch.setenv("DICTAPHONE_STATE_DIR", str(tmp_path / "state"))
    monkeypatch.setenv("DICTAPHONE_CONFIG", str(home / ".config" / "dictaphone" / "config.toml"))
    for key in list(os.environ):
        if key.startswith("DICTAPHONE_") and key not in _KEEP:
            monkeypatch.delenv(key, raising=False)


@pytest.fixture
def config(tmp_path: Path) -> Config:
    return load_config(
        tmp_path / "config.toml",
        data_dir=tmp_path / "data",
        state_dir=tmp_path / "state",
        environ={},
    )


@pytest.fixture
def store(config: Config) -> Store:
    return Store.open(config)


@pytest.fixture
def client(config: Config, store: Store) -> Iterator[TestClient]:
    app = create_app(config, store=store, engine=FakeEngine(), start_worker=True)
    with TestClient(app) as test_client:
        yield test_client
