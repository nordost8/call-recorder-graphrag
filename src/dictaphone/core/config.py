"""TOML configuration with environment overrides.

The file lives at ``$XDG_CONFIG_HOME/dictaphone/config.toml`` (default
``~/.config/dictaphone/config.toml``). Environment variables win over the file,
and explicit arguments (the CLI flags) win over the environment.

Well-known variables are listed in ``_ENV_KEYS``. A generic form
``DICTAPHONE__<section>__<key>`` is also accepted, for example
``DICTAPHONE__transcription__beam_size=3``.
"""

from __future__ import annotations

import contextlib
import os
import tomllib
from collections.abc import Mapping
from dataclasses import dataclass, field, fields, replace
from pathlib import Path
from typing import cast

from dictaphone.core.timeutil import now_iso


class ConfigError(ValueError):
    """The config file or an override could not be applied."""


@dataclass
class TranscriptionSettings:
    model: str = "auto"
    device: str = "auto"
    compute_type: str = "auto"
    beam_size: int = 5
    vad_filter: bool = True
    vad_min_silence_ms: int = 500
    word_timestamps: bool = False
    initial_prompt: str = ""
    language_mic: str = "uk"
    language_system: str = "auto"
    auto_transcribe: bool = False


@dataclass
class AudioSettings:
    auto_compress: bool = False
    keep_wav: bool = True
    opus_bitrate: str = "32k"
    auto_stop_silence_min: int = 15


@dataclass
class DialogueSettings:
    merge_gap_s: float = 0.8
    drop_mic_bleed: bool = True


@dataclass
class WebhookSettings:
    """POST targets for lifecycle events. Empty ``urls`` disables delivery."""

    urls: list[str] = field(default_factory=list)
    secret: str = ""


@dataclass
class SummarySettings:
    """Optional summary. ``provider`` is ``off``, ``ollama``, or ``anthropic``."""

    provider: str = "off"
    model: str = ""
    prompt: str = ""
    # Build the knowledge graph after each transcript (same provider and model).
    graph: bool = True


@dataclass
class Config:
    path: Path
    data_dir: Path
    state_dir: Path
    host: str = "127.0.0.1"
    port: int = 8765
    token: str = ""
    auth: str = "auto"
    backend: str = "auto"
    open_browser: bool = True
    agent_server_url: str = "http://127.0.0.1:8765"
    transcription: TranscriptionSettings = field(default_factory=TranscriptionSettings)
    audio: AudioSettings = field(default_factory=AudioSettings)
    dialogue: DialogueSettings = field(default_factory=DialogueSettings)
    webhooks: WebhookSettings = field(default_factory=WebhookSettings)
    summary: SummarySettings = field(default_factory=SummarySettings)


_ENV_KEYS: dict[str, str] = {
    "DICTAPHONE_DATA_DIR": "data_dir",
    "DICTAPHONE_STATE_DIR": "state_dir",
    "DICTAPHONE_HOST": "host",
    "DICTAPHONE_PORT": "port",
    "DICTAPHONE_TOKEN": "token",
    "DICTAPHONE_AUTH": "auth",
    "DICTAPHONE_BACKEND": "backend",
    "DICTAPHONE_SERVER_URL": "agent_server_url",
    "DICTAPHONE_OPEN_BROWSER": "open_browser",
    "DICTAPHONE_MODEL": "transcription.model",
    "DICTAPHONE_DEVICE": "transcription.device",
    "DICTAPHONE_COMPUTE_TYPE": "transcription.compute_type",
    "DICTAPHONE_BEAM_SIZE": "transcription.beam_size",
    "DICTAPHONE_VAD": "transcription.vad_filter",
    "DICTAPHONE_VAD_MIN_SILENCE_MS": "transcription.vad_min_silence_ms",
    "DICTAPHONE_WORD_TIMESTAMPS": "transcription.word_timestamps",
    "DICTAPHONE_INITIAL_PROMPT": "transcription.initial_prompt",
    "DICTAPHONE_LANGUAGE_MIC": "transcription.language_mic",
    "DICTAPHONE_LANGUAGE_SYSTEM": "transcription.language_system",
    "DICTAPHONE_AUTO_TRANSCRIBE": "transcription.auto_transcribe",
    "DICTAPHONE_AUTO_COMPRESS": "audio.auto_compress",
    "DICTAPHONE_KEEP_WAV": "audio.keep_wav",
    "DICTAPHONE_OPUS_BITRATE": "audio.opus_bitrate",
    "DICTAPHONE_AUTO_STOP_SILENCE_MIN": "audio.auto_stop_silence_min",
    "DICTAPHONE_MERGE_GAP_S": "dialogue.merge_gap_s",
    "DICTAPHONE_DROP_MIC_BLEED": "dialogue.drop_mic_bleed",
    "DICTAPHONE_WEBHOOK_URLS": "webhooks.urls",
    "DICTAPHONE_WEBHOOK_SECRET": "webhooks.secret",
    "DICTAPHONE_SUMMARY_PROVIDER": "summary.provider",
    "DICTAPHONE_SUMMARY_MODEL": "summary.model",
    "DICTAPHONE_SUMMARY_PROMPT": "summary.prompt",
    "DICTAPHONE_SUMMARY_GRAPH": "summary.graph",
}

