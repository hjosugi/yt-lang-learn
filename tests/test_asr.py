from types import SimpleNamespace

import pytest

from ytll.asr import RATE, Listener
from ytll.text import Word


class Decoder:
    """Whisper word timestamps are in seconds, relative to each input clip."""

    def __init__(self, *results):
        self.results = iter(results)
        self.calls = []

    def transcribe(self, samples, **options):
        self.calls.append((samples, options))
        words = [
            SimpleNamespace(start=a / 1000, end=b / 1000, word=text) for a, b, text in next(self.results)
        ]
        segment = SimpleNamespace(no_speech_prob=0.1, avg_logprob=-0.5, words=words)
        return [segment], SimpleNamespace(language="ja", language_probability=0.95)


def listen(decoder, scale=1):
    listener = Listener()
    listener._models["base"] = decoder
    return listener.words(range(9 * RATE), "base", scale=scale)


def test_relisten_to_dense_repetition_without_repeating_context():
    # A five-second burst with many identical timestamps. The retry also
    # hears the previous and next speaker, who must stay in their own slots.
    burst = (
        [(1000, 1120, "あ、"), (1760, 1940, "あ、")]
        + [(2100, 2100, "あ、")] * 32
        + [(2660, 2700, "あ、"), (3120, 3580, "あ、"), (4200, 6380, "あ、")]
    )
    decoder = Decoder(
        [(500, 1000, "いますか？"), *burst, (6380, 6900, "はい")],
        [(200, 700, "か"), (1400, 1900, "皆さん"), (3800, 6200, "大変ですよ"), (6080, 6480, "はい")],
    )
    words, lang, sure = listen(decoder, scale=1.5)
    assert (lang, sure) == ("ja", 0.95)
    assert words == [
        Word(750, 1500, "いますか？"),
        Word(2550, 3300, "皆さん"),
        Word(6150, 9570, "大変ですよ"),
        Word(9570, 10350, "はい"),
    ]
    assert len(decoder.calls) == 2
    clip, options = decoder.calls[1]
    assert clip == range(300 * 16, 6780 * 16)
    assert options["language"] == "ja" and options["temperature"] == 0


def test_real_repetitions_and_different_tokens_at_the_same_time_survive():
    normal = [(i * 180, i * 180 + 120, "あ、") for i in range(10)]
    same_time = [(1900, 1900, token) for token in "そうなんだ"]
    decoder = Decoder(normal + same_time)
    words, _, _ = listen(decoder)
    assert [w.text for w in words] == [text for _, _, text in normal + same_time]
    assert all(w.end >= w.start + 60 for w in words)
    assert len(decoder.calls) == 1


@pytest.mark.parametrize("retry", [[], [(0, 100, " ah,")] * 12])
def test_failed_retry_keeps_one_sound_and_stops(retry):
    decoder = Decoder([(0, 20, " Ah,")] + [(20, 500, " ah")] * 8, retry)
    words, _, _ = listen(decoder)
    assert words == [Word(0, 500, " Ah,")]
    assert len(decoder.calls) == 2


def test_zero_length_loop_has_no_audio_to_decode_again():
    decoder = Decoder([(9000, 9000, "あ、")] * 18)
    words, _, _ = listen(decoder)
    assert words == [Word(9000, 9060, "あ、")]
    assert len(decoder.calls) == 1
