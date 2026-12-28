"""One opt-in Muse request for selected scenes. Cache by exact wording and time."""

from __future__ import annotations

import json

from . import quality
from .ai import AIError, lang_name
from .db import Store
from .text import Unit, join_text, target_for


def attach(store: Store, card: dict) -> dict:
    if card.get("video_id") and card["text"] and card.get("context"):
        row = store.row(
            "SELECT nuance,hint FROM coaching WHERE video_id=? AND start=? AND target=? AND phrase=? AND context=?",
            card["video_id"],
            card["start"],
            target_for(store.settings(), card["lang"]),
            card["text"],
            card["context"],
        )
        if row:
            return card | {"nuance": row["nuance"], "listening_hint": row["hint"]}
    return card


def select(store, cards, limit):
    if not 1 <= limit <= 12:
        raise ValueError("一度に解説する場面数は1～12です")
    selected = []
    transcripts = {}
    seen = set()
    for card in cards:
        vid = card.get("video_id")
        if not vid or not card["text"] or not card.get("context") or (vid, card["start"]) in seen:
            continue
        if attach(store, card).get("nuance"):
            continue
        target = target_for(store.settings(), card["lang"])
        if (vid, target) not in transcripts:
            rows = store.cues(vid, target)
            transcripts[(vid, target)] = (rows, {c["start"]: i for i, c in enumerate(rows)})
        rows, index = transcripts[(vid, target)]
        line = index.get(card["start"])
        if line is None or card["context"] != rows[line]["text"] or len(card["context"]) > 500:
            continue
        selected.append(
            {
                "vid": vid,
                "source": card["lang"],
                "target": target,
                "row": rows[line],
                "phrase": card["text"],
                "before": rows[line - 1]["text"][-250:] if line else "",
                "after": rows[line + 1]["text"][:250] if line + 1 < len(rows) else "",
            }
        )
        seen.add((vid, card["start"]))
        if len(selected) >= limit:
            break
    return selected


def prompt(items):
    data = [
        {
            "line": i,
            "language": lang_name(d["source"]),
            "translate_to": lang_name(d["target"]),
            "phrase": d["phrase"],
            "before": d["before"],
            "target": d["row"]["text"],
            "after": d["after"],
        }
        for i, d in enumerate(items)
    ]
    return (
        "For each short video excerpt, give a natural translation of the target utterance, "
        "what the phrase means HERE in informal speech (or flag an incomplete or uncertain transcript), "
        "and one concrete listening exercise for that phrase. Use translate_to for all three. "
        "Do not invent missing words. Focus on weak forms, linking, or emphasis. You have only a transcript. "
        "Suggest what to listen for, never claim to have heard a particular pronunciation. "
        "Keep each field short and useful to an intermediate learner. "
        'Return {"hints":[[line,"translation","nuance","hint"],...]} in the given order.\n\n'
        + json.dumps(data, ensure_ascii=False, separators=(",", ":"))
    )


def check(value, count):
    rows = value.get("hints")
    if not isinstance(rows, list) or len(rows) != count:
        raise AIError("解説の件数が一致しません。元の字幕を残しました。")
    cleaned = []
    for i, row in enumerate(rows):
        if (
            not isinstance(row, list)
            or len(row) != 4
            or type(row[0]) is not int
            or row[0] != i
            or any(not isinstance(t, str) or not t.strip() or len(t) > 300 for t in row[1:])
        ):
            raise AIError("解説の順番か内容が合いません。元の字幕を残しました。")
        cleaned.append(tuple(" ".join(t.split()) for t in row[1:]))
    return cleaned


