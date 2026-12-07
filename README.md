# Dictaphone

Two-track recorder. The microphone and the system monitor are written as separate files so each voice can be transcribed on its own.

```
~/Recordings/dictaphone/<YYYYMMDD_HHMMSS>/{mic,system}.wav
```

The index (SQLite + FTS5) lives in `$XDG_DATA_HOME/dictaphone`, not next to the audio. Importing an existing folder only reads it.

## Commands

```bash
uv venv .venv --python 3.12
uv pip install -e '.[dev,gpu]'   # or .[cpu] without the NVIDIA wheels

dictaphone record                 # ENTER stops; same level verdicts as v0
dictaphone record --seconds 600
dictaphone devices
dictaphone up                     # API + local agent on 127.0.0.1:8765
dictaphone transcribe <id>
dictaphone import [path]
dictaphone doctor                 # ffmpeg, PipeWire, GPU; --typecheck runs mypy
```

`dictaphone --help` lists `server`, `agent`, `list`, `show`, `export`, `compress`, and `config`. The web panel, MCP server, summaries, webhooks delivery, Windows capture, and Docker are not in this build. See `docs/SPEC.md` and `docs/DECISIONS.md`.

A non-loopback bind requires a bearer token. The first such start generates one and prints it once.

## Platform

| Part | Linux (PipeWire) | Windows | macOS |
|---|---|---|---|
| Server, API, transcription | tested here | should work, untested | should work, untested |
| Capture agent | tested (PipeWire) | WASAPI stub, untested, not finished | not implemented |

## Layout

`src/dictaphone/` holds `core`, `capture`, `transcribe`, `server`, `agent`, and `cli`. Tests use a fake capture backend and a fake transcription engine. GPU tests are marked `integration` and are skipped by default.
