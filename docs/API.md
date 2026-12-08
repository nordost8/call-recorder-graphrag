# HTTP API

Base URL when `dictaphone up` is using the defaults: `http://127.0.0.1:8765`. The live schema is `GET /docs` (OpenAPI). Every path below is under `/api/v1`.

When a token is required (`auth = "token"`, or `auth = "auto"` with a bind address other than `127.0.0.1`, `::1`, or `localhost`), every route except `/login` and `/logout` needs `Authorization: Bearer <token>` or the panel cookie that `POST /login` sets. A browser `GET` for an HTML page without either is redirected to `/login`. The examples omit the header because they assume loopback with `auth = "auto"`.

## Health and info

```bash
curl -s http://127.0.0.1:8765/api/v1/health
# {"status":"ok"}

curl -s http://127.0.0.1:8765/api/v1/info
```

`/info` returns `version`, `engine`, `device`, `model`, and `models` (the Whisper catalogue).

## Sessions

```bash
curl -s 'http://127.0.0.1:8765/api/v1/sessions?limit=20'
curl -s 'http://127.0.0.1:8765/api/v1/sessions?q=notes'
curl -s http://127.0.0.1:8765/api/v1/sessions/20260101_120000
```

`q` matches title, notes, tags, and transcript text. The list payload is `{"sessions", "total", "limit", "offset"}`. A session object includes `id`, `title`, `started_at`, `duration_s`, `status` (`recorded`, `transcribing`, `ready`, `compressed`), `tags`, `notes`, `languages`, `tracks`, and `has_transcript`.

Upload both tracks (the remote agent does this):

```bash
curl -s -F title='Monday standup' -F tags='work' \
  -F mic=@mic.wav -F system=@system.wav \
  http://127.0.0.1:8765/api/v1/sessions
```

Edit metadata, then delete (the folder moves to `data_dir/.trash` when it lives inside `data_dir`):

```bash
curl -s -X PATCH http://127.0.0.1:8765/api/v1/sessions/20260101_120000 \
  -H 'content-type: application/json' \
  -d '{"title":"Monday standup","notes":"send the notes","tags":["work"],"languages":{"mic":"uk","system":"auto"}}'

curl -s -o /dev/null -w '%{http_code}\n' -X DELETE \
  http://127.0.0.1:8765/api/v1/sessions/20260101_120000
```

## Audio, peaks, transcript

```bash
curl -L -o mix.wav http://127.0.0.1:8765/api/v1/sessions/20260101_120000/audio/mix
curl -s 'http://127.0.0.1:8765/api/v1/sessions/20260101_120000/peaks?track=mic'
curl -s http://127.0.0.1:8765/api/v1/sessions/20260101_120000/transcript
```

`track` for audio is `mic`, `system`, or `mix`. Peaks are `{"track", "duration_s", "peaks"}` where each peak is `[min, max]`. Levels elsewhere in the API are fractions of 16-bit full scale, from 0 to 1.

Enqueue transcription. Progress arrives on `GET /api/v1/events` as `job` frames and on `GET /api/v1/jobs/{id}`.

```bash
curl -s -X POST http://127.0.0.1:8765/api/v1/sessions/20260101_120000/transcribe \
  -H 'content-type: application/json' \
  -d '{}'

curl -s http://127.0.0.1:8765/api/v1/sessions/20260101_120000/export?format=md
curl -s 'http://127.0.0.1:8765/api/v1/sessions/20260101_120000/export?format=srt&view=mic'
```

`format` is `txt`, `md`, `srt`, `vtt`, or `json`. `view` is `dialogue` (default), `mic`, or `system`.

Search returns snippets. The matched token is wrapped in `[` and `]`.

```bash
curl -s 'http://127.0.0.1:8765/api/v1/search?q=notes'
```

Compress with the saved Opus settings (`audio.opus_bitrate`, `audio.keep_wav`):

```bash
curl -s -X POST http://127.0.0.1:8765/api/v1/sessions/20260101_120000/compress
```

## Summary

`GET` returns `summary.md` or 404. `POST` runs the configured provider. Provider `off` responds 409.

```bash
curl -s http://127.0.0.1:8765/api/v1/sessions/20260101_120000/summary
curl -s -X POST http://127.0.0.1:8765/api/v1/sessions/20260101_120000/summarize
```

## Knowledge graph

```bash
# Ask; the reply has "answer" with [n] citations and "context" items (session_id, at_s, text)
curl -s -X POST localhost:8765/api/v1/ask -H 'content-type: application/json' \
  -d '{"question": "What did I promise Olena?"}'
# Only the retrieved context, no LLM call for the answer
curl -s -X POST localhost:8765/api/v1/ask -H 'content-type: application/json' \
  -d '{"question": "Olena", "answer": false}'
curl -s 'localhost:8765/api/v1/graph?limit=80'               # stats, nodes, edges
curl -s 'localhost:8765/api/v1/graph/entities?q=north&kind=organization'
curl -s localhost:8765/api/v1/graph/entities/3               # facts, neighbours, sessions
curl -s -X POST localhost:8765/api/v1/graph/entities/2/merge -H 'content-type: application/json' -d '{"into": 9}'
curl -s -X PATCH localhost:8765/api/v1/graph/entities/9 -H 'content-type: application/json' -d '{"name": "Northwind"}'
curl -s localhost:8765/api/v1/graph/tasks
curl -s -X POST 'localhost:8765/api/v1/sessions/20261103_101500/graph?force=true'   # 409 without a provider
```

## Recording

`dictaphone up` registers a local agent. A remote agent registers itself.

```bash
curl -s http://127.0.0.1:8765/api/v1/agents
curl -s http://127.0.0.1:8765/api/v1/record/status
curl -s -X POST http://127.0.0.1:8765/api/v1/record/start \
  -H 'content-type: application/json' \
  -d '{"title":"Browser take"}'
curl -s -X POST http://127.0.0.1:8765/api/v1/record/stop \
  -H 'content-type: application/json' \
  -d '{}'
```

Start responds 202 with `session_id` while the agent is still opening the devices. The session row appears when the take is indexed.

## Settings

`GET /api/v1/settings` and `PUT /api/v1/settings` use the same document: `transcription`, `audio`, `dialogue`, `webhooks`, `summary`. The token and the bind address are not in this document.

```bash
curl -s http://127.0.0.1:8765/api/v1/settings
curl -s -X PUT http://127.0.0.1:8765/api/v1/settings \
  -H 'content-type: application/json' \
  -d '{"transcription":{"beam_size":3,"language_mic":"uk","auto_transcribe":true}}'
```

## Events

```bash
curl -N http://127.0.0.1:8765/api/v1/events
```

The first frame is `event: hello`. Later frames use `event: levels`, `event: job`, `event: session`, `event: transcript.ready`, and `event: summary.ready`. Each `data` line is a JSON object.

## Webhooks

The server POSTs to each URL in `webhooks.urls` for `session.created`, `recording.finished`, `transcript.ready`, and `summary.ready`.

```http
POST /your-hook HTTP/1.1
Content-Type: application/json
X-Dictaphone-Event: transcript.ready
X-Dictaphone-Signature: sha256=<hex of the raw body>

{"event":"transcript.ready","id":"20260101_120000"}
```

The signature header is present when `webhooks.secret` is non-empty. It is HMAC-SHA256 over the exact bytes, hex-encoded, prefixed with `sha256=`. Verify with the raw body before parsing JSON. Delivery retries network failures, HTTP 408, HTTP 429, and HTTP 5xx, three attempts, backoff starting at 0.5 s.
