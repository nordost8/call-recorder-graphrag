# Decisions for phase A

Simpler or safer choices made where the spec left room. Phase B items are named so they are not mistaken for finished work.

1. The SQLite index lives in the state directory (`$XDG_DATA_HOME/dictaphone`, default `~/.local/share/dictaphone`), not inside the recordings tree. Import can stay read-only while `data_dir` remains `~/Recordings/dictaphone`.

2. The importer never writes into a source folder. It does not backfill `meta.json`. `PATCH` updates SQLite always and rewrites `meta.json` only when that file is already present.

3. `DELETE` moves a folder to `data_dir/.trash` only when the resolved folder is inside `data_dir`. An imported folder outside that tree is unindexed and left on disk.

4. Phase A left webhook delivery, the MCP server, summaries, the WASAPI backend, Docker, and the web panel as extension points (settings fields, a dispatcher that only logged, `wasapi_backend()` / `macos_backend()` raising `NotImplementedError`, static files mounted at `/` only when `index.html` exists). Phase B implements those pieces. `macos_backend()` still raises `NotImplementedError`. The panel is mounted because `index.html` is present. See the Phase B note below.

5. When `host` is not loopback (`127.0.0.1`, `::1`, `localhost`), every route requires the bearer token, including `/docs`, `/health`, and `/`. The check uses the bind address, not the request's Host header. The token is generated on the first non-loopback start and printed once.

6. API level meters are fractions of 16-bit full scale in `0..1`. The terminal recorder still prints v0 percentages and the same Ukrainian verdicts.

7. Dialogue merge uses a gap of `0.8` seconds. A gap equal to the threshold does not merge. A negative gap (overlap) of the same speaker does. Different speakers never merge. Empty text is dropped. Order is start time, then "me" before "them". The track decides the speaker, not a stored speaker field.

8. `language = "auto"` is passed to faster-whisper as `language=None`.

9. The v0 startup mypy gate is not part of `record`. `dictaphone doctor --typecheck` runs `mypy --strict src`.

10. `dictaphone up` shares one store and one command hub in-process. The local agent indexes the folder directly and does not multipart-upload to itself.

11. Mixed playback previews are cached under the state directory. They are never written beside the source WAVs.

12. One worker thread transcribes jobs. Cancel is cooperative: the job row is marked cancelled and the worker checks between segments and tracks.

13. Search turns the user string into quoted FTS5 tokens combined with AND. Raw FTS syntax is not exposed. The tokenizer is the unicode61 default.

14. The default model is `small`. The real-machine smoke test uses `tiny`.

15. `dictaphone record --list` lists devices the same way as `dictaphone devices`. `--system` and `--sink` are the same option; passing both with different values is an error.

16. Upload retry sends the whole file again. There is no resumable upload. A legacy prose `transcript.txt` is not parsed into segments.

17. New session ids use local time (`YYYYMMDD_HHMMSS`, with a numeric suffix on collision). Stored timestamps are timezone-aware ISO strings.

18. `dictaphone record` keeps the v0 Ukrainian terminal text. Other commands are in English.

19. Peak and RMS scans fold samples while reading. A long WAV is not loaded as one array.

20. `resolve_options` does not probe CUDA. Only `WhisperEngine` and `dictaphone doctor` do, so unit tests that inject `FakeEngine` never import ctranslate2.

21. `probe_device` caches each requested value (`auto`, `cuda`, `cpu`) separately under a re-entrant lock. The preload helper uses the same lock.

22. The worker reads config through a callable, so `PUT /settings` applies to the next job without a restart.

23. The fake engine's segment text is `<stem>:<language>` so tests can assert it and FTS can tokenize it. An empty file yields no segments.

24. Ogg uploads keep the `.ogg` suffix. They are not renamed to `.opus`, so the container matches the file name. `find_track` already looks for `.ogg`.

25. `dictaphone` with no subcommand does not start a recording. The terminal recorder is `dictaphone record`. EOF on the stop prompt ends the take the way ENTER does.

26. `dictaphone compress` requires a session id or `--older-than`, so a bare invocation cannot compress the whole library by accident.

27. `dictaphone record` indexes the take and may enqueue auto-transcribe, but it does not start a worker. The job runs when a server is using the same state directory.

28. A remote upload whose session id is already indexed returns 409. If the folder exists but is not indexed, the server indexes the folder that is already there and does not overwrite its audio.

29. `doctor` exits 0 when ffmpeg (and, on Linux, `pw-record` and `wpctl`) are present even if CUDA is missing. A missing required tool exits 1. GPU status is printed either way.

30. Ruff rules RUF001, RUF002, and RUF003 are ignored. The v0 Ukrainian recorder strings use Cyrillic letters that look like Latin, and those strings stay as they were.

31. `summary.model` may be an empty string. It shares the TOML key name `model` with the transcription model, so the catalogue check rejects only a non-empty unknown name at assign time. `_from_tree` still requires the transcription model to be one of the known whisper names.

32. Shared CLI flags (`--config`, `--data-dir`, `--state-dir`) use `argparse.SUPPRESS`. They are registered on both the parent parser and each subparser, and a subparser default of `None` would otherwise wipe a flag given before the command.

33. The `gpu` and `cpu` extras pin `av>=11,<19`. faster-whisper 1.2.1 still passes `metadata_errors` to `av.open`, and PyAV 19 removed that argument, so a fresh install would fail on the first transcription. CUDA library preloading is unchanged.

## Phase B

