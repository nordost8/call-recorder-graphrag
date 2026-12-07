"""Windows WASAPI loopback capture via PyAudioWPatch.

UNTESTED on real Windows. PyAudioWPatch is imported only when devices are
listed or a recording starts, so importing this module on Linux does not
require the Windows wheel. The author has not run it against a Windows audio
endpoint. ``dictaphone doctor`` prints the same warning.

The backend records the default microphone and the loopback of the default
output as two 16-bit WAV files. Peak and RMS come from the latest buffer and
use the same 16-bit full-scale fractions as the rest of the API.
"""

from __future__ import annotations

import importlib
import struct
import threading
import wave
from collections.abc import Callable, Iterable, Mapping, Sequence
from pathlib import Path

from dictaphone.capture.base import CaptureBackend, Device, RunningCapture
from dictaphone.core.models import Levels

_FULL_SCALE = 32768.0


class WasapiError(RuntimeError):
    """WASAPI could not be opened. The message is safe to show the user."""


class WasapiNode:
    """One WASAPI endpoint, detached from the PyAudio object."""

    def __init__(
        self,
        index: int,
        name: str,
        *,
        input_channels: int,
        output_channels: int,
        is_loopback: bool,
        is_default_input: bool,
        is_default_output: bool,
        sample_rate: int,
    ) -> None:
        self.index = index
        self.name = name
        self.input_channels = input_channels
        self.output_channels = output_channels
        self.is_loopback = is_loopback
        self.is_default_input = is_default_input
        self.is_default_output = is_default_output
        self.sample_rate = sample_rate


def select_mic(nodes: Sequence[WasapiNode]) -> WasapiNode:
    """Default input that is not a loopback device.

    Some drivers mark the loopback as the default input. Those are skipped so
    the microphone track is not a copy of the speakers.
    """
    inputs = [node for node in nodes if node.input_channels > 0 and not node.is_loopback]
    if not inputs:
        raise WasapiError("no WASAPI microphone input")
    for node in inputs:
        if node.is_default_input:
            return node
    return inputs[0]


def select_loopback(nodes: Sequence[WasapiNode]) -> WasapiNode:
    """Loopback of the default output, else the first loopback endpoint."""
    loopbacks = [node for node in nodes if node.is_loopback]
    if not loopbacks:
        raise WasapiError("no WASAPI loopback device for the default output")
    outputs = [node for node in nodes if node.is_default_output and not node.is_loopback]
    if outputs:
        output_name = outputs[0].name
        for node in loopbacks:
            if output_name and (output_name in node.name or node.name in output_name):
                return node
    for node in loopbacks:
        if node.is_default_output:
            return node
    return loopbacks[0]


def node_from_info(
    info: Mapping[str, object],
    *,
    default_input: int,
    default_output: int,
) -> WasapiNode | None:
    """Build a node from a PyAudio device-info mapping. None when the index is missing."""
    index = _as_int(info.get("index"), -1)
    if index < 0:
        return None
    name = info.get("name")
    label = name.strip() if isinstance(name, str) and name.strip() else f"device-{index}"
    rate = _as_int(info.get("defaultSampleRate"), 48000)
    if rate <= 0:
        rate = 48000
    return WasapiNode(
        index,
        label,
        input_channels=max(0, _as_int(info.get("maxInputChannels"))),
        output_channels=max(0, _as_int(info.get("maxOutputChannels"))),
        is_loopback=bool(info.get("isLoopbackDevice")),
        is_default_input=index == default_input,
        is_default_output=index == default_output,
        sample_rate=rate,
    )


def pcm16_levels(raw: bytes) -> tuple[float, float]:
    """Peak and RMS of little-endian 16-bit PCM, as fractions of full scale."""
    count = len(raw) // 2
    if count <= 0:
        return (0.0, 0.0)
    peak = 0
    sum_sq = 0
    for (sample,) in struct.iter_unpack("<h", raw[: count * 2]):
        magnitude = abs(sample)
        if magnitude > peak:
            peak = magnitude
        sum_sq += sample * sample
    rms = (sum_sq / count) ** 0.5
    return (min(1.0, peak / _FULL_SCALE), min(1.0, rms / _FULL_SCALE))


