"""Примітивний двоканальний диктофон для PipeWire (Linux).

Записує ОДНОЧАСНО і РОЗДІЛЬНО:
  * mic.wav     — твій мікрофон (дефолтне джерело)
  * system.wav  — весь системний звук (монітор дефолтного sink'а): голос
                  співрозмовника з дзвінка, відео тощо — усе, КРІМ мікрофона.

Сенс: маючи два окремі треки, кожен голос можна транскрибувати своєю мовою
(твій — українською, Жені — російською) без змішування.

TYPE SAFETY GUARD: на старті запускається mypy --strict по цьому файлу. Будь-яке
порушення типів — негайний вихід (код 2) ще до будь-якого запису. Патерн
запозичено з ProductFeed (apps/python-worker/main.py).
"""

from __future__ import annotations

import argparse
import datetime as dt
import re
import subprocess
import sys
import time
import wave
from array import array
from dataclasses import dataclass
from pathlib import Path

PROJECT_DIR = Path(__file__).resolve().parent
REC_ROOT = Path.home() / "Recordings" / "dictaphone"

_NODE_NAME_RE = re.compile(r'node\.name\s*=\s*"([^"]+)"')


# --------------------------------------------------------------------------- #
# Type gate                                                                    #
# --------------------------------------------------------------------------- #
def _assert_types_clean() -> None:
    """Запустити mypy --strict на цьому файлі; вийти негайно при помилці типів."""
    try:
        result = subprocess.run(
            [
                sys.executable,
                "-m",
                "mypy",
                str(Path(__file__).resolve()),
                "--config-file",
                str(PROJECT_DIR / "mypy.ini"),
            ],
            capture_output=True,
            text=True,
        )
    except OSError as exc:
        print(f"STARTUP ABORTED — type checker could not run: {exc}", file=sys.stderr)
        sys.exit(2)

    if result.returncode != 0:
        print("STARTUP ABORTED — mypy type errors detected:\n", file=sys.stderr)
        sys.stderr.write(result.stdout)
        sys.stderr.write(result.stderr)
        sys.exit(2)


# --------------------------------------------------------------------------- #
# Device discovery (PipeWire / WirePlumber)                                    #
# --------------------------------------------------------------------------- #
def _wpctl_node_name(special_id: str) -> str:
    """Повернути node.name для @DEFAULT_AUDIO_SINK@ / @DEFAULT_AUDIO_SOURCE@."""
    try:
        out = subprocess.run(
            ["wpctl", "inspect", special_id],
            capture_output=True,
            text=True,
            check=True,
        ).stdout
    except (OSError, subprocess.CalledProcessError) as exc:
        raise RuntimeError(f"wpctl inspect {special_id} не вдався: {exc}") from exc

    match = _NODE_NAME_RE.search(out)
    if match is None:
        raise RuntimeError(f"не знайдено node.name у виводі wpctl для {special_id}")
    return match.group(1)


def list_devices() -> None:
    """Показати поточний стан аудіопристроїв (wpctl status)."""
    subprocess.run(["wpctl", "status"], check=False)


# --------------------------------------------------------------------------- #
# Recording                                                                    #
# --------------------------------------------------------------------------- #
@dataclass(frozen=True)
class Track:
    """Один трек запису: підпроцес pw-record + цільовий файл."""

    label: str
    path: Path
    proc: subprocess.Popen[bytes]


def _spawn_mic(target: str, path: Path) -> subprocess.Popen[bytes]:
    return subprocess.Popen(
        [
            "pw-record",
            "--target", target,
            "--channels", "1",
            "--rate", "48000",
            "--format", "s16",
            str(path),
        ]
    )


def _spawn_system(sink: str, path: Path) -> subprocess.Popen[bytes]:
    return subprocess.Popen(
        [
            "pw-record",
            "-P", "stream.capture.sink=true",
            "--target", sink,
            "--channels", "2",
            "--rate", "48000",
            str(path),
        ]
    )


def _wav_duration(path: Path) -> float:
    if not path.exists():
        return 0.0
    try:
        with wave.open(str(path), "rb") as handle:
            frames = handle.getnframes()
            rate = handle.getframerate()
        return frames / float(rate) if rate else 0.0
    except (wave.Error, OSError):
        return 0.0


@dataclass(frozen=True)
class LevelReport:
    """Пікова й середньоквадратична (RMS) гучність доріжки, у частках від full-scale (16-біт)."""

    peak_pct: float
    rms_pct: float


def _analyze_level(path: Path) -> LevelReport | None:
    """Порахувати peak/RMS 16-бітної mono/stereo доріжки без застарілого audioop."""
    if not path.exists():
        return None
    try:
        with wave.open(str(path), "rb") as handle:
            if handle.getsampwidth() != 2:
                return None
            raw = handle.readframes(handle.getnframes())
    except (wave.Error, OSError):
        return None
    if not raw:
        return None

    samples = array("h")
    samples.frombytes(raw[: len(raw) - (len(raw) % 2)])
    if sys.byteorder == "big":
        samples.byteswap()
    if not samples:
        return None

    full_scale = 32768.0
    peak = max(abs(s) for s in samples)
    sum_sq = sum(s * s for s in samples)
    rms = (sum_sq / len(samples)) ** 0.5
    return LevelReport(peak_pct=peak / full_scale * 100.0, rms_pct=rms / full_scale * 100.0)


