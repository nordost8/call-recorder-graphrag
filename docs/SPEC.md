# Dictaphone v1 — specification

Status: design approved by the owner (2026-12-07): "do it well and convenient, your call".
This file is the source of truth for the v1 rewrite. v0 (`dictaphone.py`, single-file PipeWire
recorder) is the first commit and must keep working behaviour-wise (two separate tracks).

## 1. Product in one paragraph

A **two-track call/meeting recorder with local, configurable transcription and a web panel**.
It records your microphone and the system audio (the other side of a call) as **separate tracks**,
transcribes each track with its own language on your GPU (faster-whisper), and merges them into a
**dialogue** ("Me / Them") without any diarization model. Everything is behind a **REST API**, so the
parts can be split: the **agent** (records, lives on your machine) and the **server** (storage,
transcription, web panel, API — runs locally or on a server/cloud box with a GPU).

## 2. Market position (why these features)

Similar OSS: Meetily (Tauri app, Win/macOS, Linux from source), VoiceFlow (Win+Linux, dictation +
meetings), meetingrec (Linux/PipeWire, FLAC two tracks, German-first + Claude summaries),
meeting-recorder (Linux, faster-whisper + Ollama), oat (terminal, Groq API, MCP server),
meeting-transcribe (dual-track, CPU). Our differentiators, all cheap:
1. **Per-track language** (e.g. me=uk, them=ru/auto) — mixed-language calls are the norm for the owner.
2. **Dialogue merge from two tracks** — speaker separation for free, no pyannote/HF token.
3. **Split architecture + documented REST API + webhooks** — integrations and "server in the cloud,
   recorder at home" out of the box.
4. **Web panel**: record button with live levels, waveform player synced to the transcript
   (click a line → seek), full-text search over all calls, settings page.
5. **GPU by default, configurable model** (tiny … large-v3, large-v3-turbo; device/compute/beam/VAD).
6. **MCP server** so Claude Code / other agents can search and read your calls.
7. **Opus compression** of finished recordings (WAV ~2 GB → ~100 MB), keeping WAV optional.
8. **Optional summary** (Ollama local or Anthropic API) — off by default.

## 3. Architecture

```
            ┌──────────── agent (your PC) ────────────┐        ┌──────────── server (local or remote) ───────────┐
 mic  ──►   │ capture backend: pipewire | wasapi |    │  HTTP  │ REST API /api/v1  (FastAPI, OpenAPI at /docs)   │
 system ──► │ (macos: roadmap)  → session dir (wav)   │ ─────► │ storage: sessions dir + SQLite (meta + FTS5)    │
            │ command channel (long-poll) ◄────────── │ ◄───── │ job queue → transcription worker (faster-whisper)│
            │ upload with retry, offline queue        │        │ dialogue merge, export, compress, webhooks      │
            └──────────────────────────────────────────┘        │ web panel (static SPA, no build step)           │
                                                                └──────────────────────────────────────────────────┘
 `dictaphone up` = server + local agent in one process (default for a single PC).
```

### Packages (src layout, `src/dictaphone/`)
- `core/` — `config.py` (TOML at `~/.config/dictaphone/config.toml`, dataclasses, env overrides
  `DICTAPHONE_*`), `models.py` (Session, Track, Segment, Transcript, Job …), `store.py` (sessions on disk
  + SQLite index with FTS5 over segment text; importer for existing v0 folders), `dialogue.py`
  (merge per-track segments into ordered dialogue turns; merge consecutive same-speaker segments
  separated by < N s; overlap-aware ordering), `export.py` (txt, md, srt, vtt, json; dialogue and per-track),
  `audio.py` (wav info, peaks for waveform, levels peak/RMS — reuse v0 logic, ffmpeg helpers: opus encode,
  mixed preview for playback), `webhooks.py`.
- `capture/` — `base.py` (Protocol `CaptureBackend`: `list_devices()`, `defaults()`,
  `start(session_dir, mic, system) -> RunningCapture`, `RunningCapture.levels()`, `.stop()`),
  `pipewire.py` (v0 logic: `pw-record`, `wpctl inspect` for default nodes, `stream.capture.sink=true`),
  `wasapi.py` (Windows, `PyAudioWPatch` loopback + mic, writes two WAVs; **UNTESTED** banner in code
  and docs), `macos.py` (raises a clear NotImplementedError pointing to the macOS roadmap).
  `get_backend()` picks by platform, overridable in config.
- `transcribe/` — `engine.py` (faster-whisper wrapper: lazy model load + cache, device auto
  (cuda if available else cpu), compute_type auto (float16 on cuda, int8 on cpu), language per track,
  beam size, VAD filter + params, word timestamps optional, initial prompt optional; CUDA libs from
  `nvidia-cublas-cu12`/`nvidia-cudnn-cu12` wheels must be found: preload them via ctypes /
  LD_LIBRARY_PATH helper), `worker.py` (single worker thread consuming the job queue; progress
  reporting 0..1; cancellation), `fake.py` (deterministic fake engine for tests and `--engine fake`).
- `server/` — `app.py` (FastAPI app factory), `api.py` (routes), `auth.py` (bearer token; required
  when bound to a non-loopback address; token auto-generated into config on first remote bind),
  `events.py` (SSE stream `/api/v1/events`: levels, job progress, session changes), `static/` (SPA).
- `agent/` — `agent.py` (runs a capture backend; registers with the server; long-polls
  `/api/v1/agents/{id}/commands` for start/stop; posts levels; after stop uploads both tracks
  (multipart, retry with backoff, resumable is nice-to-have) unless the server is in-process),
  `queue.py` (offline upload queue on disk).
