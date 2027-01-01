"""Check the measurement itself with invented data, no model, recording or network."""

import shutil
from zipfile import ZipFile

import numpy as np
import pytest

from scripts import check_live_speech as check
from ytll.asr import RATE


def test_word_matches_are_local_and_never_credit_one_word_to_both_speakers():
    ref = [(100, 300, "A", "yes"), (200, 400, "B", "yes"), (2000, 2200, "B", "no")]
    hyp = [(220, 420, "Yes!", "sensevoice"), (4500, 4700, "no", "sensevoice")]
    assert check.match_words(ref, hyp) == {1}
    assert check.match_words(ref, hyp, tolerance=19) == set()
    assert check.match_words(ref, hyp, tolerance=20) == {1}
    assert check.match_words(ref, hyp + [(110, 310, "YES", "whisper")]) == {0, 1}
    assert not check.match_words(ref, [])
    assert not check.match_words([], hyp)


def test_annotation_uses_word_midpoint_within_half_open_interval(tmp_path):
    with ZipFile(tmp_path / "sample.zip", "w") as archive:
        for speaker in "ABCD":
            archive.writestr(
                f"words/demo.{speaker}.words.xml",
                """<root>
                    <w starttime="0.9" endtime="1.1">It's</w>
                    <w starttime="1.2" endtime="1.2">skip</w>
                    <w starttime="1.2" endtime="1.4" punc="true">skip</w>
                    <w starttime="1.9" endtime="2.1">later</w>
                    </root>""",
            )
    with ZipFile(tmp_path / "sample.zip") as archive:
        assert check.annotated(archive, "demo", 1000, 1000) == [(-100, 100, s, "its") for s in "ABCD"]


@pytest.mark.skipif(not shutil.which("node"), reason="Node needed to run the extension recorder")
def test_packetization_matches_capture_limits_and_pcm():
    assert list(check.packets(np.array([], dtype="f"))) == []
    assert list(check.packets(np.zeros(RATE * 5))) == []
    assert list(check.packets(np.ones(19 * 800))) == []
    assert list(check.packets(np.ones(RATE))) == [(0, b"\xff\x7f" * RATE)]
    wave = np.concatenate([np.full(2 * RATE, -1.1), np.zeros(RATE), np.full(5 * RATE, 0.125)])
    chunks = list(check.packets(wave))
    assert [(t, len(b)) for t, b in chunks] == [(0, 76800), (2400, 128000), (6400, 51200)]
    assert b"".join(b for _, b in chunks) == (np.clip(wave, -1, 1) * 32767).astype("<i2").tobytes()


@pytest.mark.skipif(not shutil.which("node"), reason="Node needed to run the extension recorder")
def test_random_levels_and_pauses_preserve_video_time():
    rng = np.random.default_rng(20270101)
    levels = rng.choice([0, 0.005, 0.0065, 0.1, 1.1, -0.1], size=120)
    wave = np.repeat(levels, rng.integers(1, 90, len(levels)) * 800).astype("<f4")
    expected = (np.clip(wave, -1, 1).astype("d") * 32767).astype("<i2").tobytes()
    end = 0
    blocks = list(check.packets(wave))
    assert len(blocks) > 20
    for ms, pcm in blocks:
        start = ms * RATE * 2 // 1000
        assert start >= end
        end = start + len(pcm)
        assert expected[start:end] == pcm
