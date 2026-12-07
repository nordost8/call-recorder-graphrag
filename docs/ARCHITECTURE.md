# Architecture

Dictaphone is one Python package. `dictaphone up` starts the HTTP server and a local capture agent in the same process. `dictaphone server` and `dictaphone agent` split those roles across machines. The agent talks only to the REST API.

```mermaid
flowchart LR
  subgraph pc [Agent machine]
    mic[Microphone]
    sys[System output]
    cap[Capture backend]
    agent[Agent]
    mic --> cap
    sys --> cap
    cap --> agent
  end

  subgraph box [Server]
    api[FastAPI /api/v1]
    panel[Web panel]
    store[Session folders plus SQLite FTS]
    worker[Transcription worker]
    hooks[Webhooks]
    summary[Summary provider]
    api --> store
    api --> worker
    worker --> store
    worker --> hooks
    worker --> summary
    panel --> api
  end

  agent -->|register, long-poll, levels, upload| api
  mcp[MCP stdio] -->|bearer token| api
  browser[Browser] --> panel
```

## Processes

- **Capture** (`capture/`). `CaptureBackend` lists devices and writes two WAV files. Linux uses PipeWire (`pw-record`, default nodes from `wpctl`). Windows uses WASAPI loopback through PyAudioWPatch; that path is import-safe on Linux and is untested on real Windows. macOS raises `NotImplementedError`. Tests use `fake`.
- **Agent** (`agent/`). Registers, long-polls `/api/v1/agents/{id}/commands`, posts levels, and uploads the folder. In `dictaphone up` the agent is local: it indexes the folder in-process and does not multipart-upload to itself. A remote agent retries from an on-disk outbox.
- **Server** (`server/`). FastAPI app factory. Bearer auth is decided by the bind address, not the Host header. Static files in `server/static/` are mounted at `/` with no build step. SSE subscribers sit on an in-process bus.
- **Store** (`core/store.py`). One SQLite file in the state directory. Session audio stays in `data_dir/<id>/`. FTS5 indexes segment text. Import reads a folder and writes only the index.
- **Worker** (`transcribe/worker.py`). One thread. It loads faster-whisper lazily, reports progress 0..1, and can be cancelled between segments. `FakeEngine` replaces it in tests and with `--engine fake`.
- **Dialogue** (`core/dialogue.py`). Orders segments by start time and merges same-speaker turns separated by less than `merge_gap_s`.
- **Webhooks** (`core/webhooks.py`). A background thread started with the app. HMAC-SHA256 when a secret is set. Three attempts.
- **Summary** (`summary.py`). After `transcript.ready`, if the provider is not `off`. Ollama or Anthropic. Failures are logged and the transcript job stays done.
- **MCP** (`mcp/server.py`). Official `mcp` SDK, stdio. Tools call the REST API with `httpx`.

## Data

```
<data_dir>/<YYYYMMDD_HHMMSS>/
  mic.wav or mic.opus
  system.wav or system.opus
  meta.json
  transcript.json
  summary.md          optional
<state_dir>/
  index.sqlite
  spool/              remote upload queue
  outbox/
  mix cache
```

`DELETE` moves a folder into `data_dir/.trash` only when the folder is inside `data_dir`.

## Web panel

Hash routes: `#/record`, `#/library`, `#/session/<id>`, `#/settings`. Modules are plain ES modules (`app.js`, `record.js`, `library.js`, `session.js`, `settings.js`) plus `api.js`, `events.js`, and `i18n.js`. No bundler and no CDN. Strings exist in Ukrainian and English. `prefers-color-scheme` selects the palette. Job rows come from `GET /jobs` and the `job` SSE event. Level meters use the `levels` event.

## Request path for one call

```mermaid
sequenceDiagram
  participant Panel
  participant API
  participant Agent
  participant Worker
  Panel->>API: POST /record/start
  API->>Agent: command start on the long-poll
  Agent->>API: POST /agents/{id}/levels
  API-->>Panel: SSE levels
  Agent->>API: upload or local index
  API->>Worker: job if auto-transcribe
  Worker-->>Panel: SSE job progress
  Worker->>API: transcript.ready
  API-->>Panel: SSE transcript.ready
```
