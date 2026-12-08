"""Optional summaries of a finished transcript.

Off unless ``summary.provider`` is ``ollama`` or ``anthropic``. Ollama is
called at ``OLLAMA_HOST`` (default ``http://127.0.0.1:11434``). Anthropic uses
the ``ANTHROPIC_API_KEY`` environment variable. Tests pass a fake client or a
fake HTTP poster so the suite never contacts either service.
"""

from __future__ import annotations

import os
from collections.abc import Mapping
from pathlib import Path
from typing import Protocol, cast

import httpx

from dictaphone.core.config import SummarySettings
from dictaphone.core.models import Transcript

SUMMARY_NAME = "summary.md"
OLLAMA_DEFAULT_MODEL = "llama3.2"
ANTHROPIC_DEFAULT_MODEL = "claude-haiku-5-5"
_ANTHROPIC_URL = "https://api.anthropic.com/v1/messages"
_ANTHROPIC_VERSION = "2023-06-01"

DEFAULT_PROMPT = (
    "Summarise this two-speaker transcript in a few short paragraphs. "
    "Me is the microphone; Them is the other side of the call. "
    "Keep names, dates, and decisions. Use the language of the conversation.\n\n"
    "{transcript}"
)


class SummaryError(RuntimeError):
    """The summary could not be produced. The transcript itself is unchanged."""


class SummaryClient(Protocol):
    """One completion call. ``model`` is the provider-specific name."""

    def complete(self, prompt: str, model: str) -> str:
        """Return the summary text."""


def render_prompt(template: str, transcript: Transcript) -> str:
    """Fill ``{transcript}`` or append the dialogue when the placeholder is absent."""
    lines = [f"{turn.speaker}: {turn.text}" for turn in transcript.dialogue]
    if not lines:
        lines = [f"{segment.speaker}: {segment.text}" for segment in transcript.segments]
    body = "\n".join(lines)
    prompt = template.strip() or DEFAULT_PROMPT
    if "{transcript}" in prompt:
        return prompt.replace("{transcript}", body)
    return f"{prompt}\n\n{body}"


def default_model(provider: str) -> str:
    """Model used when ``summary.model`` is empty."""
    if provider == "anthropic":
        return ANTHROPIC_DEFAULT_MODEL
    return OLLAMA_DEFAULT_MODEL


def read_summary(folder: Path) -> str | None:
    """Return ``summary.md``, or None when it is missing or blank."""
    path = folder / SUMMARY_NAME
    if not path.is_file():
        return None
    try:
        text = path.read_text(encoding="utf-8").strip()
    except OSError:
        return None
    if not text:
        return None
    return text + "\n" if not text.endswith("\n") else text


def write_summary(folder: Path, text: str) -> Path:
    """Write ``summary.md`` next to the session audio. Returns the path."""
    path = folder / SUMMARY_NAME
    body = text.strip()
    path.write_text(body + "\n", encoding="utf-8")
    return path


def summarize(
    transcript: Transcript,
    settings: SummarySettings,
    *,
    client: SummaryClient | None = None,
    environ: Mapping[str, str] | None = None,
) -> str:
    """Run the configured provider. Raises :class:`SummaryError` when it is off or fails."""
    if settings.provider == "off":
        raise SummaryError("summaries are off")
    prompt = render_prompt(settings.prompt, transcript)
    active = client if client is not None else build_client(settings, environ)
    model = settings.model.strip() or default_model(settings.provider)
    try:
        text = active.complete(prompt, model)
    except SummaryError:
        raise
    except Exception as exc:
        raise SummaryError(f"summary provider failed: {exc}") from exc
    cleaned = text.strip()
    if not cleaned:
        raise SummaryError("summary provider returned an empty response")
    return cleaned


def build_client(
    settings: SummarySettings,
    environ: Mapping[str, str] | None = None,
    *,
    post: Post | None = None,
    json_mode: bool = False,
    max_tokens: int = 1024,
    timeout: float = 120.0,
) -> SummaryClient:
    """Build the client for ``settings.provider``.

    ``json_mode`` asks Ollama for strict JSON and a larger context window; the
    knowledge graph uses it. Anthropic follows the JSON instruction in the prompt.
    """
    env = os.environ if environ is None else environ
    if settings.provider == "ollama":
        host = env.get("OLLAMA_HOST", "").strip() or "http://127.0.0.1:11434"
        return OllamaClient(
            base_url=host,
            post=post,
            timeout=timeout,
            json_mode=json_mode,
            num_ctx=8192 if json_mode else 0,
        )
    if settings.provider == "anthropic":
        key = env.get("ANTHROPIC_API_KEY", "").strip()
        if not key:
            raise SummaryError("ANTHROPIC_API_KEY is not set")
        return AnthropicClient(api_key=key, post=post, timeout=timeout, max_tokens=max_tokens)
    raise SummaryError(f"unknown summary provider {settings.provider!r}")


