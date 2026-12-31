from types import SimpleNamespace

import numpy as np
import pytest

from ytll.asr import RATE, Listener, _loops
from ytll.text import Word, join_text, to_units


def repeat(phrase, count, step, start=0):
    return [Word(start + i * step, start + (i + 1) * step, token) for i, token in enumerate(phrase * count)]


def test_repeated_phrase_can_span_or_share_tokens():
    for tokens, step in [(["私", "が"], 95), (["私が"], 190), ([" I", " just"], 40)]:
        words = repeat(tokens, 70, step)
        assert list(_loops(words)) == [(0, len(words))]
    assert list(_loops([Word(0, 1200, "私が" * 19)])) == [(0, 1)]
    assert list(_loops(repeat(["あ、"], 5, 70))) == [(0, 5)]


def test_real_repetition_and_boundaries():
    assert not list(_loops([]))
    assert not list(_loops(repeat(["あ、"], 4, 10)))
    assert not list(_loops(repeat(["あ、"], 5, 75)))
    assert not list(_loops(repeat(["あ、"], 10, 180)))
    assert not list(_loops(repeat(["私", "が"], 12, 220)))
    assert not list(_loops(repeat([" no!"], 10, 180)))


class Decoder:
    def __init__(self, *answers):
        self.answers = iter(answers)
        self.calls = []

    def transcribe(self, samples, **options):
        self.calls.append((len(samples), options))
        answer = next(self.answers)
        if isinstance(answer, Exception):
            raise answer
        words = [SimpleNamespace(start=w.start / 1000, end=w.end / 1000, word=w.text) for w in answer]
        segment = SimpleNamespace(words=words, avg_logprob=0, no_speech_prob=0)
        return [segment], SimpleNamespace(
            language=options["language"] or "en",
            language_probability=0.95,
            duration_after_vad=len(samples) / RATE,
        )


def hear(model, seconds, scale=1.0):
    listener = Listener()
    listener._models["base"] = model
    return listener.words(np.zeros(seconds * RATE), "base", "ja-JP", scale)


def test_relisten_before_scaling_and_keep_context_only_once():
    original = [Word(0, 940, "前"), *repeat(["私", "が"], 50, 50, 1000), Word(6000, 7000, "後")]
    model = Decoder(
        original,
        [
            Word(100, 300, "前"),
            Word(600, 1100, " My"),
            Word(1300, 2200, " friends"),
            Word(5400, 5800, " matter"),
            Word(5800, 6000, "後"),
        ],
    )
    words, lang, prob = hear(model, 7, 1.5)
    assert (lang, prob) == ("ja", 0.95)
    assert words == [
        Word(0, 1410, "前"),
        Word(1500, 2100, " My"),
        Word(2400, 3750, " friends"),
        Word(8550, 9000, " matter"),
        Word(9000, 10500, "後"),
    ]
    assert model.calls[1][0] == 6100 * RATE // 1000
    assert [options["language"] for _, options in model.calls] == ["ja", None]


@pytest.mark.parametrize("again", [[], repeat(["あ"], 80, 15), RuntimeError("decoder failed")])
def test_bad_retry_is_not_displayed_or_retried(again):
    left, right = Word(0, 700, "前"), Word(3000, 3500, "後")
    model = Decoder([left, *repeat(["あ、"], 37, 50, 1000), right], again)
    assert hear(model, 4)[0] == [left, right]
    assert len(model.calls) == 2


def test_long_untranscribed_speech_after_language_switch():
    host = Word(0, 1000, "泣いてますね")
    model = Decoder([host], [Word(250, 550, " My"), Word(550, 1000, " friends")])
    words, lang, _ = hear(model, 12)
    assert words == [host, Word(1250, 1550, " My"), Word(1550, 2000, " friends")]
    assert lang == "ja"
    assert model.calls[1][0] == 11 * RATE
    assert hear(Decoder([host]), 8)[0] == [host]
    assert hear(Decoder([]), 12)[0] == []


def test_english_words_stay_readable_in_japanese_subtitles():
    words = [Word(i * 500, (i + 1) * 500, t) for i, t in enumerate([" My", " friends", " are", " here."])]
    units = to_units(words, "ja", max_ms=1000)
    assert [u.text for u in units] == ["My friends", "are here."]
    assert join_text([u.text for u in units], "ja") == "My friends are here."
    assert join_text(["泣いて", "ますね"], "ja") == "泣いてますね"


def test_translator_can_separate_a_host_and_a_reply_in_english():
    words = [
        Word(0, 700, "泣いてますね"),
        Word(700, 800, " I"),
        Word(800, 900, " just"),
        Word(900, 1200, " want"),
    ]
    assert [u.text for u in to_units(words, "ja")] == ["泣いてますね", "I just want"]
    assert join_text(["泣いてますね", "I just want"], "ja") == "泣いてますね I just want"


def test_burst_with_repeated_timestamps_and_nearby_speakers():
    burst = [
        Word(1000, 1120, "あ、"),
        Word(1760, 1940, "あ、"),
        *[Word(2100, 2100, "あ、")] * 32,
        Word(2660, 2700, "あ、"),
        Word(3120, 3580, "あ、"),
        Word(4200, 6380, "あ、"),
    ]
    model = Decoder(
        [Word(500, 1000, "いますか？"), *burst, Word(6380, 6900, "はい")],
        [
            Word(200, 700, "か"),
            Word(1400, 1900, "皆さん"),
            Word(3800, 6200, "大変ですよ"),
            Word(6080, 6480, "はい"),
        ],
    )
    assert hear(model, 9, 1.5)[0] == [
        Word(750, 1500, "いますか？"),
        Word(2550, 3300, "皆さん"),
        Word(6150, 9570, "大変ですよ"),
        Word(9570, 10350, "はい"),
    ]
    assert len(model.calls) == 2
    size, options = model.calls[1]
    assert size == (6780 - 300) * RATE // 1000
    assert options["language"] is None and options["temperature"] == 0


def test_real_repetitions_and_different_tokens_at_the_same_time_survive():
    normal = [Word(i * 180, i * 180 + 120, "あ、") for i in range(10)]
    same_time = [Word(1900, 1900, token) for token in "そうなんだ"]
    model = Decoder(normal + same_time)
    words, _, _ = hear(model, 9)
    assert [w.text for w in words] == [w.text for w in normal + same_time]
    assert all(w.end >= w.start + 60 for w in words)
    assert len(model.calls) == 1


def test_zero_length_loop_has_no_audio_to_decode_again():
    model = Decoder([Word(9000, 9000, "あ、")] * 18)
    assert hear(model, 9)[0] == []
    assert len(model.calls) == 1


def test_repair_keeps_the_language_the_viewer_specified():
    model = Decoder([Word(0, 1000, "First")], [Word(250, 550, " continue")])
    listener = Listener()
    listener._models["base"] = model
    words, lang, _ = listener.words(np.zeros(12 * RATE), "base", "en", fixed=True)
    assert lang == "en" and words[-1].text == " continue"
    assert [options["language"] for _, options in model.calls] == ["en", "en"]


def test_live_decoding_avoids_full_fallback_passes():
    listener = Listener()
    model = Decoder([Word(0, 500, "Hello")])
    listener._models["base"] = model
    listener.words(np.zeros(3 * RATE), "base", "en", live=True)
    options = model.calls[0][1]
    assert options["temperature"] == 0.0 and options["no_repeat_ngram_size"] == 8
