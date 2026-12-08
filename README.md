# Call Recorder with GraphRAG

**One-click call recorder for Linux: it starts recording both sides of the call the moment you launch it, transcribes locally with Whisper, and builds a knowledge graph of the people, projects, and promises in your calls that you can ask questions in plain language.**

![Asking the call history a question; the answer cites the call and the second it came from](docs/screenshots/ask.png)

## The problem

Calls are where decisions, deadlines, and promises are made, and almost none of it is written down. Meeting bots fix that for scheduled video calls, but they join as a visible participant, send the audio to a vendor, and do not cover a phone call through a laptop, a Telegram or WhatsApp call, or a client's own conferencing tool. Desktop recorders capture everything, but leave you with hours of audio, or at best a flat transcript per call. The question you actually have a month later is "what did I promise Olena, and did the date change since?" and that answer is spread across several calls.

## What this repo does

| Step | How |
|---|---|
| **Record** | One click on the launcher starts a take immediately (`dictaphone up --record`). The microphone and the system output are written as two separate WAV files, so "Me" and "Them" are known from the hardware, without a diarization model. A take you forget to stop ends by itself after 15 minutes of silence on both tracks. |
| **Transcribe** | Locally, with faster-whisper: `large-v3-turbo` on an NVIDIA GPU, `small` on CPU. Each track has its own language, so one side can be Ukrainian and the other auto-detected. Lines the microphone only heard through the speakers are dropped, so calls without headphones do not show every sentence twice. |
| **Extract** | An LLM (local through Ollama, or Anthropic) reads each transcript and writes entities (people, organisations, projects, products, places) and facts (statements, decisions, plans, tasks with due dates) into a graph. Every fact keeps the call and the second it was said. |
| **Resolve** | Names the graph already knows are given to the model so it reuses them; "Northwind" and "Northwind Logistics" become one node; a manual merge keeps the old name as an alias, so re-extraction does not split them again. |
| **Ask** | A question is linked to entities in the graph (also across alphabets: "Маркус" finds "Marcus"), expanded to their facts and the other facts of the same calls, plus full-text transcript hits. The LLM answers only from that numbered context, with `[n]` citations that open the call at that second. When two calls disagree, the newer one wins. |
| **Use it elsewhere** | Web panel, REST API with OpenAPI, server-sent events, signed webhooks (`transcript.ready`, `graph.ready`, ...), and an MCP server so Claude Code or another agent can search the calls and ask the graph. |

Everything runs on your machine by default. Audio, transcripts, and the graph stay in directories you choose; there is no account and no telemetry.

![Knowledge graph built from four demo calls](docs/screenshots/graph.png)

![Entity card: every fact about a person, linked to the call and the second](docs/screenshots/entity.png)

## How the GraphRAG part works

```mermaid
flowchart LR
    A[mic.wav + system.wav] --> B[faster-whisper per track]
    B --> C[dialogue: Me / Them with timestamps]
    C --> D[chunks of whole turns]
    D --> E[LLM extraction to JSON<br/>known names in the prompt]
    E --> F[filters: grounded in the chunk,<br/>not a sentence, right script]
    F --> G[(graph.sqlite<br/>entities, aliases, facts,<br/>FTS5)]
    Q[question] --> L[entity linking<br/>FTS, then LLM fallback]
    G --> L
    L --> R[facts of the entities<br/>+ facts of their calls<br/>+ transcript lines]
    R --> S[LLM answer with n citations]
```

- **Storage.** One SQLite file in the state directory: `entities` (unique by a normalised key), `aliases`, `facts` (session, date, second, kind, subject, relation, object, due), `fact_entities`, and FTS5 indexes over names and fact text with diacritics folded. Edges are derived from facts that mention two entities; the edge label is the latest relation. No graph server to run.
- **Incremental.** A transcript digest is stored per call. Re-running the build skips unchanged calls; a new transcript replaces only that call's facts, and entities nobody mentions any more are pruned.
- **Small local models.** Tested with `qwen2.5:7b` on an 8 GB GPU. Its typical failures are handled in code rather than hoped away: names that do not occur in the chunk are dropped, as are sentence-like "entities", output in an unexpected script, duplicate facts, and impossible timestamps (each fact is snapped to the line it shares the most words with).
- **Inflected languages.** Ukrainian and Russian names change their endings ("Олександр", "Олександрові"). Search terms are stemmed and matched as FTS prefixes, so the graph finds the person in any case form.
- **Retrieval, not generation, decides what is true.** The answer prompt contains only numbered facts and transcript lines. A question with no matching context returns "nothing in the recordings matches" instead of an answer the model made up.

```bash
dictaphone graph build            # index every transcribed call that changed
dictaphone graph entities         # people, companies, projects, by number of calls
dictaphone graph show Olena       # one entity: aliases, facts, sources
dictaphone graph tasks            # promises and to-dos, newest first
dictaphone ask "When does the Poznań pilot start and what is the budget?"
# The Poznań pilot starts on December 15 [8]. The budget for the pilot is forty thousand euros [10].
```

