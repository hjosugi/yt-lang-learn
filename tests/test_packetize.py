"""The extension's recorder cuts captured sound at pauses without moving it in time."""

import shutil
import struct
import subprocess
from pathlib import Path

import numpy as np
import pytest

from ytll.asr import RATE

pytestmark = pytest.mark.skipif(not shutil.which("node"), reason="Node needed to run the extension recorder")


def packets(samples):
    padded = np.pad(samples, (0, -len(samples) % 800))
    output = subprocess.check_output(
        ["node", str(Path(__file__).with_name("packetize.cjs"))], input=padded.astype("<f4").tobytes()
    )
    at = 0
    while at < len(output):
        start, count = struct.unpack_from("<II", output, at)
        at += 8
        pcm = output[at : at + count]
        assert len(pcm) == count and 2 * RATE <= count <= 8 * RATE
        yield start, pcm
        at += count


def test_packetization_matches_capture_limits_and_pcm():
    assert list(packets(np.array([], dtype="f"))) == []
    assert list(packets(np.zeros(RATE * 5))) == []
    assert list(packets(np.ones(19 * 800))) == []
    assert list(packets(np.ones(RATE))) == [(0, b"\xff\x7f" * RATE)]
    wave = np.concatenate([np.full(2 * RATE, -1.1), np.zeros(RATE), np.full(5 * RATE, 0.125)])
    chunks = list(packets(wave))
    assert [(t, len(b)) for t, b in chunks] == [(0, 76800), (2400, 128000), (6400, 51200)]
    assert b"".join(b for _, b in chunks) == (np.clip(wave, -1, 1) * 32767).astype("<i2").tobytes()


def test_random_levels_and_pauses_preserve_video_time():
    rng = np.random.default_rng(20270101)
    levels = rng.choice([0, 0.005, 0.0065, 0.1, 1.1, -0.1], size=120)
    wave = np.repeat(levels, rng.integers(1, 90, len(levels)) * 800).astype("<f4")
    expected = (np.clip(wave, -1, 1).astype("d") * 32767).astype("<i2").tobytes()
    end = 0
    blocks = list(packets(wave))
    assert len(blocks) > 20
    for ms, pcm in blocks:
        start = ms * RATE * 2 // 1000
        assert start >= end
        end = start + len(pcm)
        assert expected[start:end] == pcm
