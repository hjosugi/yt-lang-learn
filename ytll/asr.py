"""Speech recognition on this machine (faster-whisper on the CPU)."""

from __future__ import annotations

import subprocess
import threading
from pathlib import Path

from .db import data_dir
from .text import Word, base_lang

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
            segments, info = self._models[model].transcribe(
                samples,
                # One more try when the first makes no sense. The usual five cost up to ten times as
                # long on music or several voices at once, and found no more words there.
                temperature=[0.0, 0.4],
                language=base_lang(lang) or None,
                beam_size=1,
                vad_filter=True,
                word_timestamps=True,
                condition_on_previous_text=False,
            )
            words = []
            for segment in segments:
                if segment.no_speech_prob > 0.8 and segment.avg_logprob < -1:
                    continue  # invented text over music or silence
                for word in segment.words or []:
                    start, end = (round(t * 1000 * scale) for t in (word.start, word.end))
                    words.append(Word(start, max(end, start + 60), word.word))
            return words, info.language, info.language_probability