def save(store, items, results):
    """Do not replace human tracks, other polished lines or results from a concurrent edit."""
    with store.transaction():
        ongoing = {}
        for data, (translation, nuance, hint) in zip(items, results, strict=True):
            vid, target, row = data["vid"], data["target"], data["row"]
            current = store.video(vid)
            if (
                not current
                or current["lang"] != data["source"]
                or target != target_for(store.settings(), current["lang"])
            ):
                raise ValueError("動画か言語が変わりました。問題を読み直してください")
            if (vid, target) not in ongoing:
                ongoing[(vid, target)] = {c["start"]: c for c in store.cues(vid, target)}
            if any(p != ongoing[(vid, target)].get(p["start"]) for p in data.get("parts", [row])):
                raise ValueError("字幕が更新されました。問題を読み直してください")
            store.run(
                "INSERT INTO coaching VALUES(?,?,?,?,?,?,?) ON CONFLICT(video_id,start,target,phrase) "
                "DO UPDATE SET context=excluded.context,nuance=excluded.nuance,hint=excluded.hint "
                "WHERE coaching.context<>excluded.context",
                vid,
                row["start"],
                target,
                data["phrase"],
                row["text"],
                nuance,
                hint,
            )
            if (
                quality.rank(row["engine"]) <= quality.rank(quality.LOCAL)
                and len(data.get("parts", [row])) == 1
            ):
                store.add_cues(
                    vid, target, [(Unit(row["start"], row["end"], row["text"]), translation)], "muse"
                )


def run(store, ai, video_id=None, limit=3):
    from .listening import lesson, suggestions, video_lesson

    if video_id:
        video = store.video(video_id)
        if not video:
            raise ValueError("動画が見つかりません")
        lines = store.cues(video_id, target_for(store.settings(), video["lang"]))
        cards = video_lesson(store, video_id) + suggestions(store, video, lines, limit, exclude=set())
    else:
        cards = lesson(store)["cards"]
    items = select(store, cards, limit)
    if not items:
        return 0
    _, results = ai.ask("muse", lambda _: prompt(items), lambda value: check(value, len(items)))
    save(store, items, results)
    return len(items)


def for_passage(store, ai, vid, start, end, phrase="", context=""):
    """Explain the selected passage once. Only text found in the library can enter a request."""
    from .reader import read_groups

    video = store.video(vid)
    if not video or not (0 <= start < end < 1 << 48):
        raise ValueError("動画と字幕の時刻を確認してください")
    lang = video["lang"]
    target = target_for(store.settings(), lang)
    rows = store.cues(vid, target)
    index = next((i for i, row in enumerate(rows) if row["start"] == start), None)
    if index is None:
        raise ValueError("字幕が更新されました。もう一度選んでください")
    parts = [row for row in rows[index : index + 12] if row["start"] < end]
    groups = read_groups(parts, lang, target)
    if len(groups) != 1 or groups[0]["end"] != end or "instances" in groups[0]:
        raise ValueError("表示中の区間を選んでください")
    row = groups[0]
    original = row["text"]
    if not original or len(original) > 500 or original != context:
        raise ValueError("字幕が更新されました。もう一度選んでください")
    if not isinstance(phrase, str) or phrase not in original:
        raise ValueError("字幕の中の表現を選んでください")
    card = {"video_id": vid, "lang": lang, "start": start, "context": original, "text": phrase or original}
    existing = attach(store, card)
    fresh = "nuance" not in existing
    if fresh:
        after = index + len(parts)
        example = {
            "vid": vid,
            "source": lang,
            "target": target,
            "row": row,
            "parts": parts,
            "phrase": card["text"],
            "before": join_text([r["text"] for r in rows[max(0, index - 2) : index]], lang)[-250:],
            "after": join_text([r["text"] for r in rows[after : after + 2]], lang)[:250],
        }
        _, results = ai.ask("muse", lambda _: prompt([example]), lambda value: check(value, 1))
        save(store, [example], results)
        existing = attach(store, card)
    current = store.cues(vid, target, start, end)
    return {
        "fresh": fresh,
        "phrase": card["text"],
        "translation": join_text([r["tr"] for r in current], target),
        "nuance": existing["nuance"],
        "listening_hint": existing["listening_hint"],
    }
