# Dictaphone

![Recording, with a timer and live meters for both tracks](docs/screenshots/record.png)

Dictaphone records a call as two files: your microphone, and everything playing through the speakers. Each track is transcribed in its own language, then merged into a dialogue ("Me" / "Them") without a diarization model. A web panel plays the mix, follows the transcript, and searches past calls. The same process can run on one computer, or split into a capture agent at home and a server on a machine with a GPU.

Audio stays in a directory you choose. There is no account and no telemetry.

## Features

- Two tracks, written as separate WAV files, then optionally compressed to Opus with the WAV kept or removed.
- Local transcription with faster-whisper. Model, device, compute type, beam size, and VAD are settings.
- A language per track, so one side can be Ukrainian and the other left on auto-detect.
- A forgotten recording stops by itself after 15 minutes of silence on both tracks (`audio.auto_stop_silence_min`, 0 turns it off).
- Speaker-bleed removal for calls without headphones. When the microphone only hears the other side through the speakers, those lines are dropped from "Me" instead of showing the conversation twice. Detection is acoustic (the system track is much louder and the loudness envelopes move together), so your own words said over the other person are kept. On by default; `dialogue.drop_mic_bleed`.
- Dialogue merge from the two tracks. Consecutive lines from the same speaker join when the gap is under the configured threshold (default 0.8 s).
- Web panel: record, library with highlighted search snippets, session player, settings. Ukrainian and English. Light and dark follow the system theme.
- REST API with OpenAPI at `/docs`, server-sent events for levels and job progress, and webhooks.
- Optional summaries through Ollama or Anthropic. Off unless you turn a provider on.
- MCP server so Claude Code can list sessions, search, and read a transcript or a summary.
- `dictaphone up` runs the server and a local agent together. `dictaphone server` and `dictaphone agent` run them apart.

![Library search with a highlighted snippet](docs/screenshots/library.png)

![Session page: waveform, dialogue, and notes](docs/screenshots/session.png)

![Settings for transcription, webhooks, and summaries](docs/screenshots/settings.png)

The screenshots above come from the automated UI test. The audio is a generated tone and the transcript is seeded text, not a real conversation.

## Quickstart

Python 3.11 or newer. ffmpeg is required for Opus, peaks, and the mixed preview.

GPU machine (NVIDIA wheels for CUDA libraries):

```bash
uv tool install 'dictaphone[gpu]'
# or: pipx install 'dictaphone[gpu]'
dictaphone up
```

CPU only:

```bash
uv tool install 'dictaphone[cpu]'
dictaphone up
```

`dictaphone up` listens on `127.0.0.1:8765` and opens the panel. The first transcription downloads the configured Whisper model (default `small`) from Hugging Face into the Hugging Face cache.

Useful commands:

```bash
dictaphone record              # terminal recorder; ENTER stops
dictaphone devices
dictaphone list
dictaphone transcribe <id>
dictaphone export <id> --format md
dictaphone compress <id>
dictaphone doctor              # ffmpeg, PipeWire, disk, CUDA; WASAPI untested note
dictaphone doctor --typecheck
dictaphone install-desktop     # writes a .desktop entry for this install
```

`dictaphone install-desktop` writes `$XDG_DATA_HOME/applications/dictaphone.desktop` (default `~/.local/share/applications`) with `Exec` set to the `dictaphone` binary plus `up`. It also copies `dictaphone.svg` into the hicolor icon theme. A user unit for the same command is in `deploy/dictaphone.service`.

```bash
mkdir -p ~/.config/systemd/user
cp deploy/dictaphone.service ~/.config/systemd/user/
systemctl --user daemon-reload
systemctl --user enable --now dictaphone.service
```

Change `ExecStart` if the binary is not `~/.local/bin/dictaphone`.

## Split mode

Run the server on the GPU box and the agent on the computer that is in the call.

On the server, keep the process on loopback, require the token, and put TLS in front of it:

```bash
dictaphone config set auth token
dictaphone server --host 127.0.0.1 --port 8765
```

