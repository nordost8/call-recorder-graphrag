# Contributing

Python 3.11 or newer. ffmpeg is used by the audio helpers and some tests.

```bash
uv venv .venv --python 3.12
uv pip install -e '.[dev]'
.venv/bin/ruff check
.venv/bin/ruff format --check
.venv/bin/mypy --strict src
.venv/bin/pytest -q
```

`pytest` skips tests marked `integration` (real GPU / real Whisper). UI tests are marked `ui`. They run when Playwright is installed and Chromium is available (`python -m playwright install chromium`), and they skip otherwise. Set `DICTAPHONE_SCREENSHOTS=1` to refresh `docs/screenshots/` from the panel test. Those shots must stay synthetic: the test generates tones and writes a short transcript. Do not commit WAV, Opus, model files, or screenshots of a real recording.

Tests point `HOME`, `XDG_CONFIG_HOME`, `XDG_DATA_HOME`, and the Dictaphone directories at a temporary folder. Do not point a test or a tool at `/home/nordost/Recordings`. That tree is read-only; `dictaphone import` may index it and must not rewrite it.

`mypy --strict` applies to `src`. Ruff line length is 100. RUF001–RUF003 are ignored because the terminal recorder keeps Ukrainian strings whose letters look like Latin.

The Windows capture backend (`src/dictaphone/capture/wasapi.py`) must stay importable on Linux. Device selection and WAV writing have unit tests with fakes. Anything that opens PyAudioWPatch is untested on real Windows; keep that note in the module docstring, the README, and `dictaphone doctor`. macOS capture stays a `NotImplementedError` until the roadmap work lands.

Commit messages should describe the change in plain language. Do not add an AI attribution or a `Co-Authored-By` trailer.
