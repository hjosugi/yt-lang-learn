"""Match caption text to actual word timestamps. Never divide a sentence into equal time slices."""

from __future__ import annotations

import re
from bisect import bisect_left
from difflib import SequenceMatcher

from .text import Word, base_lang

TERM = re.compile(r"[^\W_]+(?:[’'][^\W_]+)*", re.UNICODE)


def key(token):
    return "".join(ch.casefold() for ch in token if ch.isalnum())


def save(db, vid, words, source, replace=False):
    rows = [
        (vid, w.start, w.end, w.text.strip(), source) for w in words if 0 <= w.start < w.end and key(w.text)
    ]
    if not rows:
        return 0
    with db.transaction():
        if replace:
            db.run("DELETE FROM word_times WHERE video_id=?", vid)
        db.many([("INSERT OR REPLACE INTO word_times VALUES(?,?,?,?,?)", *row) for row in rows])
        db.bump(vid)
    return len(rows)


def spans(sentence, rows):
    """Offsets are Unicode code points. A corrected word with no match is left unlit."""
    if not rows or not sentence:
        return []
    if rows[0].get("source") == "aligned":
        # Offline alignment is deliberately conservative. Matching letters inside
        # a bigger word would mark e.g. "he" in "the" as a spoken pronoun.
        terms = list(TERM.finditer(sentence))
        matcher = SequenceMatcher(
            None, [key(t.group()) for t in terms], [key(v["token"]) for v in rows], autojunk=False
        )
        return [
            [rows[b + i]["start"], rows[b + i]["end"], terms[a + i].start(), terms[a + i].end()]
            for a, b, n in matcher.get_matching_blocks()
            for i in range(n)
        ]
    norm = []
    offsets = []
    for index, ch in enumerate(sentence):
        for normalized in key(ch):
            norm.append(normalized)
            offsets.append(index)
    joined = "".join(norm)
    original = "".join(key(r["token"]) for r in rows)
    if not original or not joined:
        return []
    if original == joined:
        blocks = [(0, 0, len(joined))]
    else:
        blocks = SequenceMatcher(None, original, joined, autojunk=False).get_matching_blocks()
    pos = 0
    result = []
    index = 0
    for row in rows:
        size = len(key(row["token"]))
        while index < len(blocks) and blocks[index][0] + blocks[index][2] <= pos:
            index += 1
        if size and index < len(blocks):
            at, target, length = blocks[index]
            if at <= pos and pos + size <= at + length:
                begin = pos - at + target
                result.append([row["start"], row["end"], offsets[begin], offsets[begin + size - 1] + 1])
        pos += size
    return result


def annotate(db, vid, cues):
    if not vid or not cues:
        return cues
    start = min(c["start"] for c in cues)
    end = max(c["end"] for c in cues)
    # Search hits in a three-hour stream can be hours apart. Read each short
    # interval separately instead of allocating all words between the hits.
    if 1 < len(cues) <= 10 and end - start > 180_000:
        for cue in cues:
            annotate(db, vid, [cue])
        return cues
    rows = db.rows(
        "SELECT start,end,token,source FROM word_times WHERE video_id=? AND start>=? AND start<? ORDER BY start,end",
        vid,
        start,
        end,
    )
    if not rows:
        return cues
    starts = [r["start"] for r in rows]
    for c in cues:
        selected = rows[bisect_left(starts, c["start"]) : bisect_left(starts, c["end"])]
        marks = spans(c.get("context") or c.get("text", ""), selected)
        if marks:
            c["words"] = marks
            c["timing"] = selected[0]["source"]
    return cues


def scene(db, card):
    if card.get("video_id"):
        annotate(db, card["video_id"], [card])
    for other in card.get("others", []):
        annotate(db, other["video_id"], [other])


def align(units, words):
    """Keep exact, in-order lexical matches within uploader-provided cue boundaries."""
    result = []
    used = set()
    starts = [w.start for w in words]
    for unit in units:
        pool = words[bisect_left(starts, max(0, unit.start - 900)) : bisect_left(starts, unit.end)]
        pool = [w for w in pool if w.end > unit.start and w not in used and key(w.text)]
        tokens = [key(t) for t in TERM.findall(unit.text)]
        if not pool or not tokens:
            continue
        matcher = SequenceMatcher(None, tokens, [key(w.text) for w in pool], autojunk=False)
        for _, j, n in matcher.get_matching_blocks():
            for word in pool[j : j + n]:
                start = max(word.start, unit.start)
                end = min(word.end, unit.end)
                if end > start and start >= (result[-1].end if result else 0):
                    used.add(word)
                    result.append(Word(start, end, word.text))
    return result


def prepare(db, vid, *, align_audio=False, listener=None):
    from .asr import MARGIN_MS, SLOT_MS, Listener, read_pcm
    from .speech_usage import local
    from .youtube import Look

    video = db.video(vid)
    units = db.units(vid)
    if not video or not units:
        raise ValueError("先に字幕を取得してください")
    if align_audio:
        if not (path := db.media(vid)):
            raise ValueError("端末に保存した動画が必要です")
        if video["source"].startswith("auto:") and db.row(
            "SELECT 1 FROM word_times WHERE video_id=? AND source='youtube'", vid
        ):
            raise ValueError("YouTube の単語時刻を保持します")
        if base_lang(video["lang"]) != "en":
            raise ValueError("保存済み音声との追加照合は英語字幕に対応しています")
        speech = listener or Listener()
        raw = []
        for begin in range(units[0].start, units[-1].end, SLOT_MS):
            start = max(0, begin - MARGIN_MS)
            samples = read_pcm(path, start, SLOT_MS + 2 * MARGIN_MS)
            if not len(samples):
                continue
            words, _, _ = speech.words(samples, "small", "en")
            local(db, samples)
            raw.extend(
                Word(w.start + start, w.end + start, w.text)
                for w in words
                if begin <= start + (w.start + w.end) // 2 < begin + SLOT_MS
            )
        selected = align(units, sorted(raw, key=lambda w: w.start))
        source = "aligned"
    else:
        look = Look(vid)
        found = look.spoken_track()
        selected = getattr(look, "last_words", [])
        if not found or units != found[1]:
            raise ValueError("字幕が更新されています。保存している字幕は変更しませんでした")
        source = "youtube"
    if not selected:
        raise ValueError("単語時刻がありません。英語の保存済み動画では --align で照合できます")
    with db.transaction():
        if units != db.units(vid):
            raise ValueError("照合中に字幕が変更されました")
        return save(db, vid, selected, source, replace=True)