The first start prints a generated token once and saves it in `config.toml`. A reverse proxy (Caddy, nginx) terminates HTTPS and forwards to `127.0.0.1:8765`.

Access control is the `auth` setting:

| `auth` | Token required |
| --- | --- |
| `auto` (default) | only when the bind address is not `127.0.0.1`, `::1`, or `localhost` |
| `token` | always; use this behind a reverse proxy |
| `off` | never; only for a loopback bind on a single-user machine |

Programs send `Authorization: Bearer <token>`. In a browser, open the server URL: you get a sign-in page that takes the token once and sets an HttpOnly, `SameSite=Strict` cookie (an HMAC of the token, not the token itself) for 30 days, so the panel, the audio player, and live events work. Changing the token signs every browser out. Ten wrong tokens from one address within 10 minutes are refused with 429.

On the laptop:

```bash
dictaphone agent --server https://gpu.example --token T
```

The agent long-polls for start/stop, posts level meters, and uploads both tracks when the take ends. A failed upload is queued under the state directory and retried. The server transcribes, merges the dialogue, and can fire webhooks.

Windows agent install (WASAPI loopback is implemented and **UNTESTED on real Windows**):

```powershell
powershell -ExecutionPolicy Bypass -File scripts\install-agent-windows.ps1
.\.venv\Scripts\dictaphone.exe agent --server URL --token T
```

## API

