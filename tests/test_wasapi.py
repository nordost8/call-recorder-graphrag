"""Pure WASAPI helpers. PyAudioWPatch is not imported."""

from __future__ import annotations

import sys
import wave
from pathlib import Path

import pytest

from dictaphone.capture.wasapi import (
    WasapiError,
    WasapiNode,
    WavSink,
    node_from_info,
    pcm16_levels,
    select_loopback,
    select_mic,
    wasapi_backend,
)


def _node(
    index: int,
    name: str,
    *,
    inputs: int = 0,
    outputs: int = 0,
    loopback: bool = False,
    default_input: bool = False,
    default_output: bool = False,
) -> WasapiNode:
    return WasapiNode(
        index,
        name,
        input_channels=inputs,
        output_channels=outputs,
        is_loopback=loopback,
        is_default_input=default_input,
        is_default_output=default_output,
        sample_rate=48000,
    )


def test_import_does_not_load_pyaudiowpatch() -> None:
    assert "pyaudiowpatch" not in sys.modules
    backend = wasapi_backend()
    assert backend.name == "wasapi"
    with pytest.raises(WasapiError, match="UNTESTED on real Windows"):
        backend.list_devices()


def test_selects_default_mic_and_matching_loopback() -> None:
    nodes = [
        _node(1, "Microphone", inputs=1, default_input=True),
        _node(2, "Speakers", outputs=2, default_output=True),
        _node(3, "Headphones", outputs=2),
        _node(4, "Speakers (loopback)", inputs=2, loopback=True),
        _node(5, "Headphones (loopback)", inputs=2, loopback=True),
        _node(6, "Loopback marked default input", inputs=2, loopback=True, default_input=True),
    ]
    assert select_mic(nodes).index == 1
    assert select_loopback(nodes).index == 4


def test_loopback_falls_back_when_names_do_not_match() -> None:
    nodes = [
        _node(1, "Mic", inputs=1, default_input=True),
        _node(2, "Output", outputs=2, default_output=True),
        _node(9, "Digital Loopback", inputs=2, loopback=True),
    ]
    assert select_loopback(nodes).index == 9
    with pytest.raises(WasapiError, match="microphone"):
        select_mic([_node(9, "Only loopback", inputs=2, loopback=True)])


def test_node_from_info_reads_pyaudio_fields() -> None:
    node = node_from_info(
        {
            "index": 3,
            "name": "Mic",
            "maxInputChannels": 2,
            "maxOutputChannels": 0,
            "defaultSampleRate": 44100.0,
            "isLoopbackDevice": False,
        },
        default_input=3,
        default_output=1,
    )
    assert node is not None
    assert node.is_default_input
    assert node.sample_rate == 44100
    assert node_from_info({}, default_input=0, default_output=0) is None


def test_wav_sink_and_levels(tmp_path: Path) -> None:
    silence = b"\x00\x00" * 8
    assert pcm16_levels(silence) == (0.0, 0.0)
    full = (32767).to_bytes(2, "little", signed=True)
    peak, _rms = pcm16_levels(full)
    assert peak == pytest.approx(32767 / 32768.0)

    path = tmp_path / "mic.wav"
    sink = WavSink(path, 1, 16000)
    frame = (8000).to_bytes(2, "little", signed=True) * 4
    sink.write(frame + b"\x00")  # odd tail byte is dropped
    sink.close()
    with wave.open(str(path), "rb") as handle:
        assert handle.getnchannels() == 1
        assert handle.getframerate() == 16000
        assert handle.getnframes() == 4
    assert sink.levels()[0] == pytest.approx(8000 / 32768.0)