_DEVICES = {"auto", "cpu", "cuda"}
_AUTH_MODES = {"auto", "token", "off"}
_COMPUTE = {"auto", "int8", "int8_float16", "float16", "float32"}
_BACKENDS = {"auto", "pipewire", "wasapi", "macos", "fake"}
_SUMMARY = {"off", "ollama", "anthropic"}
_MODELS = {
    "auto",
    "tiny",
    "tiny.en",
    "base",
    "base.en",
    "small",
    "small.en",
    "medium",
    "medium.en",
    "large-v1",
    "large-v2",
    "large-v3",
    "large-v3-turbo",
}


def default_data_dir() -> Path:
    """v0 recordings root."""
    return Path.home() / "Recordings" / "dictaphone"


def default_state_dir() -> Path:
    """SQLite index, spool, and caches. Never inside the recordings tree."""
    base = os.environ.get("XDG_DATA_HOME")
    root = Path(base) if base else Path.home() / ".local" / "share"
    return root / "dictaphone"


def default_config_path() -> Path:
    """Path of the TOML file, whether or not it exists yet."""
    base = os.environ.get("XDG_CONFIG_HOME")
    root = Path(base) if base else Path.home() / ".config"
    return root / "dictaphone" / "config.toml"


def default_config(
    *,
    path: Path | None = None,
    data_dir: Path | None = None,
    state_dir: Path | None = None,
) -> Config:
    """Built-in defaults, with no file and no environment applied."""
    return Config(
        path=path or default_config_path(),
        data_dir=data_dir or default_data_dir(),
        state_dir=state_dir or default_state_dir(),
    )


def load_config(
    path: Path | None = None,
    *,
    data_dir: Path | None = None,
    state_dir: Path | None = None,
    environ: Mapping[str, str] | None = None,
) -> Config:
    """Load defaults, then the TOML file, then the environment, then explicit paths."""
    env = os.environ if environ is None else environ
    config_path = path
    if config_path is None:
        raw = env.get("DICTAPHONE_CONFIG")
        config_path = Path(raw).expanduser() if raw else default_config_path()
    tree = _default_tree()
    if config_path.is_file():
        _merge_file(tree, config_path)
    for dotted, raw_value in _env_overrides(env):
        _set_dotted(tree, dotted, raw_value)
    if data_dir is not None:
        tree["data_dir"] = str(data_dir)
    if state_dir is not None:
        tree["state_dir"] = str(state_dir)
    return _from_tree(tree, config_path)


def save_config(config: Config) -> None:
    """Write ``config`` to ``config.path`` (directory mode 0700, file mode 0600)."""
    config.path.parent.mkdir(parents=True, exist_ok=True)
    with contextlib.suppress(OSError):
        config.path.parent.chmod(0o700)
    text = render_toml(config)
    config.path.write_text(text, encoding="utf-8")
    with contextlib.suppress(OSError):
        config.path.chmod(0o600)


def set_value(config: Config, key: str, value: str) -> Config:
    """Set one dotted key, save, and return the updated config."""
    tree = _to_tree(config)
    _set_dotted(tree, key, value)
    updated = _from_tree(tree, config.path)
    save_config(updated)
    return updated


