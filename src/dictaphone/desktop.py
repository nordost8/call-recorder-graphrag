"""Install a desktop entry for the current Dictaphone executable.

The entry runs ``dictaphone up``. It replaces older hand-written files that
pointed at a ``run.sh`` helper.
"""

from __future__ import annotations

import os
import shutil
from pathlib import Path


def data_home() -> Path:
    """``$XDG_DATA_HOME`` or ``~/.local/share``."""
    raw = os.environ.get("XDG_DATA_HOME")
    if raw:
        return Path(raw).expanduser()
    return Path.home() / ".local" / "share"


def find_icon() -> Path | None:
    """The packaged icon, or the one at the checkout root."""
    packaged = Path(__file__).resolve().parent / "assets" / "dictaphone.svg"
    if packaged.is_file():
        return packaged
    checkout = Path(__file__).resolve().parents[2] / "dictaphone.svg"
    if checkout.is_file():
        return checkout
    return None


def install_desktop(executable: str | None = None) -> Path:
    """Write ``dictaphone.desktop`` and copy the icon into the hicolor theme.

    Returns the desktop-file path.
    """
    root = data_home()
    apps = root / "applications"
    apps.mkdir(parents=True, exist_ok=True)
    icon = find_icon()
    if icon is not None:
        icon_dir = root / "icons" / "hicolor" / "scalable" / "apps"
        icon_dir.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(icon, icon_dir / "dictaphone.svg")
    program = (executable or "").strip() or shutil.which("dictaphone") or "dictaphone"
    path = apps / "dictaphone.desktop"
    path.write_text(desktop_entry(program), encoding="utf-8")
    return path


def desktop_entry(executable: str) -> str:
    """The ``.desktop`` file body for ``executable``."""
    command = _quote(executable) + " up --record"
    lines = [
        "[Desktop Entry]",
        "Type=Application",
        "Version=1.0",
        "Name=Dictaphone",
        "GenericName=Call recorder",
        "Comment=Two-track call recorder with local transcription",
        f"Exec={command}",
        "Icon=dictaphone",
        "Terminal=false",
        "Categories=AudioVideo;Audio;",
        "StartupNotify=true",
        "",
    ]
    return "\n".join(lines)


def _quote(executable: str) -> str:
    if any(character.isspace() for character in executable):
        escaped = executable.replace('"', r"\"")
        return f'"{escaped}"'
    return executable
