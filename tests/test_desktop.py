"""Desktop entry installation uses XDG paths and does not mention run.sh."""

from __future__ import annotations

from pathlib import Path

import pytest

from dictaphone.cli import main
from dictaphone.desktop import desktop_entry, install_desktop


def test_install_desktop_writes_entry_and_icon() -> None:
    path = install_desktop(executable="/opt/dictaphone/bin/dictaphone")
    text = path.read_text(encoding="utf-8")
    assert "Exec=/opt/dictaphone/bin/dictaphone up --record" in text
    assert "run.sh" not in text
    icon = path.parent.parent / "icons" / "hicolor" / "scalable" / "apps" / "dictaphone.svg"
    assert icon.is_file()
    assert "<svg" in icon.read_text(encoding="utf-8")


def test_entry_quotes_paths_with_spaces() -> None:
    text = desktop_entry(r"C:\Program Files\dictaphone.exe")
    assert 'Exec="C:\\Program Files\\dictaphone.exe" up' in text


def test_cli_install_desktop(capsys: pytest.CaptureFixture[str]) -> None:
    assert main(["install-desktop"]) == 0
    printed = Path(capsys.readouterr().out.strip())
    assert printed.is_file()
    assert printed.name == "dictaphone.desktop"