def render_toml(config: Config) -> str:
    """Render ``config`` as TOML."""
    lines = [
        f"# dictaphone config, written {now_iso()}",
        f"data_dir = {_toml_str(str(config.data_dir))}",
        f"state_dir = {_toml_str(str(config.state_dir))}",
        f"host = {_toml_str(config.host)}",
        f"port = {config.port}",
        f"token = {_toml_str(config.token)}",
        f"auth = {_toml_str(config.auth)}",
        f"backend = {_toml_str(config.backend)}",
        f"open_browser = {_toml_bool(config.open_browser)}",
        f"agent_server_url = {_toml_str(config.agent_server_url)}",
        "",
        "[transcription]",
        _toml_section(config.transcription),
        "",
        "[audio]",
        _toml_section(config.audio),
        "",
        "[dialogue]",
        _toml_section(config.dialogue),
        "",
        "[webhooks]",
        _toml_section(config.webhooks),
        "",
        "[summary]",
        _toml_section(config.summary),
        "",
    ]
    return "\n".join(lines)


_Section = (
    TranscriptionSettings | AudioSettings | DialogueSettings | WebhookSettings | SummarySettings
)


def public_settings(config: Config) -> dict[str, object]:
    """Settings exposed by the API. The auth token and bind address stay out."""
    return {
        "transcription": _public_dataclass(config.transcription),
        "audio": _public_dataclass(config.audio),
        "dialogue": _public_dataclass(config.dialogue),
        "webhooks": _public_dataclass(config.webhooks),
        "summary": _public_dataclass(config.summary),
    }


def apply_settings(config: Config, payload: Mapping[str, object]) -> Config:
    """Merge a settings document into ``config`` and validate it."""
    tree = _to_tree(config)
    for section, value in payload.items():
        if section not in {"transcription", "audio", "dialogue", "webhooks", "summary"}:
            raise ConfigError(f"unknown settings section {section!r}")
        if not isinstance(value, dict):
            raise ConfigError(f"{section} must be an object")
        current = tree[section]
        if not isinstance(current, dict):
            raise ConfigError(f"{section} must be an object")
        for key, item in value.items():
            if not isinstance(key, str):
                raise ConfigError(f"bad key in {section}")
            _assign(current, key, item)
    return _from_tree(tree, config.path)


def _public_dataclass(obj: _Section) -> dict[str, object]:
    out: dict[str, object] = {}
    for item in fields(obj):
        value = getattr(obj, item.name)
        if isinstance(value, (str, int, float, bool)):
            out[item.name] = value
        elif isinstance(value, list):
            out[item.name] = [str(part) for part in value]
        else:
            out[item.name] = str(value)
    return out


def _toml_section(obj: _Section) -> str:
    lines: list[str] = []
    for item in fields(obj):
        value = getattr(obj, item.name)
        if isinstance(value, bool):
            rendered = _toml_bool(value)
        elif isinstance(value, int):
            rendered = str(value)
        elif isinstance(value, float):
            rendered = repr(value)
        elif isinstance(value, str):
            rendered = _toml_str(value)
        elif isinstance(value, list):
            parts = ", ".join(_toml_str(str(part)) for part in value)
            rendered = f"[{parts}]"
        else:
            rendered = _toml_str(str(value))
        lines.append(f"{item.name} = {rendered}")
    return "\n".join(lines)


def _toml_str(value: str) -> str:
    escaped = value.replace("\\", "\\\\").replace('"', '\\"')
    return f'"{escaped}"'


def _toml_bool(value: bool) -> str:
    return "true" if value else "false"


def _default_tree() -> dict[str, object]:
    return _to_tree(default_config())


def _to_tree(config: Config) -> dict[str, object]:
    return {
        "data_dir": str(config.data_dir),
        "state_dir": str(config.state_dir),
        "host": config.host,
        "port": config.port,
        "token": config.token,
        "auth": config.auth,
        "backend": config.backend,
        "open_browser": config.open_browser,
        "agent_server_url": config.agent_server_url,
        "transcription": _section_dict(config.transcription),
        "audio": _section_dict(config.audio),
        "dialogue": _section_dict(config.dialogue),
        "webhooks": _section_dict(config.webhooks),
        "summary": _section_dict(config.summary),
    }


