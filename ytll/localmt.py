"""Fast English → Japanese preview. No transcript or user data goes to the model host."""

from __future__ import annotations

import hashlib
import re
import tempfile
import threading
from collections import OrderedDict
from pathlib import Path
from urllib.request import urlopen

from . import spoken
from .ai import AIError
from .db import data_dir
from .errors import log
from .text import Unit, base_lang

# FuguMT by staka, CT2 conversion by jkawamoto. Weights are downloaded separately.
MODEL = "jkawamoto/fugumt-en-ja-ct2"
REVISION = "5bdad25200fcf251bbf019a6ee613002df52869b"
FILES = {
    "config.json": "8f6496adfc930cbfecbe8281112197705c488fab47d34b4829b06d7f478909af",
    "model.bin": "4c05943b9c91597e52600e4dbd8ece8388ee804da97a782bd1ea91aef93e2104",
    "shared_vocabulary.json": "a884fccf9738a2989fbd873757970ab46c4ab9a642d0e0c52ca589bfc6a6e164",
    "source.spm": "92fcbf6449e47457866ec98891dab09ef625e57d9637fe3fdbbe44fc1a365b6d",
    "target.spm": "92fcbf6449e47457866ec98891dab09ef625e57d9637fe3fdbbe44fc1a365b6d",
}
_lock = threading.Lock()


def supports(source: str, target: str) -> bool:
    return base_lang(source) == "en" and base_lang(target) == "ja"


def model_dir() -> Path:
    return data_dir() / "models" / "fugumt" / REVISION


def _verified(path: Path, digest: str) -> bool:
    if not path.is_file():
        return False
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest() == digest


def download(url: str, path: Path, digest: str) -> Path:
    """Fetch one model file, unless the same file is already there."""
    if _verified(path, digest):
        return path
    path.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=path.parent) as temp:
        dest = Path(temp) / path.name
        with urlopen(url, timeout=60) as response, dest.open("wb") as handle:
            while chunk := response.read(1024 * 1024):
                handle.write(chunk)
        if not _verified(dest, digest):
            raise AIError(f"モデルの照合に失敗しました ({path.name})")
        dest.replace(path)
    return path


def installed() -> bool:
    return all((model_dir() / name).is_file() for name in FILES)


def install() -> Path:
    folder = model_dir()
    with _lock:
        for name, digest in FILES.items():
            download(f"https://huggingface.co/{MODEL}/resolve/{REVISION}/{name}", folder / name, digest)
    return folder


def _two_lines(text):
    pieces = [part.strip() for part in re.split(r"[|｜]", text)]
    return pieces if len(pieces) == 2 and all(p and p != "⁇" for p in pieces) else None


