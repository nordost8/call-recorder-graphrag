# Changelog

## 1.0.0a1

- Two-track capture on Linux through PipeWire, with separate microphone and system files.
- SQLite index and FTS5 search outside the recordings tree. Import does not modify source folders.
- faster-whisper worker, per-track language, dialogue merge, export (`txt`, `md`, `srt`, `vtt`, `json`), and optional Opus compression.
- REST API, server-sent events, and `dictaphone up` (server plus a local agent).
- Web panel: record, library, session, settings. Ukrainian and English. No build step.
- Webhooks with HMAC-SHA256 and retries. Summaries via Ollama or Anthropic, off by default.
- MCP stdio server (`dictaphone mcp`) using the official SDK, calling the REST API.
- WASAPI capture backend for Windows. It is implemented and untested on real Windows. macOS capture is not implemented.
- Docker image for the server, compose file with a GPU profile, systemd user unit, and `dictaphone install-desktop`.