def _section_dict(obj: _Section) -> dict[str, object]:
    out: dict[str, object] = {}
    for item in fields(obj):
        value = getattr(obj, item.name)
        if isinstance(value, list):
            out[item.name] = [str(part) for part in value]
        else:
            out[item.name] = value
    return out


def _merge_file(tree: dict[str, object], path: Path) -> None:
    try:
        raw_bytes = path.read_bytes()
        loaded: object = cast(object, tomllib.loads(raw_bytes.decode("utf-8")))
    except (OSError, UnicodeDecodeError, tomllib.TOMLDecodeError) as exc:
        raise ConfigError(f"cannot read {path}: {exc}") from exc
    if not isinstance(loaded, dict):
        raise ConfigError(f"{path} must be a TOML table")
    for key, value in loaded.items():
        if not isinstance(key, str) or key.startswith("_"):
            continue
        if key not in tree:
            continue
        current = tree[key]
        if isinstance(current, dict):
            if isinstance(value, dict):
                for sub, sub_value in value.items():
                    if isinstance(sub, str):
                        _assign(current, sub, sub_value)
            continue
        _assign(tree, key, value)


def _env_overrides(env: Mapping[str, str]) -> list[tuple[str, str]]:
    found: list[tuple[str, str]] = []
    for key, value in env.items():
        mapped = _ENV_KEYS.get(key)
        if mapped is not None:
            found.append((mapped, value))
        elif key.startswith("DICTAPHONE__"):
            dotted = key.removeprefix("DICTAPHONE__").lower().replace("__", ".")
            found.append((dotted, value))
    return found


def _set_dotted(tree: dict[str, object], dotted: str, raw: object) -> None:
    parts = dotted.split(".")
    if len(parts) == 1:
        _assign(tree, parts[0], raw)
        return
    if len(parts) != 2:
        raise ConfigError(f"unknown setting {dotted!r}")
    section, key = parts
    current = tree.get(section)
    if not isinstance(current, dict):
        raise ConfigError(f"unknown setting {dotted!r}")
    _assign(current, key, raw)


def _assign(target: dict[str, object], key: str, raw: object) -> None:
    if key not in target:
        raise ConfigError(f"unknown setting {key!r}")
    prototype = target[key]
    target[key] = _coerce(key, raw, prototype)


def _coerce(key: str, raw: object, prototype: object) -> object:
    if isinstance(prototype, bool):
        return _as_bool(key, raw)
    if isinstance(prototype, int) and not isinstance(prototype, bool):
        return _as_int(key, raw)
    if isinstance(prototype, float):
        return _as_float(key, raw)
    if isinstance(prototype, str):
        if not isinstance(raw, str):
            raise ConfigError(f"{key} must be a string")
        text = raw
    elif isinstance(prototype, list):
        return _as_str_list(key, raw)
    else:
        raise ConfigError(f"cannot set {key}")
    # "model" is ambiguous here: summary.model is a provider model name such as
    # "qwen2.5:7b". The transcription model is checked strictly in _from_tree.
    if key != "model":
        _validate_choice(key, text)
    return text


def _validate_choice(key: str, value: str) -> None:
    # summary.model shares the key name and may be empty. The
    # transcription model is checked again, strictly, in ``_from_tree``.
    if key == "model" and value not in _MODELS and value != "":
        raise ConfigError(f"unknown model {value!r}")
    if key == "device" and value not in _DEVICES:
        raise ConfigError(f"device must be one of {sorted(_DEVICES)}")
    if key == "compute_type" and value not in _COMPUTE:
        raise ConfigError(f"compute_type must be one of {sorted(_COMPUTE)}")
    if key == "backend" and value not in _BACKENDS:
        raise ConfigError(f"backend must be one of {sorted(_BACKENDS)}")
    if key == "provider" and value not in _SUMMARY:
        raise ConfigError(f"summary provider must be one of {sorted(_SUMMARY)}")
    if key in {"language_mic", "language_system"} and not _valid_language(value):
        raise ConfigError(f"bad language {value!r}")
    if key == "auth" and value not in _AUTH_MODES:
        raise ConfigError(f"auth must be one of {sorted(_AUTH_MODES)}")
    if key == "host" and not value.strip():
        raise ConfigError("host must not be empty")
    if key == "opus_bitrate" and not value.strip():
        raise ConfigError("opus_bitrate must not be empty")