- `mcp/` — `server.py`: MCP stdio server (official `mcp` SDK) with tools `list_sessions`,
  `search_transcripts(query)`, `get_transcript(session_id, format)`, `get_summary`; talks to the REST API.
- `summary.py` — optional: Ollama (`http://localhost:11434`) or Anthropic API via env key; prompt
  template in config; result stored next to the transcript. Off by default.
- `cli.py` — `dictaphone up` (server+agent, opens browser), `server`, `agent --server URL --token T`,
  `record [--seconds N]` (terminal mode like v0, ENTER stops), `transcribe <session|--all-pending>`,
  `list`, `show <id>`, `export <id> --format md|txt|srt|vtt|json`, `compress [--older-than 7d]`,
  `import` (index existing folders), `devices`, `doctor` (ffmpeg, pw-record, GPU/CUDA libs,
  model cache, disk space), `mcp`, `config path|show|set key value`.

### Storage layout (compatible with v0)
`<data_dir>/<YYYYMMDD_HHMMSS>/` with `mic.wav`, `system.wav` (or `.opus` after compression),
`meta.json` (title, started_at, duration, devices, agent, languages, tags, notes),
`transcript.json` (per-track segments + dialogue), optional `summary.md`.
Default `data_dir` = `~/Recordings/dictaphone` (the owner's existing 15 sessions must be imported
read-only — never modify or delete existing WAVs during import).

### REST API v1 (all JSON; OpenAPI at `/docs`)
- `GET /api/v1/health`, `GET /api/v1/info` (version, engine, device, models available)
- Sessions: `GET /sessions?q=&limit=&offset=`, `GET /sessions/{id}`, `PATCH /sessions/{id}`
  (title, tags, notes, languages), `DELETE /sessions/{id}` (moves to `.trash/`),
  `POST /sessions` (multipart upload of mic/system files + meta — used by remote agents and integrations)
- Audio: `GET /sessions/{id}/audio/{track|mix}` (Range requests), `GET /sessions/{id}/peaks?track=`
- Transcripts: `POST /sessions/{id}/transcribe` (options override), `GET /sessions/{id}/transcript`,
  `GET /sessions/{id}/export?format=`
- Search: `GET /search?q=` (FTS5, returns session + segment + timestamp + snippet)
- Jobs: `GET /jobs`, `GET /jobs/{id}`, `DELETE /jobs/{id}` (cancel)
- Recording control: `GET /agents`, `POST /agents/register`, `GET /agents/{id}/commands` (long-poll),
  `POST /agents/{id}/levels`, `POST /record/start` (`agent_id` optional → default agent),
  `POST /record/stop`, `GET /record/status`
- Settings: `GET/PUT /settings` (transcription model, device, compute, beam, vad, languages per
  track, auto_transcribe, auto_compress, webhooks, summary provider)
- Events: `GET /events` (SSE)
- Webhooks: POST JSON to configured URLs on `session.created`, `recording.finished`,
  `transcript.ready`, `summary.ready` (HMAC-SHA256 signature header if a secret is set).

### Web panel (static SPA in `server/static/`, vanilla JS + CSS, no build, no CDN)
Pages: **Record** (big button, timer, two live level meters, agent selector, title field),
**Library** (list with date, duration, title, status chips: recorded/transcribing/ready/compressed;
search box with highlighted snippets), **Session** (waveform from server peaks on <canvas>,
play/pause, speed, click-to-seek, transcript as dialogue with timestamps — active line follows
playback, click a line to seek; edit title/notes/tags; buttons transcribe again / export / compress /
delete), **Settings** (model, device, compute type, beam, VAD, language per track with autodetect,
auto-transcribe, auto-compress, webhooks, summary). Ukrainian + English UI strings (i18n dict,
language switch), dark/light via `prefers-color-scheme`. Keyboard: space play/pause, ←/→ 5 s.

## 4. Non-functional
- Python ≥ 3.11. `mypy --strict` clean (keep the owner's strict typing culture; the v0 runtime
  self-check becomes the `dictaphone doctor --typecheck` dev option + CI, not a startup cost).
- `ruff` clean. `pytest` suite with the fake engine; GPU/real-model tests marked `integration`
  and skipped by default.
- Server binds `127.0.0.1` by default. Non-loopback bind requires a token (auto-generated, printed once).
- No telemetry. No network calls except: model download from Hugging Face (on first use), optional
  webhooks/summary/remote agent upload.
- Extras: `[gpu]` (faster-whisper + nvidia-cublas-cu12 + nvidia-cudnn-cu12), `[cpu]` (faster-whisper),
  `[mcp]`, `[windows]` (PyAudioWPatch), `[dev]`.
- Docker: `Dockerfile` (server only, CPU) + `docker-compose.yml` with an optional NVIDIA GPU profile —
  for "server in the cloud".
- Desktop entry + icon (existing `dictaphone.svg`), systemd user unit for `dictaphone up` (optional).

## 5. Platform matrix (README must state it honestly)
| Part | Linux (PipeWire) | Windows | macOS |
|---|---|---|---|
| Server / web panel / API | ✅ tested | should work (pure Python) — untested | should work — untested |
| Agent (capture) | ✅ tested | ⚠️ implemented (WASAPI loopback), **untested** | 🗺 roadmap: the author already has a working macOS capture system and commits to porting it if the project gets traction |
