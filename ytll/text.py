"""Subtitle text: words with times -> short units -> cues, and laying one track over another.

A *unit* is the smallest piece with its own time (roughly a clause). It never changes once
stored, so everything built on top (AI-corrected cues, saved phrases) can refer to it.
"""

from __future__ import annotations

import re
from dataclasses import dataclass

# Languages written without spaces between words.
UNSPACED = {"ja", "zh", "th", "lo", "km", "my", "yue"}
SENTENCE_END = re.compile(r"[.!?。！？…]['\"”’」』)]*$")
CLAUSE_END = re.compile(r"[,;:、，；：]$")
MUSIC_ONLY = re.compile(r"^[\s♪♫\[\]()（）*]*$")


@dataclass(frozen=True)
class Word:
    """One timed piece of text. Spaced languages keep the leading space, as YouTube sends it."""

    start: int
    end: int
    text: str


@dataclass(frozen=True)
class Unit:
    start: int
    end: int
    text: str


def base_lang(code: str | None) -> str:
    return (code or "").lower().replace("_", "-").split("-")[0]


def target_for(settings, lang):
    """Translate to the viewer's own language, or the study language for a native video."""
    return settings["learning"] if base_lang(lang) == base_lang(settings["native"]) else settings["native"]


def join_text(pieces, lang: str) -> str:
    """Reassemble a displayed sentence without inserting spaces in unspaced languages."""
    return ("" if base_lang(lang) in UNSPACED else " ").join(pieces).strip()


def tidy(text: str) -> str:
    return " ".join(re.sub(r"<[^>]+>", "", text).replace("\u200b", "").split())


def parse_json3(data: dict) -> tuple[list[Word], bool]:
    """Read YouTube's json3. Returns (words, word_level).

    Auto captions carry a time per word; human-made ones only a time per line, and then
    each line is returned as a single Word.
    """
    events = [e for e in data.get("events") or [] if e.get("segs")]
    word_level = any("tOffsetMs" in s or "acAsrConf" in s for e in events for s in e["segs"])
    words: list[Word] = []
    for event in events:
        start = int(event.get("tStartMs") or 0)
        length = int(event.get("dDurationMs") or 0)
        if not word_level:
            text = tidy("".join(s.get("utf8") or "" for s in event["segs"]).replace("\n", " "))
            if text:
                words.append(Word(start, start + max(length, 300), text))
            continue
        for seg in event["segs"]:
            raw = seg.get("utf8") or ""
            if not raw.strip():
                continue
            at = start + int(seg.get("tOffsetMs") or 0)
            text = raw.replace("\n", " ")
            if not text.startswith(" "):
                text = " " + text
            words.append(Word(at, start + length, text))
    if word_level:
        words = _close_words(words)
    return words, word_level


def _close_words(words: list[Word]) -> list[Word]:
    """Auto captions only say when a word starts, so end it where the next one begins."""
    closed = []
    for index, word in enumerate(words):
        limit = word.start + max(350, min(1200, 110 * len(word.text)))
        after = words[index + 1].start if index + 1 < len(words) else limit
        closed.append(Word(word.start, max(word.start + 60, min(limit, after)), word.text))
    return closed


def join_words(words: list[Word], lang: str) -> str:
    if base_lang(lang) in UNSPACED:
        return tidy("".join(w.text.strip() for w in words))
    return tidy("".join(w.text if w.text.startswith(" ") else " " + w.text for w in words))


def to_units(
    words: list[Word], lang: str, max_chars: int = 60, max_ms: int = 5000, gap_ms: int = 700
) -> list[Unit]:
    """Cut a stream of words at sentence ends, pauses and a maximum size."""
    if base_lang(lang) in UNSPACED:
        max_chars = max_chars // 2
    units: list[Unit] = []
    bucket: list[Word] = []

    def flush() -> None:
        if bucket:
            text = join_words(bucket, lang)
            if text and not MUSIC_ONLY.match(text):
                units.append(Unit(bucket[0].start, bucket[-1].end, text))
            bucket.clear()

    for word in words:
        if bucket:
            size = sum(len(w.text) for w in bucket)
            last = bucket[-1]
            if (
                word.start - last.end >= gap_ms
                or size + len(word.text) > max_chars
                or word.end - bucket[0].start > max_ms
                or SENTENCE_END.search(last.text.strip())
                or (CLAUSE_END.search(last.text.strip()) and size > max_chars * 0.6)
            ):
                flush()
        bucket.append(word)
    flush()
    return units


def lines_to_units(lines: list[Word]) -> list[Unit]:
    """Human-made captions are already cut into lines; only drop repeats and overlaps."""
    units: list[Unit] = []
    for line in sorted(lines, key=lambda w: w.start):
        if MUSIC_ONLY.match(line.text):
            continue
        if units and units[-1].text == line.text and line.start - units[-1].end < 300:
            units[-1] = Unit(units[-1].start, max(units[-1].end, line.end), line.text)
            continue
        if units and units[-1].end > line.start > units[-1].start:
            units[-1] = Unit(units[-1].start, line.start, units[-1].text)
        units.append(Unit(line.start, line.end, line.text))
    return units


def overlay(units: list[Unit], other: list[Unit], units_lang: str, other_lang: str) -> list[tuple[Unit, str]]:
    """Pair a track with another language's track by time.

    Neighbouring units spoken during the same line of the other track become one cue, so both
    languages change together. A line no unit chose is added to the cue it overlaps the most.
    """

    def shared(a: Unit, b: Unit) -> int:
        return min(a.end, b.end) - max(a.start, b.start)

    def best(item: Unit, pool: list[Unit], first: int) -> tuple[int, int]:
        while first < len(pool) and pool[first].end <= item.start:
            first += 1
        found, most, index = -1, 0, first
        while index < len(pool) and pool[index].start < item.end:
            if shared(item, pool[index]) > most:
                found, most = index, shared(item, pool[index])
            index += 1
        return found, first

    groups: list[tuple[list[Unit], list[int]]] = []
    first = 0
    for unit in units:
        line, first = best(unit, other, first)
        if groups and line >= 0 and groups[-1][1] == [line]:
            groups[-1][0].append(unit)
        else:
            groups.append(([unit], [line] if line >= 0 else []))

    glue = "" if base_lang(units_lang) in UNSPACED else " "
    merged = [Unit(g[0].start, g[-1].end, glue.join(u.text for u in g)) for g, _ in groups]
    lines = [chosen for _, chosen in groups]
    used = {line for chosen in lines for line in chosen}
    first = 0
    for index, line in enumerate(other):
        if index in used:
            continue
        cue, first = best(line, merged, first)
        if cue >= 0:
            lines[cue].append(index)
    glue = "" if base_lang(other_lang) in UNSPACED else " "
    return [
        (cue, glue.join(other[i].text for i in sorted(chosen)))
        for cue, chosen in zip(merged, lines, strict=True)
    ]