With a provider set in **Settings → Summaries**, the graph is updated after every transcription (`summary.graph`, on by default).

## Features

- Two tracks, written as separate WAV files, then optionally compressed to Opus with the WAV kept or removed.
- Local transcription with faster-whisper. Model, device, compute type, beam size, and VAD are settings.
- A language per track, so one side can be Ukrainian and the other left on auto-detect.
- A forgotten recording stops by itself after 15 minutes of silence on both tracks (`audio.auto_stop_silence_min`, 0 turns it off).
- Speaker-bleed removal for calls without headphones. When the microphone only hears the other side through the speakers, those lines are dropped from "Me" instead of showing the conversation twice. Detection is acoustic (the system track is much louder and the loudness envelopes move together), so your own words said over the other person are kept. On by default; `dialogue.drop_mic_bleed`.
- Dialogue merge from the two tracks. Consecutive lines from the same speaker join when the gap is under the configured threshold (default 0.8 s).
- Knowledge graph of the calls with cited answers (see above); entity merge and rename from the API.
- Web panel: record, library with highlighted search snippets, session player with deep links to a second, graph and ask page, settings. Ukrainian and English. Light and dark follow the system theme.
- REST API with OpenAPI at `/docs`, server-sent events for levels and job progress, and webhooks.
- Optional per-call summaries through Ollama or Anthropic. Off unless you turn a provider on.
- MCP server so Claude Code can list sessions, search, read a transcript or a summary, and ask the graph.
- `dictaphone up` runs the server and a local agent together. `dictaphone server` and `dictaphone agent` run them apart, so the recorder can be a laptop and transcription can run on a GPU box.

![Recording, with a timer and live meters for both tracks](docs/screenshots/record.png)

![Library search with highlighted snippets](docs/screenshots/library.png)

![Session page: the deep link from a citation opens the call at that line](docs/screenshots/session.png)

![Settings for transcription, summaries, the graph, and webhooks](docs/screenshots/settings.png)

All screenshots use fictional calls. The audio is a generated tone and the transcripts are seeded text; the graph and the answer were produced by `qwen2.5:7b` through Ollama from those transcripts.

## Quickstart

Python 3.11 or newer. ffmpeg is required for Opus, peaks, and the mixed preview.

GPU machine (NVIDIA wheels for CUDA libraries):

```bash
uv tool install 'dictaphone[gpu] @ git+https://github.com/nordost8/call-recorder-graphrag'
# or: pipx install 'dictaphone[gpu] @ git+https://github.com/nordost8/call-recorder-graphrag'
dictaphone up
```

CPU only:

```bash
uv tool install 'dictaphone[cpu] @ git+https://github.com/nordost8/call-recorder-graphrag'
dictaphone up
```

`dictaphone up` listens on `127.0.0.1:8765` and opens the panel. The first transcription downloads the configured Whisper model (`auto`: `large-v3-turbo` on CUDA, `small` on CPU) from Hugging Face into the Hugging Face cache.

For the graph, point it at an LLM. Local:

```bash
ollama pull qwen2.5:7b
dictaphone config set summary.provider ollama
dictaphone config set summary.model qwen2.5:7b
```

Or `summary.provider anthropic` with `ANTHROPIC_API_KEY` set.

Useful commands:

```bash
dictaphone up --record         # server + local agent, recording starts immediately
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

`dictaphone install-desktop` writes `$XDG_DATA_HOME/applications/dictaphone.desktop` (default `~/.local/share/applications`) with `Exec` set to the `dictaphone` binary plus `up --record`, so the launcher icon is the record button. It also copies `dictaphone.svg` into the hicolor icon theme. A user unit for the same command is in `deploy/dictaphone.service`.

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
| POST | `/api/v1/ask` | answer from the graph and transcripts, with numbered context |
| GET | `/api/v1/graph` | stats and the overview graph (nodes, edges) |
| GET | `/api/v1/graph/entities?q=&kind=` | entity search |
| GET, PATCH | `/api/v1/graph/entities/{id}` | one entity with facts and neighbours; rename |
| POST | `/api/v1/graph/entities/{id}/merge` | merge into another entity, keeping the name as an alias |
| GET | `/api/v1/graph/tasks` | promises and to-dos |
| GET, POST | `/api/v1/sessions/{id}/graph` | facts from one call; rebuild it |

## Webhooks

Configure URLs in the panel or in `config.toml`. Dictaphone POSTs JSON when a session is created, a recording finishes, a transcript is ready, a summary is ready, or a call has been added to the graph (`graph.ready`). The body is `{"event": "...", ...}` with sorted keys.

When `webhooks.secret` is set, the request carries `X-Dictaphone-Signature: sha256=<hex>` (HMAC-SHA256 of the raw body) and `X-Dictaphone-Event`. Network errors, HTTP 408, HTTP 429, and HTTP 5xx are retried up to three times. Other 4xx responses are not retried.

## MCP

Install the extra, then point Claude Code at the stdio server. The tools call the REST API.

```bash
uv tool install 'dictaphone[gpu,mcp] @ git+https://github.com/nordost8/call-recorder-graphrag'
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

