"""Local English/Japanese tab captions. Only the model files cross the network."""

from __future__ import annotations

import logging
import math
import threading
import time

from . import localmt
from .asr import RATE, _loops
from .db import data_dir
from .text import Word

MODEL = "csukuangfj/sherpa-onnx-sense-voice-zh-en-ja-ko-yue-2024-07-17"
REVISION = "2365baeacb507f821a0c8120fcee3d484dba7a07"
FILES = {
    "tokens.txt": "f449eb28dc567533d7fa59be34e2abca8784f771850c78a47fb731a31429a1dc",
    "model.int8.onnx": "c71f0ce00bec95b07744e116345e33d8cbbe08cef896382cf907bf4b51a2cd51",
}
RETRY_SECONDS = 300
_log = logging.getLogger(__name__)


def model_dir():
    return data_dir() / "models" / "sensevoice" / REVISION


def install():
    folder = model_dir()
    for name, digest in FILES.items():
        localmt.download(f"https://huggingface.co/{MODEL}/resolve/{REVISION}/{name}", folder / name, digest)
    return folder


def _load(folder, lang):
    import sherpa_onnx

    return sherpa_onnx.OfflineRecognizer.from_sense_voice(
        model=str(folder / "model.int8.onnx"),
        tokens=str(folder / "tokens.txt"),
        language=lang,
        use_itn=True,
        num_threads=4,
    )


def _words(result, lang, duration):
    """Convert CTC token starts to timed words. A token can be just a space or a suffix."""
    parts = []
    space = False
    last = 0
    for token, seconds in zip(result.tokens, result.timestamps, strict=True):
        start = round(seconds * 1000)
        if start < last or start > duration:
            raise ValueError("Invalid token time")
        last = start
        space = space or token.startswith(" ")
        text = token.strip()
        if not text:
            continue
        punctuation = not any(c.isalnum() for c in text)
        if punctuation and not parts:
            continue
        # Keep English subwords, contractions and numbers together. A Japanese
        # character has its own timestamp even without a preceding space.
        if parts and (
            punctuation or (not space and (lang == "en" or text.isascii() and parts[-1][2].isascii()))
        ):
            first, end, previous = parts[-1]
            parts[-1] = (first, end if punctuation else start, previous + text)
        else:
            parts.append((start, start, (" " if space and text.isascii() else "") + text))
        space = False
    if not parts and any(c.isalnum() for c in result.text):
        raise ValueError("Missing token times")
    words = []
    for i, (start, last, text) in enumerate(parts):
        limit = parts[i + 1][0] if i + 1 < len(parts) else duration
        if limit <= start:
            raise ValueError("Overlapping token times")
        # Don't stretch a word across a pause. The final punctuation can be
        # several seconds after the last spoken token.
        end = min(limit, last + min(1000, max(240, 90 * len(text.strip()))))
        words.append(Word(start, end, text))
    return words


def _decode(model, samples, lang, speech_samples):
    stream = model.create_stream()
    stream.accept_waveform(RATE, samples)
    model.decode_stream(stream)
    result = stream.result
    # The BGM tag also occurs throughout real speech over music. Reject only
    # isolated fragments with little voice activity, never a whole tagged song.
    if result.event == "<|BGM|>" and speech_samples < RATE * 0.4:
        if sum(c.isalnum() for c in result.text) <= 3:
            return []
    words = _words(result, lang, math.ceil(len(samples) * 1000 / RATE))
    return None if any(_loops(words)) else words


class SenseVoice:
    """The listener serializes decode calls. Don't make a live packet wait for the download."""

    def __init__(self):
        self._model = None
        self._lang = ""
        self._ready = False
        self._retry_at = 0.0
        self._download = None

    def _install(self):
        try:
            install()
            self._ready = True
        except Exception:
            self._failed()

    def _failed(self):
        self._retry_at = time.monotonic() + RETRY_SECONDS
        _log.warning("SenseVoice unavailable, using Whisper", exc_info=True)

    def _prepare(self):
        if self._download and self._download.is_alive():
            return False
        if all(localmt._verified(model_dir() / name, digest) for name, digest in FILES.items()):
            self._ready = True
            return True
        self._download = threading.Thread(target=self._install, name="sensevoice-download", daemon=True)
        self._download.start()
        return False

    def words(self, samples, lang):
        """An empty list is a successful silence. None requests Whisper for this same packet."""
        if time.monotonic() < self._retry_at:
            return None
        if not len(samples):
            return []
        try:
            from faster_whisper.vad import VadOptions, get_speech_timestamps

            spans = get_speech_timestamps(samples, VadOptions(speech_pad_ms=0, min_silence_duration_ms=200))
            if not spans:
                return []
            if not self._ready and not self._prepare():
                return None
            if self._model is None or self._lang != lang:
                self._model = None
                self._model = _load(model_dir(), lang)
                self._lang = lang
            speech_samples = sum(s["end"] - s["start"] for s in spans)
            return _decode(self._model, samples, lang, speech_samples)
        except Exception:
            self._model = None
            self._ready = False
            self._failed()
            return None