def _valid_language(value: str) -> bool:
    if value == "auto":
        return True
    if len(value) > 32:
        return False
    return all(ch.isascii() and (ch.isalnum() or ch in "-_") for ch in value) and bool(value)


def _as_bool(key: str, raw: object) -> bool:
    if isinstance(raw, bool):
        return raw
    if isinstance(raw, str):
        text = raw.strip().lower()
        if text in {"1", "true", "yes", "on"}:
            return True
        if text in {"0", "false", "no", "off"}:
            return False
    raise ConfigError(f"{key} must be a boolean")


def _as_int(key: str, raw: object) -> int:
    if isinstance(raw, bool) or not isinstance(raw, (int, str)):
        raise ConfigError(f"{key} must be an integer")
    try:
        value = int(raw)
    except ValueError as exc:
        raise ConfigError(f"{key} must be an integer") from exc
    if key == "port" and not 1 <= value <= 65535:
        raise ConfigError("port must be between 1 and 65535")
    if key == "beam_size" and not 1 <= value <= 10:
        raise ConfigError("beam_size must be between 1 and 10")
    if key == "auto_stop_silence_min" and not 0 <= value <= 600:
        raise ConfigError("auto_stop_silence_min must be between 0 and 600")
    if key == "vad_min_silence_ms" and not 0 <= value <= 5000:
        raise ConfigError("vad_min_silence_ms must be between 0 and 5000")
    return value


def _as_float(key: str, raw: object) -> float:
    if isinstance(raw, bool) or not isinstance(raw, (int, float, str)):
        raise ConfigError(f"{key} must be a number")
    try:
        value = float(raw)
    except ValueError as exc:
        raise ConfigError(f"{key} must be a number") from exc
    if key == "merge_gap_s" and not 0.0 <= value <= 30.0:
        raise ConfigError("merge_gap_s must be between 0 and 30")
    return value


def _as_str_list(key: str, raw: object) -> list[str]:
    if isinstance(raw, str):
        parts = [part.strip() for part in raw.split(",")]
        return [part for part in parts if part]
    if isinstance(raw, list):
        out: list[str] = []
        for item in raw:
            if not isinstance(item, str):
                raise ConfigError(f"{key} must be a list of strings")
            text = item.strip()
            if text:
                out.append(text)
        return out
    raise ConfigError(f"{key} must be a list of strings")


def _from_tree(tree: Mapping[str, object], path: Path) -> Config:
    try:
        config = Config(
            path=path,
            data_dir=_as_path(tree["data_dir"]),
            state_dir=_as_path(tree["state_dir"]),
            host=_need_str(tree["host"]),
            port=_need_int(tree["port"]),
            token=_need_str(tree["token"]),
            auth=_need_str(tree.get("auth", "auto")),
            backend=_need_str(tree["backend"]),
            open_browser=_need_bool(tree["open_browser"]),
            agent_server_url=_need_str(tree["agent_server_url"]),
            transcription=_transcription(tree["transcription"]),
            audio=_audio(tree["audio"]),
            dialogue=_dialogue(tree["dialogue"]),
            webhooks=_webhook_section(tree["webhooks"]),
            summary=_summary(tree["summary"]),
        )
    except (KeyError, TypeError) as exc:
        raise ConfigError(f"incomplete configuration: {exc}") from exc
    _validate_choice("model", config.transcription.model)
    _validate_choice("device", config.transcription.device)
    _validate_choice("compute_type", config.transcription.compute_type)
    _validate_choice("backend", config.backend)
    _validate_choice("provider", config.summary.provider)
    _validate_choice("language_mic", config.transcription.language_mic)
    _validate_choice("language_system", config.transcription.language_system)
    _validate_choice("host", config.host)
    _validate_choice("auth", config.auth)
    if not 1 <= config.port <= 65535:
        raise ConfigError("port must be between 1 and 65535")
    if not 1 <= config.transcription.beam_size <= 10:
        raise ConfigError("beam_size must be between 1 and 10")
    if not 0 <= config.audio.auto_stop_silence_min <= 600:
        raise ConfigError("auto_stop_silence_min must be between 0 and 600")
    if not 0 <= config.transcription.vad_min_silence_ms <= 5000:
        raise ConfigError("vad_min_silence_ms must be between 0 and 5000")
    if not 0.0 <= config.dialogue.merge_gap_s <= 30.0:
        raise ConfigError("merge_gap_s must be between 0 and 30")
    return config