class Post(Protocol):
    """HTTP JSON POST used by the real clients. Tests substitute this."""

    def __call__(
        self,
        url: str,
        headers: Mapping[str, str],
        payload: Mapping[str, object],
        timeout: float,
    ) -> Mapping[str, object]:
        """Return the decoded JSON object."""


class OllamaClient:
    """Ollama ``/api/chat`` (non-streaming)."""

    def __init__(
        self,
        *,
        base_url: str = "http://127.0.0.1:11434",
        post: Post | None = None,
        timeout: float = 120.0,
        json_mode: bool = False,
        num_ctx: int = 0,
    ) -> None:
        self._base = base_url.rstrip("/")
        self._post = post or _http_post
        self._timeout = timeout
        self._json_mode = json_mode
        self._num_ctx = num_ctx

    def complete(self, prompt: str, model: str) -> str:
        payload: dict[str, object] = {
            "model": model,
            "messages": [{"role": "user", "content": prompt}],
            "stream": False,
        }
        if self._json_mode:
            payload["format"] = "json"
        if self._num_ctx > 0:
            # Ollama's default context is small; a long prompt is cut silently.
            payload["options"] = {"num_ctx": self._num_ctx}
        data = self._post(
            f"{self._base}/api/chat",
            {"Content-Type": "application/json"},
            payload,
            self._timeout,
        )
        message = data.get("message")
        if not isinstance(message, Mapping):
            raise SummaryError("ollama response has no message")
        content = message.get("content")
        if not isinstance(content, str):
            raise SummaryError("ollama response has no content")
        return content


class AnthropicClient:
    """Anthropic Messages API."""

    def __init__(
        self,
        *,
        api_key: str,
        post: Post | None = None,
        timeout: float = 120.0,
        max_tokens: int = 1024,
    ) -> None:
        self._api_key = api_key
        self._post = post or _http_post
        self._timeout = timeout
        self._max_tokens = max_tokens

    def complete(self, prompt: str, model: str) -> str:
        data = self._post(
            _ANTHROPIC_URL,
            {
                "Content-Type": "application/json",
                "x-api-key": self._api_key,
                "anthropic-version": _ANTHROPIC_VERSION,
            },
            {
                "model": model,
                "max_tokens": self._max_tokens,
                "messages": [{"role": "user", "content": prompt}],
            },
            self._timeout,
        )
        if data.get("stop_reason") == "refusal":
            raise SummaryError("anthropic declined the request")
        content = data.get("content")
        if not isinstance(content, list) or not content:
            raise SummaryError("anthropic response has no content")
        # Current models may put a thinking block first; only text blocks count.
        parts = [
            block["text"]
            for block in content
            if isinstance(block, Mapping)
            and block.get("type", "text") == "text"
            and isinstance(block.get("text"), str)
        ]
        if not parts:
            raise SummaryError("anthropic response has no text")
        return "".join(parts)


def _http_post(
    url: str,
    headers: Mapping[str, str],
    payload: Mapping[str, object],
    timeout: float,
) -> Mapping[str, object]:
    try:
        response = httpx.post(url, headers=dict(headers), json=dict(payload), timeout=timeout)
    except httpx.HTTPError as exc:
        raise SummaryError(f"summary provider request failed: {exc}") from exc
    if response.status_code >= 400:
        raise SummaryError(
            f"summary provider returned HTTP {response.status_code}: {response.text[:300]}"
        )
    try:
        loaded: object = cast(object, response.json())
    except ValueError as exc:
        raise SummaryError("summary provider returned invalid JSON") from exc
    if not isinstance(loaded, dict):
        raise SummaryError("summary provider returned a non-object")
    out: dict[str, object] = {}
    for key, value in loaded.items():
        if isinstance(key, str):
            out[key] = cast(object, value)
    return out