def _print_level_verdict(label: str, report: LevelReport | None) -> None:
    if report is None:
        print(f"    {label}: рівень — не вдалось прочитати (не 16-біт WAV?)")
        return
    print(f"    {label}: peak {report.peak_pct:5.1f}%  RMS {report.rms_pct:5.1f}%", end="  ")
    if report.peak_pct > 98.0:
        print("⚠ КЛІПІНГ — зменш гучність мікрофона і перезапиши")
    elif report.peak_pct < 5.0:
        print("⚠ ДУЖЕ ТИХО — говори ближче до мікрофона / підніми гучність")
    elif report.rms_pct < 1.0:
        print("⚠ низький RMS — можлива тиша/шум замість голосу, перевір файл")
    else:
        print("✓ ОК")


def _start_tracks(mic_target: str, sink_target: str, out_dir: Path) -> list[Track]:
    out_dir.mkdir(parents=True, exist_ok=True)
    mic_path = out_dir / "mic.wav"
    sys_path = out_dir / "system.wav"
    return [
        Track("МІКРОФОН", mic_path, _spawn_mic(mic_target, mic_path)),
        Track("СИСТЕМА ", sys_path, _spawn_system(sink_target, sys_path)),
    ]


def _stop_tracks(tracks: list[Track]) -> None:
    for track in tracks:
        if track.proc.poll() is None:
            track.proc.terminate()
    for track in tracks:
        try:
            track.proc.wait(timeout=5)
        except subprocess.TimeoutExpired:
            track.proc.kill()
            track.proc.wait()


def _record(mic_target: str, sink_target: str, seconds: int | None) -> int:
    out_dir = REC_ROOT / dt.datetime.now().strftime("%Y%m%d_%H%M%S")
    tracks = _start_tracks(mic_target, sink_target, out_dir)

    print("\n  ● ЗАПИС ІДЕ")
    print(f"    мікрофон → {tracks[0].path}")
    print(f"    система  → {tracks[1].path}")
    print("    (для голосового клонування: 15-30с, тихе приміщення, розмовний темп,")
    print("     без музики й луни, рівна гучність без крику/шепоту)")

    early_exit = False
    try:
        if seconds is not None:
            print(f"\n  (авто-стоп через {seconds} c)")
            time.sleep(seconds)
        else:
            input("\n  ↵ Натисни ENTER, щоб зупинити запис...")
    except KeyboardInterrupt:
        early_exit = True

    _stop_tracks(tracks)

    print("\n  ■ ЗУПИНЕНО" + (" (Ctrl+C)" if early_exit else ""))
    for track in tracks:
        dur = _wav_duration(track.path)
        size_mb = track.path.stat().st_size / 1e6 if track.path.exists() else 0.0
        print(f"    {track.label} : {dur:6.1f} c  {size_mb:6.1f} MB  {track.path}")
        _print_level_verdict(track.label, _analyze_level(track.path))
    print(f"\n  Папка запису: {out_dir}\n")

    if seconds is None:
        try:
            input("  ↵ ENTER, щоб закрити...")
        except (KeyboardInterrupt, EOFError):
            pass
    return 0


# --------------------------------------------------------------------------- #
# CLI                                                                          #
# --------------------------------------------------------------------------- #
def _parse_args(argv: list[str]) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        prog="dictaphone",
        description="Двоканальний диктофон: мікрофон і системний звук окремо.",
    )
    parser.add_argument("--list", action="store_true", help="показати аудіопристрої й вийти")
    parser.add_argument("--mic", default=None, help="перевизначити node.name мікрофона")
    parser.add_argument("--sink", default=None, help="перевизначити node.name sink'а (система)")
    parser.add_argument("--seconds", type=int, default=None, help="записати рівно N секунд і зупинитись")
    return parser.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    _assert_types_clean()
    args = _parse_args(sys.argv[1:] if argv is None else argv)

    do_list: bool = bool(args.list)
    if do_list:
        list_devices()
        return 0

    mic_override: str | None = args.mic
    sink_override: str | None = args.sink
    seconds: int | None = args.seconds

    try:
        mic_target = mic_override if mic_override is not None else _wpctl_node_name("@DEFAULT_AUDIO_SOURCE@")
        sink_target = sink_override if sink_override is not None else _wpctl_node_name("@DEFAULT_AUDIO_SINK@")
    except RuntimeError as exc:
        print(f"ПОМИЛКА: {exc}", file=sys.stderr)
        print("Підказка: запусти з --list, щоб побачити пристрої.", file=sys.stderr)
        return 1

    print(f"  мікрофон node : {mic_target}")
    print(f"  система  node : {sink_target}")
    return _record(mic_target, sink_target, seconds)


if __name__ == "__main__":
    sys.exit(main())