class WavSink:
    """Append 16-bit PCM to a WAV file and remember the last buffer's meters."""

    def __init__(self, path: Path, channels: int, rate: int) -> None:
        if channels < 1:
            raise WasapiError(f"refusing to write {path.name} with no channels")
        if rate <= 0:
            raise WasapiError(f"refusing to write {path.name} at rate {rate}")
        path.parent.mkdir(parents=True, exist_ok=True)
        self.path = path
        self.channels = channels
        self.rate = rate
        self.peak = 0.0
        self.rms = 0.0
        self._lock = threading.Lock()
        # Kept open until stop(); a context manager would close it immediately.
        self._wave = wave.open(str(path), "wb")  # noqa: SIM115
        self._wave.setnchannels(channels)
        self._wave.setsampwidth(2)
        self._wave.setframerate(rate)
        self._closed = False

    def write(self, data: bytes) -> None:
        """Write one callback buffer. A short tail that is not a whole frame is dropped."""
        frame = self.channels * 2
        usable = len(data) - (len(data) % frame)
        if usable <= 0:
            return
        chunk = data[:usable]
        peak, rms = pcm16_levels(chunk)
        with self._lock:
            if self._closed:
                return
            self._wave.writeframes(chunk)
            self.peak = peak
            self.rms = rms

    def close(self) -> None:
        with self._lock:
            if self._closed:
                return
            self._closed = True
            self._wave.close()

    def levels(self) -> tuple[float, float]:
        with self._lock:
            return (self.peak, self.rms)


class WasapiRunning:
    """Two open streams. ``stop`` is safe to call more than once."""

    def __init__(
        self,
        session_dir: Path,
        mic_target: str,
        system_target: str,
        mic: WavSink,
        system: WavSink,
        audio: object,
        streams: list[object],
    ) -> None:
        self.session_dir = session_dir
        self.mic_target = mic_target
        self.system_target = system_target
        self._mic = mic
        self._system = system
        self._audio = audio
        self._streams = streams
        self._stopped = False
        self._lock = threading.Lock()

    def levels(self) -> Levels:
        mic_peak, mic_rms = self._mic.levels()
        system_peak, system_rms = self._system.levels()
        return Levels(mic_peak, mic_rms, system_peak, system_rms)

    def stop(self) -> None:
        with self._lock:
            if self._stopped:
                return
            self._stopped = True
            streams = list(self._streams)
        for stream in streams:
            _call(stream, "stop_stream")
            _call(stream, "close")
        self._mic.close()
        self._system.close()
        _call(self._audio, "terminate")

    def unexpected_exit(self) -> list[str]:
        with self._lock:
            if self._stopped:
                return []
            streams = list(self._streams)
        dead: list[str] = []
        labels = ("mic", "system")
        for label, stream in zip(labels, streams, strict=False):
            active = _call(stream, "is_active")
            if active is False:
                dead.append(label)
        return dead


class WasapiBackend:
    """Default microphone plus the default output's loopback.

    UNTESTED on real Windows. Device selection and WAV writing are covered by
    unit tests with fake device tables. Opening a stream is not.
    """

    name = "wasapi"

    def list_devices(self) -> list[Device]:
        nodes = _enumerate()
        mic = _optional(select_mic, nodes)
        loop = _optional(select_loopback, nodes)
        devices: list[Device] = []
        for node in nodes:
            if node.is_loopback:
                devices.append(
                    Device(
                        str(node.index),
                        node.name,
                        node.name,
                        "sink",
                        loop is not None and node.index == loop.index,
                    )
                )
            elif node.input_channels > 0:
                devices.append(
                    Device(
                        str(node.index),
                        node.name,
                        node.name,
                        "source",
                        mic is not None and node.index == mic.index,
                    )
                )
        return devices

    def defaults(self) -> tuple[str, str]:
        nodes = _enumerate()
        return (select_mic(nodes).name, select_loopback(nodes).name)

    def start(
        self,
        session_dir: Path,
        mic: str | None,
        system: str | None,
    ) -> RunningCapture:
        module = _load_module()
        nodes = _enumerate(module)
        mic_node = _resolve(nodes, mic, select_mic, "microphone")
        loop_node = _resolve(nodes, system, select_loopback, "loopback")
        session_dir.mkdir(parents=True, exist_ok=True)
        audio = _call(module, "PyAudio")
        if audio is None:
            raise WasapiError("PyAudioWPatch did not construct a PyAudio instance")
        sinks: list[WavSink] = []
        streams: list[object] = []
        try:
            mic_sink = _open_stream(module, audio, mic_node, session_dir / "mic.wav", streams)
            sinks.append(mic_sink)
            system_sink = _open_stream(
                module, audio, loop_node, session_dir / "system.wav", streams
            )
            sinks.append(system_sink)
        except Exception:
            for stream in streams:
                _call(stream, "stop_stream")
                _call(stream, "close")
            for sink in sinks:
                sink.close()
            _call(audio, "terminate")
            raise
        return WasapiRunning(
            session_dir,
            mic_node.name,
            loop_node.name,
            mic_sink,
            system_sink,
            audio,
            streams,
        )


