"""A short window on the transcript. Grouping is only a view, every original cue survives."""

from __future__ import annotations

import json
import re
from bisect import bisect_left, bisect_right

from . import quality, textindex, timing, turns
from .text import SENTENCE_END, join_text

SIZE = 7


def normalized(text):
    return re.sub(r"[\s.,!?。、！？…]+", " ", text.casefold()).strip()


def read_groups(cues, lang, target):
    rows = []
    i = 0
    while i < len(cues):
        c = cues[i]
        row = dict(c)
        last = i
        key = normalized(c["text"])
        while (
            key
            and last + 1 < len(cues)
            and last - i < 127
            and cues[last + 1]["start"] - cues[last]["end"] < 1200
            and key == normalized(cues[last + 1]["text"])
        ):
            last += 1
        if last > i:
            row["instances"] = cues[i : last + 1]
        elif rows:
            previous = rows[-1]
            # Restore a sentence split between auto-caption lines. Never join a run of repeats.
            if (
                "instances" not in previous
                and not SENTENCE_END.search(previous["text"])
                and 0 <= row["start"] - previous["end"] < 850
                and row["end"] - previous["start"] <= 10_000
                and len(row["text"]) + len(previous["text"]) <= 128
                and bool(row["tr"]) == bool(previous["tr"])
                and row.get("updating") == previous.get("updating")
                and not row.get("turn")
                and row.get("speaker") == previous.get("speaker")
            ):
                if "parts" not in previous:
                    previous["parts"] = [previous.copy()]
                previous["parts"].append(c)
                for field, code in [("text", lang), ("tr", target)]:
                    previous[field] = join_text([previous[field], row[field]], code)
                previous["end"] = row["end"]
                i += 1
                continue
        rows.append(row)
        i = last + 1
    return rows


def searchable(row):
    return textindex.fold("\n".join(v["text"] + "\n" + v["tr"] for v in row.get("instances", [row])))


def _transcript(store, video, target, raw):
    """Share the revision cache with practice and search. Only copy the visible rows."""
    key = ("reader", video["id"], video["rev"], video["added_at"], target, raw)

    def collect():
        cues = turns.annotate(store, video["id"], store.cues(video["id"], target))
        quality.mark_drafts(cues, store.settings())
        rows = cues if raw else read_groups(cues, video["lang"], target)
        return len(cues), rows, [searchable(r) for r in rows]

    return store.memo(key, collect)


def _position(rows, at, whole_second):
    # A typed 0:09 refers to the row labelled 0:09 even if it starts at 9.3s.
    # Exact links and decimal input keep the normal playback semantics.
    if whole_second:
        index = bisect_left(rows, at, key=lambda c: c["start"])
        if index < len(rows) and rows[index]["start"] < at + 1000:
            return index
    return max(0, bisect_right(rows, at, key=lambda c: c["start"]) - 1)


def window(store, video, target, *, query="", at=None, offset=None, raw=False, whole_second=False):
    vid = video["id"]
    if len(query) > 160:
        raise ValueError("字幕の検索は160文字以内です")
    count, source, folded = _transcript(store, video, target, raw)
    key = textindex.fold(query).strip()
    if key:
        source = [row for row, text in zip(source, folded, strict=True) if key in text]
    if at is None:
        watch = store.row(
            "SELECT last_pos FROM watches WHERE video_id=? ORDER BY last_at DESC,id DESC LIMIT 1", vid
        )
        at = watch["last_pos"] if watch and not key else 0
    if offset is None:
        chosen = _position(source, at, whole_second)
        offset = max(0, min(chosen - SIZE // 2, len(source) - SIZE))
    else:
        offset = max(0, min(offset, len(source) - 1))
        chosen = offset
    rows = []
    for index, c in enumerate(source[offset : offset + SIZE], offset):
        parts = c.get("instances")
        if parts:
            ix = _position(parts, at, whole_second) if index == chosen else 0
            if key:
                ix = next(
                    (j for j, v in enumerate(parts) if key in textindex.fold(v["text"] + "\n" + v["tr"])), ix
                )
            row = dict(parts[ix])
            row.update(instances=[dict(v) for v in parts], occurrence=ix, group_start=c["start"])
        else:
            row = dict(c)
            if "parts" in c:
                row["parts"] = [dict(part) for part in c["parts"]]
        rows.append(row)
    timing.annotate(store, vid, rows)
    for row in rows:
        if "instances" in row:
            timing.annotate(store, vid, row["instances"])
    # Include only explanations already saved for these exact words and timestamps.
    # Never run an external model merely because a reader opened this page.
    visible = {item["start"]: item for row in rows for item in row.get("instances", [row])}
    editable = {
        part["start"]: part
        for item in visible.values()
        for part in item.get("parts", [item])
        if part["engine"] == "edited"
    }
    if editable:
        for edit in store.rows(
            "SELECT start,end,text,prior FROM translation_edits WHERE video_id=? AND target=? "
            "AND start IN (SELECT value FROM json_each(?))",
            vid,
            target,
            json.dumps(list(editable)),
        ):
            part = editable[edit["start"]]
            if (edit["text"], edit["end"]) == (part["text"], part["end"]):
                part["prior"] = edit["prior"]
    for note in (
        store.rows(
            "SELECT start,phrase,context,nuance,hint AS listening_hint FROM coaching "
            "WHERE video_id=? AND target=? AND start IN (SELECT value FROM json_each(?))",
            vid,
            target,
            json.dumps(list(visible)),
        )
        if visible
        else []
    ):
        item = visible[note.pop("start")]
        if item["text"] == note.pop("context"):
            item.setdefault("notes", []).append(note)
    return {
        "rows": rows,
        "speakers": turns.names(store, vid),
        "offset": offset,
        "index": chosen - offset,
        "count": len(source),
        "total": count,
        "size": SIZE,
        "target": target,
        "offline": bool(store.media(vid)),
        "video": {k: video[k] for k in ("id", "title", "channel", "lang", "duration", "rev")},
    }
