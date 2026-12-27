"""Find playable examples in the viewer's library without sending search terms off-device."""

from __future__ import annotations

import re

from . import textindex
from .db import Store
from .expressions import matches
from .text import base_lang

PAGE = 12


def inventory(store: Store):
    settings = store.settings()
    return store.rows(
        "WITH selected AS ("
        " SELECT v.id,v.title,v.lang,v.channel,CASE WHEN ytll_lang(v.lang)=? THEN ? ELSE ? END AS target,"
        " COALESCE(MAX(w.last_at),l.saved_at) AS recent"
        " FROM videos v LEFT JOIN watches w ON w.video_id=v.id LEFT JOIN library l ON l.video_id=v.id"
        " WHERE l.video_id IS NOT NULL OR w.id IS NOT NULL GROUP BY v.id)"
        " SELECT * FROM selected WHERE EXISTS(SELECT 1 FROM units WHERE video_id=selected.id)"
        " ORDER BY recent DESC,id",
        base_lang(settings["native"]),
        settings["learning"],
        settings["native"],
    )


def straighten(text):
    return text.replace("’", "'").replace("‘", "'")


def matching(store, video, terms, translations=True, within=textindex.EVERYTHING):
    """Search only visible lines. A merged cue can replace several original units."""
    needles = [straighten(t).casefold() for t in terms]
    fold = "lower" if all(t.isascii() for t in needles) else "ytll_fold"

    def contains(column):
        if any("'" in t for t in needles):
            column = f"replace(replace({column},'’',char(39)),'‘',char(39))"
        return "(" + " OR ".join(f"instr({fold}({column}),?{i + 5})" for i in range(len(needles))) + ")"

    translated = " OR " + contains("tr") if translations else ""
    # Use the same coverage rule as pending_units. Filtering in SQLite keeps all non-matches
    # out of Python even when the library contains many hours of subtitles.
    return store.rows(
        "SELECT start,end,text,tr,engine FROM cues WHERE video_id=?1 AND target=?2 AND start>=?3 AND start<?4 AND ("
        + contains("text")
        + translated
        + ") UNION ALL "
        "SELECT start,end,text,'' AS tr,'' AS engine FROM units u WHERE video_id=?1 AND start>=?3 AND start<?4 AND "
        + contains("text")
        + " AND COALESCE((SELECT c.end FROM cues c WHERE c.video_id=?1 AND c.target=?2"
        " AND c.start<=u.start ORDER BY c.start DESC LIMIT 1),0)<=u.start ORDER BY start",
        video["id"],
        video["target"],
        *within,
        *needles,
    )


def scenes(store: Store, text: str, offset: int = 0) -> dict:
    query = " ".join(text.split())
    if not query or len(query) > 160:
        raise ValueError("字幕を検索する語句を1～160文字で指定してください")
    hit = next(matches(query), None)
    forms = hit[0].forms.split("|") if hit and hit[1].casefold() == query.casefold() else []
    terms = forms or [query]
    regex = "|".join(re.escape(straighten(t)) for t in terms)
    if forms:
        regex = r"(?<!\w)(?:" + regex + r")(?!\w)"
    pattern = re.compile(regex, re.IGNORECASE)
    where = textindex.Places(store, terms)

    def found_in(video):
        for span in where.within(video["id"]):
            for row in matching(store, video, terms, within=span):
                match = pattern.search(straighten(row["text"]))
                if match or pattern.search(straighten(row["tr"])):
                    yield {
                        **row,
                        "video_id": video["id"],
                        "title": video["title"],
                        "lang": video["lang"],
                        "matched": row["text"][match.start() : match.end()] if match else "",
                    }

    # One scene from each video in turn, so one long broadcast cannot fill the first page on its
    # own. Reading stops as soon as the page is full.
    results = []
    waiting = [found_in(v) for v in inventory(store)]
    while waiting and len(results) <= offset + PAGE:
        again = []
        for scenes_left in waiting:
            scene = next(scenes_left, None)
            if scene is None:
                continue
            results.append(scene)
            again.append(scenes_left)
            if len(again) > offset + PAGE:
                break
        waiting = again
    items = results[offset : offset + PAGE]
    for row in items:
        row["offline"] = bool(store.media(row["video_id"]))
    return {"scenes": items, "more": len(results) > offset + PAGE, "forms": forms, "size": PAGE}