def _as_path(value: object) -> Path:
    if not isinstance(value, str) or not value.strip():
        raise ConfigError("paths must be non-empty strings")
    return Path(value).expanduser()


def _need_str(value: object) -> str:
    if not isinstance(value, str):
        raise ConfigError("expected a string")
    return value


def _need_int(value: object) -> int:
    if isinstance(value, bool) or not isinstance(value, int):
        raise ConfigError("expected an integer")
    return value


def _need_bool(value: object) -> bool:
    if not isinstance(value, bool):
        raise ConfigError("expected a boolean")
    return value


def _mapping(value: object, name: str) -> dict[str, object]:
    if not isinstance(value, dict):
        raise ConfigError(f"{name} must be a table")
    out: dict[str, object] = {}
    for key, item in value.items():
        if isinstance(key, str):
            out[key] = item
    return out


def _transcription(value: object) -> TranscriptionSettings:
    raw = _mapping(value, "transcription")
    return TranscriptionSettings(
        model=_need_str(raw["model"]),
        device=_need_str(raw["device"]),
        compute_type=_need_str(raw["compute_type"]),
        beam_size=_need_int(raw["beam_size"]),
        vad_filter=_need_bool(raw["vad_filter"]),
        vad_min_silence_ms=_need_int(raw["vad_min_silence_ms"]),
        word_timestamps=_need_bool(raw["word_timestamps"]),
        initial_prompt=_need_str(raw["initial_prompt"]),
        language_mic=_need_str(raw["language_mic"]),
        language_system=_need_str(raw["language_system"]),
        auto_transcribe=_need_bool(raw["auto_transcribe"]),
    )


def _audio(value: object) -> AudioSettings:
    raw = _mapping(value, "audio")
    return AudioSettings(
        auto_compress=_need_bool(raw["auto_compress"]),
        keep_wav=_need_bool(raw["keep_wav"]),
        opus_bitrate=_need_str(raw["opus_bitrate"]),
        auto_stop_silence_min=_need_int(raw.get("auto_stop_silence_min", 15)),
    )


def _dialogue(value: object) -> DialogueSettings:
    raw = _mapping(value, "dialogue")
    gap = raw["merge_gap_s"]
    if isinstance(gap, bool) or not isinstance(gap, (int, float)):
        raise ConfigError("merge_gap_s must be a number")
    bleed = raw.get("drop_mic_bleed", True)
    return DialogueSettings(merge_gap_s=float(gap), drop_mic_bleed=_need_bool(bleed))


def _summary(value: object) -> SummarySettings:
    raw = _mapping(value, "summary")
    return SummarySettings(
        provider=_need_str(raw["provider"]),
        model=_need_str(raw["model"]),
        prompt=_need_str(raw["prompt"]),
        graph=_need_bool(raw.get("graph", True)),
    )


def _webhook_section(value: object) -> WebhookSettings:
    if not isinstance(value, dict):
        raise ConfigError("webhooks must be a table")
    urls = value.get("urls", [])
    secret = value.get("secret", "")
    if not isinstance(secret, str):
        raise ConfigError("webhooks.secret must be a string")
    return WebhookSettings(urls=_as_str_list("urls", urls), secret=secret)


def with_overrides(
    config: Config,
    *,
    host: str | None = None,
    port: int | None = None,
    token: str | None = None,
    backend: str | None = None,
) -> Config:
    """Return a copy with CLI bind overrides applied."""
    updated = config
    if host is not None:
        _validate_choice("host", host)
        updated = replace(updated, host=host)
    if port is not None:
        if not 1 <= port <= 65535:
            raise ConfigError("port must be between 1 and 65535")
        updated = replace(updated, port=port)
    if token is not None:
        updated = replace(updated, token=token)
    if backend is not None:
        _validate_choice("backend", backend)
        updated = replace(updated, backend=backend)
    return updated