Omit `--token` when the server is on loopback. Tools: `list_sessions`, `search_transcripts`, `get_transcript` (`json`, `txt`, `md`, `srt`, `vtt`), `get_summary`, `ask_calls`, `find_entities`, `get_entity`, `list_tasks`.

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
| `summary.graph` | true (when a provider is set) | `DICTAPHONE_SUMMARY_GRAPH` |

Models: `auto` (default: `large-v3-turbo` on CUDA, `small` on CPU), `tiny`, `tiny.en`, `base`, `base.en`, `small`, `small.en`, `medium`, `medium.en`, `large-v1`, `large-v2`, `large-v3`, `large-v3-turbo`. Device is `auto`, `cpu`, or `cuda`. Compute type is `auto`, `int8`, `int8_float16`, `float16`, or `float32`. Summary providers are `off`, `ollama` (default model `llama3.2`, host `OLLAMA_HOST` or `http://127.0.0.1:11434`), and `anthropic` (default model `claude-haiku-5-5`, key `ANTHROPIC_API_KEY`).

A dotted override also works: `DICTAPHONE__transcription__beam_size=3`.

Each session is a folder `<data_dir>/<YYYYMMDD_HHMMSS>/` with `mic.wav`, `system.wav` (or `.opus`), `meta.json`, `transcript.json`, and an optional `summary.md`. The SQLite index, including FTS5, and the knowledge graph (`graph.sqlite`) live in the state directory, not beside the audio. `dictaphone import` indexes an existing tree and does not rewrite it.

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
| Server, web panel, API, transcription | tested | should work (pure Python), untested | should work, untested |
| Capture agent | tested | WASAPI loopback implemented, **UNTESTED on real Windows** | roadmap |

`dictaphone doctor` prints the WASAPI line on every platform: implemented, untested on real Windows. On Windows it also reports whether `PyAudioWPatch` imports. macOS capture raises `NotImplementedError` and points here.

## macOS roadmap

The author already has a working capture system for macOS and commits to adding it to this project if it gets traction. The server, the panel, transcription, and the API do not depend on that backend. `dictaphone server` on macOS is the same Python process as on Linux; it has not been tested there.

## Comparison

Open-source tools that record both sides of a call, as each project describes itself on its GitHub page (checked December 2026). This is not a benchmark, and "—" means the project page did not say.

| Project | Platforms | Capture | Transcription | Extras |
|---|---|---|---|---|
| **This repo** | Linux (tested); Windows agent untested; macOS on the roadmap | mic and system as two WAV files, starts on launch | local faster-whisper, one language per track, bleed removal | GraphRAG over all calls with cited answers, web panel, REST API, SSE, webhooks, MCP, split server/agent |
| [Meetily](https://github.com/Zackriya-Solutions/meetily) | Windows, macOS, Linux | desktop app, no meeting bot | on-device Whisper or Parakeet, speaker diarization | meeting notes |
| [VoiceFlow](https://github.com/infiniV/VoiceFlow) | Windows, Linux | hotkey dictation and long meetings with system audio | Whisper | bring-your-own-LLM summaries |
| [oat](https://github.com/matheuscamposmt/oat) | Linux | terminal, mic and system as two streams | Groq Whisper API (cloud) | MCP server for Claude Code |
| [meeting-recorder](https://github.com/mhueni-conteo/meeting-recorder) | Linux (PulseAudio or PipeWire) | mic and system as two FLAC files | faster-whisper, one speaker-labelled transcript | — |
| [meetingrec](https://github.com/gandolphm/meetingrec) | macOS | two tracks (mic.wav, system.wav) | — | Claude Code turns recordings into Obsidian notes |

What this repo adds to that set: a knowledge graph across calls instead of one summary per call, answers that cite the call and second, the recorder and the transcription server on different machines, the panel works from a phone, and everything is reachable over a documented HTTP API.

## Privacy

Dictaphone does not send telemetry. Recordings stay under `data_dir`. The index stays under `state_dir`. The process uses the network to download a Whisper model from Hugging Face the first time that model is needed, to POST webhooks you listed, to call Ollama or Anthropic when a summary provider is not `off` (for summaries, graph extraction, and answers; with Ollama this stays on your machine), and to upload audio when an agent is aimed at a remote server. The panel is static files served by that same process.

## Development

See [CONTRIBUTING.md](CONTRIBUTING.md), [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md), and [docs/SPEC.md](docs/SPEC.md). License: [MIT](LICENSE), Copyright (c) 2026 Nordost.
