"""Speech recognition on this machine (SenseVoice and faster-whisper on the CPU)."""

from __future__ import annotations

import re
import subprocess
import threading
from pathlib import Path

from .db import data_dir
from .text import Unit, Word, base_lang
from .timing import key

RATE = 16000
SAMPLE_BYTES = 2  # signed 16-bit mono PCM
PCM_BYTES_PER_SECOND = RATE * SAMPLE_BYTES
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


# Whisper may spell the same phrase as one token or several, even within one run.
_REPEAT = re.compile(r"(.{1,12}?)\1{4,}")


def _runs(words: list[Word] | list[Unit]):
    letters = [key(w.text) for w in words]
    owner = [i for i, token in enumerate(letters) for _ in token]
    for match in _REPEAT.finditer("".join(letters)):
        size = len(match[1])
        yield (
            owner[match.start()],
            owner[match.end() - 1] + 1,
            match[1],
            owner[match.start() : match.end() : size],
        )


def _interval(phrase: str) -> int:
    return 150 if len(phrase) == 1 or phrase.isascii() else 300


def cached_loop(units: list[Unit]) -> tuple[int, int] | None:
    """Stored captions lack individual timestamps. Require a long run across lines."""
    for first, after, phrase, copies in _runs(units):
        if len(copies) < 20 or after - first < 2:
            continue
        start, end = units[first].start, units[after - 1].end
        if end - start < len(copies) * _interval(phrase):
            return start, end
    return None


def _loops(words: list[Word]):
    """Half-open word ranges where the decoder repeated a phrase faster than speech."""
    for first, after, phrase, copies in _runs(words):
        starts = [words[i].start for i in copies]
        # Look for piled-up timestamps, or a sustained flood like 私が × 70.
        # A speaker really can say あ ten times at 180 ms intervals.
        burst = any(t - starts[i] < 300 for i, t in enumerate(starts[4:]))
        duration = words[after - 1].end - words[first].start
        flood = len(starts) >= 10 and duration < len(starts) * _interval(phrase)
        if (after - first > 1 and burst) or flood:
            yield first, after


def _decode(model, samples, lang=None, *, retry=False, live=False):
    segments, info = model.transcribe(
        samples,
        # Avoid a second full decode on music or uncertain live audio.
        # _repair still checks individual repetitions and dropped phrases.
        temperature=0.0 if retry or live else [0.0, 0.4],
        language=lang,
        beam_size=2 if retry else 1,
        no_repeat_ngram_size=8 if retry or live else 0,
        vad_filter=True,
        word_timestamps=True,
        condition_on_previous_text=False,
    )
    words = []
    for segment in segments:
        if segment.no_speech_prob > 0.8 and segment.avg_logprob < -1:
            continue  # invented text over music or silence
        for word in segment.words or []:
            words.append(Word(round(word.start * 1000), round(word.end * 1000), word.word))
    return words, info


def _repair(model, samples, words, info, fixed_lang=None):
    """Retry only broken audio, without forcing the language of the previous speaker."""
    duration = len(samples) * 1000 // RATE
    spans = list(_loops(words))
    # Sometimes the decoder simply stops when the speaker switches language.
    # Even if all earlier audio were speech, VAD still heard at least 8 s more.
    if (
        words
        and (not spans or spans[-1][1] < len(words))
        and info.duration_after_vad * 1000 - words[-1].end >= 8000
    ):
        spans.append((len(words), len(words)))
    if not spans:
        return words

    result = []
    cursor = 0
    for attempt, (first, after) in enumerate(spans):
        result.extend(words[cursor:first])
        cursor = after
        start = words[first].start if first < len(words) else words[-1].end
        end = words[after - 1].end if after < len(words) else duration
        # Brief repeats need context. On a long answer keep the host's voice
        # out of language detection. Bound the extra work per audio chunk.
        if attempt >= 2 or end <= start:
            continue
        offset = max(0, start - 700) if end - start < 8000 else start
        clip = samples[offset * RATE // 1000 : (end + 400) * RATE // 1000]
        try:
            retry, _ = _decode(model, clip, fixed_lang, retry=True)
        except (RuntimeError, ValueError):
            # An optional second pass must not take down the rest of the slot.
            continue
        if any(_loops(retry)):
            continue
        for word in retry:
            left, right = offset + word.start, offset + word.end
            if start <= (left + right) // 2 < end:
                result.append(Word(max(start, left), min(end, right), word.text))
    return result + words[cursor:]


class Listener:
    """Loads each model on first use and transcribes one piece at a time."""

    def __init__(self) -> None:
        from .sensevoice import SenseVoice

        self._lock = threading.Lock()
        self._models: dict = {}
        self._sensevoice = SenseVoice()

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

    def words(
        self, samples, model: str, lang: str = "", scale: float = 1.0, *, fixed=False, live=False
    ) -> tuple[list[Word], str, float] | None:
        """Words with times in ms from the start of `samples`; `scale` is the playback rate."""
        with self._lock:
            if model == "sensevoice":
                language = base_lang(lang)
                words = self._sensevoice.words(samples, language)
                if words is None:
                    return None
                # Language is already known, either from the video or the viewer.
                return (
                    [Word(round(w.start * scale), round(w.end * scale), w.text) for w in words],
                    language,
                    1.0,
                )
            self._load(model)
            engine = self._models[model]
            words, info = _decode(engine, samples, base_lang(lang) or None, live=live)
            words = _repair(engine, samples, words, info, base_lang(lang) if fixed else None)
            scaled = []
            for word in words:
                start, end = round(word.start * scale), round(word.end * scale)
                scaled.append(Word(start, max(end, start + 60), word.text))
            return scaled, info.language, info.language_probability