Webhook delivery POSTs JSON with HMAC-SHA256 (`X-Dictaphone-Signature: sha256=<hex>`) and retries network errors, 408, 429, and 5xx three times. Summaries stay off unless `summary.provider` is `ollama` or `anthropic`. The MCP server is `dictaphone mcp` and calls the REST API. WASAPI is a real backend and remains untested on Windows; macOS capture is still the roadmap. The panel is vanilla JS under `server/static/`, mounted at `/`. A non-loopback bind still requires a token on `/` as well as on the API (decision 5). The Docker image runs the server as uid 10001.

## After the first real-data check

**Peaks.** `/peaks` looped over every sample in Python: 6 s for a 7-minute mono WAV and 12 s for its stereo track, so the session page stayed blank for seconds (minutes for a 1.5-hour call). Each bucket is now folded with the C `min`/`max` builtins over raw interleaved samples (0.43 s and 0.94 s), and results are cached in memory by path, size, mtime, and bucket count. The envelope of a stereo file is now the envelope of both channels, not of their average.

**Speaker bleed.** On a real call without headphones the microphone track repeated the other side, and with `language_mic = "uk"` Whisper translated it, so "Me" showed a garbled Ukrainian copy of "Them". Text similarity could not separate it (translation breaks word overlap, and people do repeat each other). The acoustic test in `core/bleed.py` did: bleed lines had a log-RMS envelope correlation of 0.5–0.87 with the system track (best over a 0–300 ms lag) and a 4–40× level ratio; own lines had a correlation under 0.45 or a quiet system track. Both conditions are required. Flagged lines are dropped before saving, and `bleed_removed` in `transcript.json` records how many. On that call 8 lines were dropped and all 13 remaining microphone lines were the owner's speech. Needs numpy (present with the transcription extras); WAV only. Echo cancellation at capture time (PipeWire `module-echo-cancel`) would prevent bleed instead of removing it afterwards, and is left for later.

**Auto-stop.** One real session ran 94 minutes, most likely forgotten. `audio.auto_stop_silence_min` (default 15, 0 = off) stops a recording when both tracks stay under 2 % peak for that long. Any audible playback keeps it going: with a browser playing quietly the system track peaked at 0.6–5.4 % and the recording correctly continued; with the system track on an idle HDMI sink and a 1-minute limit it stopped at 61.3 s. The agent applies it in its level loop; `dictaphone record` applies it on POSIX terminals by polling stdin with `select`. EOF on stdin no longer counts as ENTER.

**Panel sign-in and auth modes.** With a non-loopback bind every route needed a bearer header, which a browser cannot send for page loads, `<audio>`, or `EventSource`, so the panel did not work in split mode at all. The README's alternative (loopback behind a proxy) turned authentication off entirely, which exposes recordings if the proxy is public. Now `auth = auto | token | off` (auto = token on non-loopback binds) and `/login` exchanges the token for an HttpOnly, SameSite=Strict cookie holding an HMAC of the token. SameSite=Strict covers CSRF for the cookie path; programs keep using the header. Failed sign-ins are limited to 10 per client per 10 minutes.

## Knowledge graph (GraphRAG)

**Why a graph, not only vector search.** The questions people ask about calls are about entities over time: what was promised to a person, which date is current, who owns what. Chunk embeddings retrieve similar sentences from one call; they do not join "Olena" in a November call with "Olena" in a December call, and they cannot say which statement is newer. Facts attached to resolved entities, each with a session and a second, answer that directly and give citations for free.

**Local search, not community summaries.** Microsoft GraphRAG's global search (Leiden communities with LLM summaries) suits corpus-wide "what are the themes" questions and costs many LLM calls per rebuild. A personal call archive is small and the questions are specific, so retrieval is LightRAG/Graphiti-style local search: entities named in the question, their facts, the other facts of the calls they took part in, and full-text transcript hits. Community detection is left for later.

**SQLite, not a graph database.** One file in the state directory, FTS5 for names and facts, edges derived from facts that mention two entities. Neo4j or a vector store would be a second service to run next to a desktop recorder for a graph of hundreds of nodes. Retrieval is two or three indexed queries.

**Resolution.** In order: exact normalised key, alias, then "shorter name is the leading words of the longer" with the same kind and exactly one candidate. The extraction prompt lists up to 120 names the graph already knows, those mentioned in the chunk first, so the model reuses them. A manual merge keeps the old name as an alias, which makes it survive re-extraction. A two-step SAME/NEW/UNRESOLVED resolver with evidence is the next step if prefix matching proves too weak.

**Small local models are the default case.** With `qwen2.5:7b` the observed failures were: entities that never occur in the text (copied from the prompt's example), sentences or "X and Y" returned as one entity, output in Chinese, duplicate facts, and timestamps outside the chunk. Each is filtered in code (grounding, plausibility, script check, dedupe, snapping the fact to the line it shares the most words with) instead of relying on the prompt. Ollama runs with `format: json` and `num_ctx 8192`.

**Inflection.** Ukrainian and Russian names change endings. Search terms are cut to a crude stem (three letters off words of 8+ letters, two off 5–7) and matched as FTS prefixes. This over-matches a little, which costs a few extra context lines, and is cheaper than a morphological analyser dependency.

**Answering.** The model sees only numbered context and must cite `[n]`; the newer call wins on conflict; the answer language follows the script of the question. If the names in a question match nothing by text ("Маркус" vs "Marcus"), one short LLM call maps the question to known names before retrieval.