class Japanese:
    """Reuse one CPU translator. Keep every source line and its exact time."""

    def __init__(self) -> None:
        self.model = None
        self._loading = threading.Lock()
        self._cache = OrderedDict()
        self._cache_lock = threading.Lock()

    def warm(self) -> None:
        """Load the model while subtitles are still on their way. A failure is reported when translating."""
        # Fetching a video alone must not trigger a large download (it could have bilingual captions).
        if self.model is not None or self._loading.locked():
            return
        try:
            if installed():
                self._load()
        except Exception:
            pass

    def _load(self) -> None:
        with self._loading:
            if self.model is None:
                self._load_model()

    def _load_model(self) -> None:
        import ctranslate2
        import sentencepiece as sp

        folder = install()
        self.source = sp.SentencePieceProcessor(model_file=str(folder / "source.spm"))
        self.target = sp.SentencePieceProcessor(model_file=str(folder / "target.spm"))
        self.model = ctranslate2.Translator(str(folder), device="cpu", compute_type="int8", intra_threads=4)

    def nearby(self, units, previous=None):
        """FuguMT has no chat history. Pair short adjacent sentences, keeping both clocks."""
        packs = []
        result = {}
        left = previous
        for unit in units:
            adjacent = left and 0 <= unit.start - left.end <= 2500
            direct = spoken.reply(unit.text, left.text[-128:] if adjacent else "")
            if direct:
                result[unit] = direct
            elif packs and len(packs[-1]) == 1 and packs[-1][0] == left and self._pair(left, unit):
                packs[-1].append(unit)
            elif (
                left is previous
                and adjacent
                and self._pair(left, unit)
                and (
                    len(units) == 1
                    or left.text.endswith("?")
                    or re.match(r"^(?:it|that|this|he|she|they)\b", unit.text, re.I)
                )
            ):
                packs.append([left, unit])
            else:
                packs.append([unit])
            left = unit
        if not packs:
            return [(u, result[u]) for u in units]
        requests = [
            pair[0] if len(pair) == 1 else Unit(pair[0].start, pair[-1].end, " | ".join(u.text for u in pair))
            for pair in packs
        ]
        retry = []
        for pair, (_, tr) in zip(packs, self.translate(requests), strict=True):
            if len(pair) == 1:
                result[pair[0]] = tr
                continue
            if pieces := _two_lines(tr):
                result.update(zip(pair, pieces, strict=True))
            else:
                # A missing or extra separator makes it impossible to know whose words these are.
                retry.extend(u for u in pair if u is not previous)
        if retry:
            result.update(self.translate(retry))
        return [(u, result[u]) for u in units]

    @staticmethod
    def _pair(left, right):
        return (
            0 <= right.start - left.end <= 2500
            and len(left.text) + len(right.text) <= 96
            and not re.search(r"[|｜]", left.text + right.text)
        )

    def translate(self, units: list[Unit]) -> list[tuple[Unit, str]]:
        """Cache the exact model input, including any context, never its timing."""
        with self._cache_lock:
            results = {}
            pending = {}
            for unit in units:
                if unit.text in self._cache:
                    results[unit.text] = self._cache[unit.text]
                    self._cache.move_to_end(unit.text)
                else:
                    pending.setdefault(unit.text, unit)
        for unit, tr in self._infer(list(pending.values())):
            results[unit.text] = tr
            if tr and len(unit.text) <= 512:
                with self._cache_lock:
                    self._cache[unit.text] = tr
                    while len(self._cache) > 512:
                        self._cache.popitem(last=False)
        return [(u, results[u.text]) for u in units]

    def _infer(self, units):
        if not units:
            return []
        try:
            if self.model is None:
                self._load()
            # Subtitle fragments may be much longer than a normal caption. Split before tokenization,
            # retaining the original cue even when more than one inference is needed.
            parts = []
            parents = []
            for i, unit in enumerate(units):
                text = re.sub(r"^(?:>>\s*)+", "", unit.text).strip() or unit.text
                tokens = self.source.encode(spoken.model_input(text), out_type=str)
                for at in range(0, len(tokens), 128):
                    parts.append(tokens[at : at + 128] + ["</s>"])
                    parents.append(i)
            output = self.model.translate_batch(
                parts,
                beam_size=3,
                num_hypotheses=3 if any(" | " in u.text for u in units) else 1,
                max_batch_size=32,
                max_decoding_length=180,
                no_repeat_ngram_size=4,
            )
            translated = [""] * len(units)
            for i, item in zip(parents, output, strict=True):
                tr = self.target.decode(item.hypotheses[0]).strip()
                # Reuse the same beam search. A fluent top choice may omit a whole reply.
                if " | " in units[i].text and not _two_lines(tr):
                    for hypothesis in item.hypotheses[1:]:
                        other = self.target.decode(hypothesis).strip()
                        if _two_lines(other):
                            tr = other
                            break
                if tr and tr != "⁇":
                    translated[i] += tr
            # Keep a source-only line for untranslatable names. Never invent an answer.
            return list(zip(units, translated, strict=True))
        except AIError:
            raise
        except Exception as error:
            log("端末内の英日翻訳", error, trace=True)
            raise AIError("端末内の英日翻訳が使えません。端末で ytll model を実行してください。") from error
