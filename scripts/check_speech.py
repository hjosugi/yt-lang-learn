"""Compare local tab recognizers on the FLEURS recordings listed in docs. No speech API or playback."""

import argparse
import math
import re
import statistics
import tarfile
import tempfile
import time
import unicodedata
from pathlib import Path

import numpy as np

from ytll import sensevoice
from ytll.asr import RATE, Listener, read_pcm
from ytll.text import to_units

REPORT = Path(__file__).resolve().parents[1] / "docs/2027-01-01-speech-comparison.md"


def tokens(text, lang):
    text = unicodedata.normalize("NFKC", text).casefold().replace("'", "").replace("’", "")
    return re.findall(r"[a-z0-9]+" if lang == "en" else r"[a-z0-9ぁ-んァ-ヿ一-鿿々]", text)


def distance(x, y):
    row = list(range(len(y) + 1))
    for i, a in enumerate(x):
        next_row = [i + 1]
        for j, b in enumerate(y):
            next_row.append(min(row[j] + (a != b), row[j + 1] + 1, next_row[-1] + 1))
        row = next_row
    return row[-1]


def normalize(x):
    return x / (np.mean(x * x) ** 0.5 + 1e-8)


def music(n):
    """A synthetic instrumental with bass, arpeggio, harmonics and percussion."""
    t = np.arange(n) / RATE
    beat = (t * 2).astype(int)
    u = t % 0.5
    bass = np.array([130.81, 110, 87.31, 98])[(beat // 4) % 4]
    chord = np.array([1, 1.259921, 1.498307, 2])[beat % 4]
    out = np.sin(2 * np.pi * bass * t) * 0.4 + sum(
        (1 / h) * np.sin(2 * np.pi * h * 2 * bass * chord * u) for h in range(1, 6)
    ) * np.exp(-4 * u)
    out += 0.3 * np.sin(2 * np.pi * 3 * bass * t) + 0.2 * np.random.default_rng(925).standard_normal(
        n
    ) * np.exp(-35 * (t % 0.25))
    return normalize(out.astype("f"))


def alternate_names(rows, used):
    """Five pairs with different speaker labels and no sentences from the first comparison."""
    seen = {r[0] for r in rows if r[1] in used}
    groups = {"FEMALE": [], "MALE": []}
    for row in rows:
        group = groups.get(row[6].strip())
        if group is None or len(group) >= 5 or row[0] in seen or not 4 * RATE <= int(row[5]) <= 13 * RATE:
            continue
        group.append(row[1])
        seen.add(row[0])
    return [name for pair in zip(*groups.values(), strict=True) for name in pair]


def recordings(folder, lang, *, extra=False):
    names = {name + ".wav" for name in re.findall(rf"^\| {lang} \| (\d+) \|", REPORT.read_text(), re.M)}
    if len(names) != 10:
        raise ValueError("Expected ten file names per language")
    with (folder / (lang + ".tsv")).open() as f:
        rows = [line.split("\t") for line in f]
    names = alternate_names(rows, names) if extra else sorted(names)
    if len(names) != 10:
        raise ValueError("Not enough recordings")
    return read_recordings(folder, lang, rows, names)


def read_recordings(folder, lang, rows, names):
    refs = {row[1]: row[2] for row in rows}
    archive = "en_us.tgz" if lang == "en" else "ja_jp.tgz"
    clips = {}
    with tempfile.TemporaryDirectory() as tmp, tarfile.open(folder / archive, "r|gz") as files:
        for member in files:
            name = Path(member.name).name
            if name in names and member.isfile():
                path = Path(tmp) / name
                path.write_bytes(files.extractfile(member).read())
                clips[name] = refs[name], read_pcm(path, 0, 15000)
                if len(clips) == len(names):
                    break
    return [clips[name] for name in names]


def measure(listener, model, lang, clips, condition):
    errors = total = false_positives = 0
    seconds = []
    for i, (text, samples) in enumerate(clips):
        if condition == "music":
            samples = 0.06 * (normalize(samples) + music(len(samples)) * 0.5)
        elif condition in ("voices", "equal"):
            other = np.resize(clips[(i + 1) % len(clips)][1], len(samples))
            samples = 0.06 * (normalize(samples) + normalize(other) * (0.5 if condition == "voices" else 1))
        elif condition == "partial":
            # Overlap only the middle third. Compare levels before trimming silence or mixing.
            other = normalize(clips[i ^ 1][1])
            width = min(len(samples) // 3, len(other))
            start = (len(samples) - width) // 2
            offset = (len(other) - width) // 2
            samples = 0.06 * normalize(samples)
            samples[start : start + width] += 0.06 * other[offset : offset + width]
        elif condition == "instrumental":
            samples = music(len(samples)) * 0.06
        items = []
        for chunk in np.array_split(samples, math.ceil(len(samples) / (4 * RATE))):
            start = time.perf_counter()
            result = listener.words(chunk, model, lang, fixed=True, live=True)
            seconds.append(time.perf_counter() - start)
            if result is None:
                raise RuntimeError("Recognition failed. Do not score a fallback as the requested model.")
            utterance = " ".join(u.text for u in to_units(result[0], lang))
            items.append(utterance)
            false_positives += bool(utterance)
        reference = tokens(text, lang)
        errors += distance(reference, tokens(" ".join(items), lang))
        total += len(reference)
    score = f"{errors}/{total} ({errors / total:.1%})"
    if condition == "instrumental":
        score = f"{false_positives}/{len(seconds)} clips with captions"
    print(model, lang, condition, score, f"median {statistics.median(seconds):.3f}s", flush=True)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("folder", type=Path, help="Directory with en.tsv, ja.tsv, en_us.tgz and ja_jp.tgz")
    parser.add_argument("model", choices=["base", "sensevoice"])
    parser.add_argument(
        "--extra", action="store_true", help="Other recordings, with music or partial overlap"
    )
    args = parser.parse_args()
    if args.model == "sensevoice":
        sensevoice.install()
    listener = Listener()
    for lang in ("en", "ja"):
        clips = recordings(args.folder, lang, extra=args.extra)
        conditions = (
            ("music", "partial") if args.extra else ("clean", "music", "voices", "equal", "instrumental")
        )
        for condition in conditions:
            measure(listener, args.model, lang, clips, condition)