Interactive reference: [http://127.0.0.1:8765/docs](http://127.0.0.1:8765/docs) while the server is running. Curl examples are in [docs/API.md](docs/API.md).

| Method | Path | Role |
|---|---|---|
| GET | `/api/v1/health`, `/api/v1/info` | liveness, version, model catalogue |
| GET | `/api/v1/sessions?q=` | library; `q` matches title, notes, tags, and transcript text |
| POST | `/api/v1/sessions` | multipart upload of `mic` and `system` |
| GET | `/api/v1/sessions/{id}/audio/{mic\|system\|mix}` | audio, including range requests |
| GET | `/api/v1/sessions/{id}/peaks?track=` | waveform peaks |
| POST | `/api/v1/sessions/{id}/transcribe` | enqueue a job |
| GET | `/api/v1/sessions/{id}/export?format=` | `txt`, `md`, `srt`, `vtt`, `json` |
| GET | `/api/v1/search?q=` | FTS snippets, with `[match]` markers |
| GET | `/api/v1/events` | server-sent events |
| POST | `/api/v1/record/start`, `/record/stop` | ask the agent to record |
| GET, PUT | `/api/v1/settings` | transcription, audio, dialogue, webhooks, summary |

## Webhooks

Configure URLs in the panel or in `config.toml`. Dictaphone POSTs JSON when a session is created, a recording finishes, a transcript is ready, or a summary is ready. The body is `{"event": "...", ...}` with sorted keys.

When `webhooks.secret` is set, the request carries `X-Dictaphone-Signature: sha256=<hex>` (HMAC-SHA256 of the raw body) and `X-Dictaphone-Event`. Network errors, HTTP 408, HTTP 429, and HTTP 5xx are retried up to three times. Other 4xx responses are not retried.

## MCP

Install the extra, then point Claude Code at the stdio server. The tools call the REST API.

```bash
uv tool install 'dictaphone[gpu,mcp]'
```

`~/.claude.json` or the project `.mcp.json`:

```json
{
  "mcpServers": {
    "dictaphone": {
      "command": "dictaphone",
      "args": ["mcp", "--server", "http://127.0.0.1:8765", "--token", ""]
    }
  }
}
```

Omit `--token` when the server is on loopback. Tools: `list_sessions`, `search_transcripts`, `get_transcript` (`json`, `txt`, `md`, `srt`, `vtt`), `get_summary`.

## Configuration

The file is `$XDG_CONFIG_HOME/dictaphone/config.toml` (default `~/.config/dictaphone/config.toml`). `dictaphone config path`, `dictaphone config show`, and `dictaphone config set key value` read and write it. Environment variables override the file. CLI flags override the environment.

| Key | Default | Environment |
|---|---|---|
| `data_dir` | `~/Recordings/dictaphone` | `DICTAPHONE_DATA_DIR` |
| `state_dir` | `$XDG_DATA_HOME/dictaphone` | `DICTAPHONE_STATE_DIR` |
| `host` | `127.0.0.1` | `DICTAPHONE_HOST` |
| `port` | `8765` | `DICTAPHONE_PORT` |
| `token` | empty | `DICTAPHONE_TOKEN` |
| `backend` | `auto` | `DICTAPHONE_BACKEND` |
| `open_browser` | true | `DICTAPHONE_OPEN_BROWSER` |
| `agent_server_url` | `http://127.0.0.1:8765` | `DICTAPHONE_SERVER_URL` |
| `transcription.model` | `auto` | `DICTAPHONE_MODEL` |
| `transcription.device` | `auto` | `DICTAPHONE_DEVICE` |
| `transcription.compute_type` | `auto` | `DICTAPHONE_COMPUTE_TYPE` |
| `transcription.beam_size` | `5` | `DICTAPHONE_BEAM_SIZE` |
| `transcription.vad_filter` | true | `DICTAPHONE_VAD` |
| `transcription.vad_min_silence_ms` | `500` | `DICTAPHONE_VAD_MIN_SILENCE_MS` |
| `transcription.word_timestamps` | false | `DICTAPHONE_WORD_TIMESTAMPS` |
| `transcription.initial_prompt` | empty | `DICTAPHONE_INITIAL_PROMPT` |
| `transcription.language_mic` | `uk` | `DICTAPHONE_LANGUAGE_MIC` |
| `transcription.language_system` | `auto` | `DICTAPHONE_LANGUAGE_SYSTEM` |
| `transcription.auto_transcribe` | false | `DICTAPHONE_AUTO_TRANSCRIBE` |
| `audio.auto_compress` | false | `DICTAPHONE_AUTO_COMPRESS` |
| `audio.keep_wav` | true | `DICTAPHONE_KEEP_WAV` |
| `audio.opus_bitrate` | `32k` | `DICTAPHONE_OPUS_BITRATE` |
| `audio.auto_stop_silence_min` | `15` | `DICTAPHONE_AUTO_STOP_SILENCE_MIN` |
| `auth` | `auto` | `DICTAPHONE_AUTH` |
| `dialogue.merge_gap_s` | `0.8` | `DICTAPHONE_MERGE_GAP_S` |
| `dialogue.drop_mic_bleed` | `true` | `DICTAPHONE_DROP_MIC_BLEED` |
| `webhooks.urls` | empty | `DICTAPHONE_WEBHOOK_URLS` (comma-separated) |
| `webhooks.secret` | empty | `DICTAPHONE_WEBHOOK_SECRET` |
| `summary.provider` | `off` | `DICTAPHONE_SUMMARY_PROVIDER` |
| `summary.model` | empty (provider default) | `DICTAPHONE_SUMMARY_MODEL` |
| `summary.prompt` | built-in, `{transcript}` | `DICTAPHONE_SUMMARY_PROMPT` |

Models: `auto` (default: `large-v3-turbo` on CUDA, `small` on CPU), `tiny`, `tiny.en`, `base`, `base.en`, `small`, `small.en`, `medium`, `medium.en`, `large-v1`, `large-v2`, `large-v3`, `large-v3-turbo`. Device is `auto`, `cpu`, or `cuda`. Compute type is `auto`, `int8`, `int8_float16`, `float16`, or `float32`. Summary providers are `off`, `ollama` (default model `llama3.2`, host `OLLAMA_HOST` or `http://127.0.0.1:11434`), and `anthropic` (default model `claude-haiku-5-5`, key `ANTHROPIC_API_KEY`).

A dotted override also works: `DICTAPHONE__transcription__beam_size=3`.

Each session is a folder `<data_dir>/<YYYYMMDD_HHMMSS>/` with `mic.wav`, `system.wav` (or `.opus`), `meta.json`, `transcript.json`, and an optional `summary.md`. The SQLite index, including FTS5, lives in the state directory, not beside the audio. `dictaphone import` indexes an existing tree and does not rewrite it.

## Docker

The image is the server only, CPU, running as uid 10001. ffmpeg is included. Capture is not: run `dictaphone agent` on the machine with the microphone.

```bash
docker compose up -d
curl -H "Authorization: Bearer $DICTAPHONE_TOKEN" http://127.0.0.1:8765/api/v1/health
```

Set `DICTAPHONE_TOKEN` in the environment. If it is empty, the first start generates a token into `/data/config.toml` and prints it in the container logs. The healthcheck reads the environment variable or that file.

The `gpu` profile rebuilds with `dictaphone[gpu]` and the NVIDIA runtime. It publishes the same port, so run it instead of the CPU service:

```bash
DICTAPHONE_TOKEN=... docker compose --profile gpu up -d --scale server=0 gpu
```

A named volume inherits ownership from `/data` in the image. A bind mount must be writable by uid 10001.

## Platform matrix

| Part | Linux (PipeWire) | Windows | macOS |
|---|---|---|---|
| Server, web panel, API, transcription | ✅ tested | should work (pure Python) — untested | should work — untested |
| Capture agent | ✅ tested | ⚠️ WASAPI loopback implemented, **UNTESTED on real Windows** | 🗺 roadmap |

`dictaphone doctor` prints the WASAPI line on every platform: implemented, untested on real Windows. On Windows it also reports whether `PyAudioWPatch` imports. macOS capture raises `NotImplementedError` and points here.

## macOS roadmap

The author already has a working capture system for macOS and commits to adding it to this project if it gets traction. The server, the panel, transcription, and the API do not depend on that backend. `dictaphone server` on macOS is the same Python process as on Linux; it has not been tested there.

## Comparison

Open-source tools that record both sides of a call, as each project describes itself on its GitHub page (checked December 2026). This is not a benchmark, and "—" means the project page did not say.

| Project | Platforms | Capture | Transcription | Extras |
|---|---|---|---|---|
| **Dictaphone** | Linux (tested); Windows agent untested; macOS on the roadmap | mic and system as two WAV files | local faster-whisper, one language per track, bleed removal | web panel, REST API, SSE, webhooks, MCP, split server/agent |
| [Meetily](https://github.com/Zackriya-Solutions/meetily) | Windows, macOS, Linux | desktop app, no meeting bot | on-device Whisper or Parakeet, speaker diarization | meeting notes |
| [VoiceFlow](https://github.com/infiniV/VoiceFlow) | Windows, Linux | hotkey dictation and long meetings with system audio | Whisper | bring-your-own-LLM summaries |
| [oat](https://github.com/matheuscamposmt/oat) | Linux | terminal, mic and system as two streams | Groq Whisper API (cloud) | MCP server for Claude Code |
| [meeting-recorder](https://github.com/mhueni-conteo/meeting-recorder) | Linux (PulseAudio or PipeWire) | mic and system as two FLAC files | faster-whisper, one speaker-labelled transcript | — |
| [meetingrec](https://github.com/gandolphm/meetingrec) | macOS | two tracks (mic.wav, system.wav) | — | Claude Code turns recordings into Obsidian notes |

What Dictaphone adds to that set: the recorder and the transcription server can run on different machines, the panel works from a phone, and everything is reachable over a documented HTTP API.

## Privacy

Dictaphone does not send telemetry. Recordings stay under `data_dir`. The index stays under `state_dir`. The process uses the network to download a Whisper model from Hugging Face the first time that model is needed, to POST webhooks you listed, to call Ollama or Anthropic when a summary provider is not `off`, and to upload audio when an agent is aimed at a remote server. The panel is static files served by that same process.

## Development

See [CONTRIBUTING.md](CONTRIBUTING.md), [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md), and [docs/SPEC.md](docs/SPEC.md). License: [MIT](LICENSE), Copyright (c) 2026 Nordost.
