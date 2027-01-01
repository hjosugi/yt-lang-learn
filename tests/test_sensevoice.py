"""Use fake decoders, temporary model files and a private database. No uploads or downloads."""

import random
from threading import Event
from types import SimpleNamespace

import numpy as np
import pytest

from ytll import sensevoice, speakers, speech_usage
from ytll.asr import RATE
from ytll.db import Store
from ytll.engine import Engine
from ytll.text import Word, join_words

VID = "aaaaaaaaaaa"


def result(tokens, times=None, event="<|Speech|>"):
    if times is None:
        times = [i * 0.1 for i in range(len(tokens))]
    return SimpleNamespace(tokens=tokens, timestamps=times, text="".join(tokens), event=event)


def test_reassemble_words_contractions_digits_and_end_before_silence():
    got = sensevoice._words(result(["We", "'", "re", " count", "ing", " ", "2", "5", "."]), "en", 4000)
    assert [w.text for w in got] == ["We're", " counting", " 25."]
    assert [w.start for w in got] == [0, 300, 600]
    assert got[1].end == 600 and 700 < got[-1].end < 1200
    jp = sensevoice._words(result(["今", " ", "は", " ", " inter", "net", " time", "。"]), "ja", 700)
    assert join_words(jp, "ja") == "今は internet time。"
    assert jp[-1].end == 700
    assert sensevoice._words(result(["。"]), "ja", 1000) == []


@pytest.mark.parametrize("times", [[1], [0.1, 0.01], [0, 2], [0, float("nan")], [0, 0]])
def test_reject_invalid_timestamps(times):
    with pytest.raises(ValueError):
        sensevoice._words(result(["First", " second"], times), "en", 2000)


class Decoder:
    def __init__(self, answer):
        self.result = answer

    def create_stream(self):
        return self

    def accept_waveform(self, rate, samples):
        assert rate == RATE and len(samples) >= RATE

    def decode_stream(self, stream):
        assert stream is self


def test_music_tag_does_not_discard_real_speech():
    samples = np.zeros(RATE)
    model = Decoder(result(["The", "."], event="<|BGM|>"))
    assert sensevoice._decode(model, samples, "en", 2000) == []
    assert sensevoice._decode(model, samples, "en", 6400)[0].text == "The."
    model.result = result(["Hey", " there", "!"], event="<|BGM|>")
    assert join_words(sensevoice._decode(model, samples, "en", 1000), "en") == "Hey there!"
    model.result = result([" he"] * 6, [0.05 * n for n in range(6)])
    assert sensevoice._decode(model, samples, "en", RATE) is None


def test_empty_silence_and_noise_do_not_load_a_model(tmp_path, monkeypatch):
    monkeypatch.setenv("YTLL_HOME", str(tmp_path))
    model = sensevoice.SenseVoice()
    for signal in (np.zeros(0), np.zeros(RATE), np.random.default_rng(325).normal(0, 0.02, 4 * RATE)):
        assert model.words(signal.astype("f"), "en") == []
    assert model._download is None and not model._model


def test_model_preparation_is_nonblocking_and_failed_download_has_backoff(tmp_path, monkeypatch):
    import faster_whisper.vad as vad

    monkeypatch.setenv("YTLL_HOME", str(tmp_path))
    monkeypatch.setattr(vad, "get_speech_timestamps", lambda *a: [{"start": 0, "end": RATE}])
    model = sensevoice.SenseVoice()
    releases = Event()
    calls = []

    def install():
        calls.append("install")
        assert releases.wait(timeout=5)
        if len(calls) == 1:
            raise OSError("offline")

    monkeypatch.setattr(sensevoice, "install", install)
    loads = []

    def load(folder, lang):
        loads.append(lang)
        return Decoder(result(["One"]))

    monkeypatch.setattr(sensevoice, "_load", load)
    samples = np.ones(RATE)
    assert model.words(samples, "en") is None
    first = model._download
    assert model.words(samples, "en") is None and first is model._download
    releases.set()
    first.join(5)
    assert model.words(samples, "en") is None and calls == ["install"]
    model._retry_at = 0
    assert model.words(samples, "en") is None
    model._download.join(5)
    for lang in ("en", "en", "ja", "en"):
        assert model.words(samples, lang)[0].text == "One"
    assert loads == ["en", "ja", "en"] and len(calls) == 2
    model._model.result = result(["Bad"], [5])
    assert model.words(samples, "en") is None
    assert model._model is None and model._retry_at > 0


@pytest.fixture
def store(tmp_path, monkeypatch):
    monkeypatch.setenv("YTLL_HOME", str(tmp_path))
    db = Store()
    db.touch_video(VID)
    db.set_video(VID, live="is_live", lang="en-US")
    db.update_settings({"ai": "off", "speakers": "off"})
    yield db
    db.close()


def test_auto_uses_real_word_times_and_charges_only_one_local_pass_per_packet(store, monkeypatch):
    engine = Engine(store)
    answers = iter([[Word(100, 300, " Hi!")], None, []])
    monkeypatch.setattr(engine.listener._sensevoice, "words", lambda s, lang: next(answers))
    original = engine.listener.words

    def listen(s, model, *args, **kwargs):
        if model == "base":
            return [Word(50, 300, "Fallback")], "en", 1
        return original(s, model, *args, **kwargs)

    monkeypatch.setattr(engine.listener, "words", listen)
    for t in (1000, 1000, 3000, 5000):
        engine.listen_live(VID, t, 1.5, bytes(RATE * 2))
    assert store.tuples("SELECT start,end,token,source FROM word_times ORDER BY start") == [
        (1150, 1450, "Hi!", "sensevoice"),
        (3050, 3300, "Fallback", "whisper"),
    ]
    assert store.video(VID)["source"] == "live"
    assert speech_usage.usage(store)["today"]["local_seconds"] == 3
    assert speech_usage.usage(store)["today"]["calls"] == 0


def test_auto_only_changes_known_english_and_japanese_live_speech(store, monkeypatch):
    engine = Engine(store)
    seen = []

    def listen(s, model, lang, rate, **kw):
        seen.append((model, lang, kw["live"]))
        return [], lang, 1

    monkeypatch.setattr(engine.listener, "words", listen)
    for t, (lang, mode) in enumerate(
        [("", "auto"), ("de", "auto"), ("ja", "auto"), ("en", "small"), ("ja", "tiny"), ("en", "base")]
    ):
        store.set_video(VID, lang=lang)
        store.update_settings({"asr_model": mode})
        engine.listen_live(VID, 1000 * t, 1, bytes(RATE * 2))
    engine._recognize(store.video(VID), [0], "small")
    assert seen == [
        ("base", "", True),
        ("base", "de", True),
        ("sensevoice", "ja", True),
        ("small", "en", True),
        ("tiny", "ja", True),
        ("base", "en", True),
        ("small", "en", False),
    ]


def test_overlapping_voices_never_teach_a_mixed_voice():
    assert speakers._solo([(0, 1000, 0), (200, 800, 1), (600, 1200, 2)]) == [[0, 200, 0], [1000, 1200, 2]]
    assert not speakers._solo([(0, 2000, 0), (0, 2000, 1)])
    rng = random.Random(20270101)
    for _ in range(300):
        spans = [(rng.randrange(60), rng.randrange(60), rng.randrange(5)) for _ in range(rng.randrange(40))]
        found = speakers._solo(spans)
        for pos in range(60):
            active = {v for a, b, v in spans if a <= pos < b}
            assert [v for a, b, v in found if a <= pos < b] == (list(active) if len(active) == 1 else [])