def wasapi_backend() -> CaptureBackend:
    """Return the Windows backend.

    Constructing it does not import PyAudioWPatch. The first device listing
    or recording does, and fails with :class:`WasapiError` when the wheel is
    absent. UNTESTED on real Windows.
    """
    return WasapiBackend()


Chooser = Callable[[Sequence[WasapiNode]], WasapiNode]


def _resolve(
    nodes: Sequence[WasapiNode],
    requested: str | None,
    default: Chooser,
    label: str,
) -> WasapiNode:
    text = (requested or "").strip()
    if not text:
        return default(nodes)
    for node in nodes:
        if node.name == text or str(node.index) == text:
            return node
    raise WasapiError(f"unknown {label} device {text!r}")


def _optional(chooser: Chooser, nodes: Sequence[WasapiNode]) -> WasapiNode | None:
    try:
        return chooser(nodes)
    except WasapiError:
        return None


def _open_stream(
    module: object,
    audio: object,
    node: WasapiNode,
    path: Path,
    streams: list[object],
) -> WavSink:
    channels = node.input_channels or node.output_channels or 1
    if channels > 2:
        channels = 2
    sink = WavSink(path, channels, node.sample_rate)
    sample_format = _as_int(getattr(module, "paInt16", 8), 8)
    continue_flag = _as_int(getattr(module, "paContinue", 0), 0)

    def callback(
        in_data: bytes | None,
        frame_count: int,
        time_info: object,
        status: object,
    ) -> tuple[None, int]:
        del frame_count, time_info, status
        if isinstance(in_data, bytes):
            sink.write(in_data)
        return (None, continue_flag)

    opened = _call(
        audio,
        "open",
        format=sample_format,
        channels=channels,
        rate=node.sample_rate,
        input=True,
        input_device_index=node.index,
        frames_per_buffer=1024,
        stream_callback=callback,
    )
    if opened is None:
        sink.close()
        raise WasapiError(f"could not open WASAPI stream for {node.name}")
    streams.append(opened)
    started = _call(opened, "start_stream")
    if started is False:
        raise WasapiError(f"could not start WASAPI stream for {node.name}")
    return sink


def _enumerate(module: object | None = None) -> list[WasapiNode]:
    loaded = module if module is not None else _load_module()
    audio = _call(loaded, "PyAudio")
    if audio is None:
        raise WasapiError("PyAudioWPatch did not construct a PyAudio instance")
    try:
        return _nodes_from_audio(loaded, audio)
    finally:
        _call(audio, "terminate")


def _nodes_from_audio(module: object, audio: object) -> list[WasapiNode]:
    host_type = getattr(module, "paWASAPI", None)
    host = _call(audio, "get_host_api_info_by_type", host_type)
    if not isinstance(host, Mapping):
        raise WasapiError("WASAPI host API is not available")
    host_index = _as_int(host.get("index"), -1)
    default_input = _as_int(host.get("defaultInputDevice"), -1)
    default_output = _as_int(host.get("defaultOutputDevice"), -1)
    count = _as_int(_call(audio, "get_device_count"), 0)
    seen: dict[int, WasapiNode] = {}
    for index in range(count):
        info = _call(audio, "get_device_info_by_index", index)
        if not isinstance(info, Mapping):
            continue
        if host_index >= 0 and _as_int(info.get("hostApi"), -2) != host_index:
            continue
        node = node_from_info(info, default_input=default_input, default_output=default_output)
        if node is not None:
            seen[node.index] = node
    generator = _call(audio, "get_loopback_device_info_generator")
    if isinstance(generator, Iterable) and not isinstance(generator, (str, bytes)):
        for info in generator:
            if not isinstance(info, Mapping):
                continue
            node = node_from_info(info, default_input=default_input, default_output=default_output)
            if node is None:
                continue
            # The generator is the authority for which endpoints are loopback.
            node.is_loopback = True
            seen[node.index] = node
    return [seen[key] for key in sorted(seen)]


def _load_module() -> object:
    try:
        return importlib.import_module("pyaudiowpatch")
    except ImportError as exc:
        raise WasapiError(
            "PyAudioWPatch is not installed. On Windows run "
            "pip install 'dictaphone[windows]'. UNTESTED on real Windows."
        ) from exc


def _call(target: object, name: str, *args: object, **kwargs: object) -> object:
    method = getattr(target, name, None)
    if not callable(method):
        return None
    try:
        result: object = method(*args, **kwargs)
    except Exception as exc:
        raise WasapiError(f"WASAPI {name} failed: {exc}") from exc
    return result


def _as_int(value: object, default: int = 0) -> int:
    if isinstance(value, bool) or value is None:
        return default
    if isinstance(value, int):
        return value
    if isinstance(value, float):
        return int(value)
    if isinstance(value, str):
        try:
            return int(float(value))
        except ValueError:
            return default
    return default
