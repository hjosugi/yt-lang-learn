"""Speech recognition on this machine (faster-whisper on the CPU)."""

from __future__ import annotations

import subprocess
import threading
from pathlib import Path

from .db import data_dir
from .text import Word, base_lang
from .timing import key

RATE = 16000
SLOT_MS = 30_000  # recorded videos are listened to in slots of this length
MARGIN_MS = 1_500  # heard on both sides of a slot so that words on the edge are not cut


def read_pcm(path: Path, start_ms: int, length_ms: int):
    """Part of an audio file as the float samples Whisper wants."""
    import numpy as np

    done = subprocess.run(
        ["ffmpeg", "-v", "error", "-nostdin", "-ss", f"{start_ms / 1000:.3f}", "-t", f"{length_ms / 1000:.3f}",
         "-i", str(path), "-vn", "-ac", "1", "-ar", str(RATE), "-f", "s16le", "-"],
        capture_output=True,
        timeout=120,
    )  # fmt: skip
    if done.returncode != 0:
        raise RuntimeError("ffmpeg: " + done.stderr.decode(errors="replace").strip()[-200:])
    return from_s16(np.frombuffer(done.stdout, dtype="<i2"))


def from_s16(samples):
    return samples.astype("float32") / 32768


FAST, EXACT = "base", "small"  # about 8 and 3 times faster than speech on a 6-core laptop
COMFORT_MS = 60_000


def choose_model(setting: str, lead_ms: int) -> str:
    """'auto' catches up with the fast model and uses the exact one once it is well ahead."""
    if setting != "auto":
        return setting
    return EXACT if lead_ms >= COMFORT_MS else FAST


def _loops(words: list[Word]):
    """Identical tokens with five starts in under 300 ms, not ordinary repeated speech."""
    first = 0
    while first < len(words):
        token = key(words[first].text)
        stop = first + 1
        while (
            stop < len(words)
            and words[stop].start - words[stop - 1].end < 700
            and key(words[stop].text) == token
        ):
            stop += 1
        if token and any(words[i].start - words[i - 4].start < 300 for i in range(first + 4, stop)):
            yield first, stop
        first = stop


def _decode(model, samples, language, *, retry=False):
    segments, info = model.transcribe(
        samples,
        # Temperature fallback is costly on music. On a shorter retry one pass suffices.
        temperature=0.0 if retry else [0.0, 0.4],
        language=language,
        beam_size=1,
        vad_filter=True,
        word_timestamps=True,
        condition_on_previous_text=False,
    )
    words = [
        Word(round(word.start * 1000), round(word.end * 1000), word.word)
        for segment in segments
        if not (segment.no_speech_prob > 0.8 and segment.avg_logprob < -1)
        for word in segment.words or []
    ]
    return words, info


def _recover(model, samples, language, words):
    # A decoder loop can replace several seconds of real dialogue. Listen again
    # with a little context, keeping the surrounding words and their exact times.
    for first, stop in reversed(list(_loops(words))):
        start = words[first].start
        end = words[stop - 1].end
        offset = max(0, start - 700)
        clip = samples[offset * RATE // 1000 : (end + 400) * RATE // 1000]
        retry = []
        if end > start and len(clip):
            retry, _ = _decode(model, clip, language, retry=True)
        heard = [
            Word(max(start, offset + w.start), min(end, offset + w.end), w.text)
            for w in retry
            if start <= offset + (w.start + w.end) // 2 < end
        ]
        if not heard or any(_loops(heard)):
            # Don't turn one uncertain sound into dozens of words for the translator.
            heard = [Word(start, end, words[first].text)]
        words[first:stop] = heard


class Listener:
    """Loads each model on first use and transcribes one piece at a time."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._models: dict = {}

    def _load(self, model: str) -> None:
        if model not in self._models:
            from faster_whisper import WhisperModel

            self._models[model] = WhisperModel(
                model, device="cpu", compute_type="int8", cpu_threads=6,
                download_root=str(data_dir() / "models"),
            )  # fmt: skip

    def warm(self, model: str) -> None:
        """Load a model while the sound is still being fetched. A failure is reported by `words`."""
        try:
            with self._lock:
                self._load(model)
        except Exception:
            pass

    def words(self, samples, model: str, lang: str = "", scale: float = 1.0) -> tuple[list[Word], str, float]:
        """Words with times in ms from the start of `samples`; `scale` is the playback rate."""
        with self._lock:
            self._load(model)
            decoder = self._models[model]
            words, info = _decode(decoder, samples, base_lang(lang) or None)
            _recover(decoder, samples, info.language, words)
            timed = []
            for word in words:
                start = round(word.start * scale)
                timed.append(Word(start, max(round(word.end * scale), start + 60), word.text))
            return timed, info.language, info.language_probability
