"""A small daily listening session backed by the entire, uncapped watch library."""

from __future__ import annotations

import hashlib
import json
import re
from collections import defaultdict
from datetime import datetime, timedelta
from itertools import pairwise

from . import coach, review, search, textindex
from .db import Store, now
from .expressions import by_line, matches
from .text import base_lang, join_text, target_for

REACTION_MS = 900
GRACE_MS = 3000
NOISE = re.compile(r"^(?:\[[^\]]+\]|\([^)]*\)|[\s♪♫.>\-])+$")


# Automatic English suggestions only. Short key calls and counters remain
# searchable and can still be marked explicitly while watching a stream.
KEY_OR_NUMBER = re.compile(r"^(?:(?:and|or|me|uh|um)\W+)*(?:f\d{1,2}|\d+)\W*$", re.I)


def _wording(text):
    """Adjacent words and intact three-word or longer clauses, ignoring punctuation."""
    text = text.casefold().replace("’", "'")
    clauses = [tuple(re.findall(r"\w+(?:'\w+)?", part)) for part in re.split(r"[,.;:!?…。，！？]", text)]
    return set(pairwise(word for clause in clauses for word in clause)), {c for c in clauses if len(c) >= 3}


def _reprise(line, earlier):
    """Avoid two automatic cards for a speaker restating a sentence a moment later."""
    words = None
    for other in earlier:
        if abs(line["start"] - other["start"]) > 15_000:
            continue
        if words is None:
            words, clauses = _wording(line["text"])
            if len(words) < 3 and not clauses:
                return False
        prior, parts = _wording(other["context"])
        common = len(words & prior)
        if clauses & parts or (common >= 3 and common * 3 >= 2 * min(len(words), len(prior))):
            return True
    return False


def day_start(at: int) -> int:
    local = datetime.fromtimestamp(at)
    if local.hour < 4:
        local -= timedelta(days=1)
    return int(local.replace(hour=4, minute=0, second=0, microsecond=0).timestamp())


def mark(store: Store, video_id: str, pos: int, end: int | None = None) -> int:
    """With visible captions, remember the exact group. Otherwise store a raw keypress time."""
    if end is not None and not pos < end < 1 << 48:
        raise ValueError("字幕の終了位置が正しくありません")
    with store.transaction():
        if not store.video(video_id):
            store.touch_video(video_id)
        store.save_video(video_id)
        radius = 1500 if end is None else 0
        existing = store.row(
            "SELECT id FROM misses WHERE video_id=? AND pos BETWEEN ? AND ? ORDER BY abs(pos-?) LIMIT 1",
            video_id,
            pos - radius,
            pos + radius,
            pos,
        )
        if existing:
            # Keep bookmarks after grading. A later repeat can put one back into practice.
            if store.row("SELECT 1 FROM resolved_misses WHERE miss_id=?", existing["id"]):
                store.run("DELETE FROM resolved_misses WHERE miss_id=?", existing["id"])
                store.run("UPDATE misses SET at=? WHERE id=?", now(), existing["id"])
            mark_id = existing["id"]
        else:
            mark_id = store.run("INSERT INTO misses(video_id,pos,at) VALUES(?,?,?)", video_id, pos, now())
        if end is not None:
            store.run("INSERT OR REPLACE INTO miss_ranges(miss_id,end) VALUES(?,?)", mark_id, end)
        return mark_id


def _identity(text: str, lang: str, found: list | None = None) -> str:
    if base_lang(lang) == "en":
        first = next(matches(text) if found is None else iter(found), None)
        if first and first[1].casefold() == text.strip().casefold():
            return first[0].name.casefold()
    return " ".join(text.casefold().split())


def _scene(video: dict, line: dict) -> dict:
    return {
        "video_id": video["id"],
        "title": video["title"],
        "lang": video["lang"],
        "start": line["start"],
        "end": line["end"],
        "context": line["text"],
        "translation": line.get("tr", ""),
        "engine": line.get("engine", ""),
    }


def _card(video: dict, line: dict, phrase=None) -> dict:
    scene = _scene(video, line)
    if phrase:
        item, text = phrase
        meaning, hint = item.meaning, item.hint
        if item.name == "going to" and re.search(
            r"\bgoing to (?:school|the (?:store|office|park))\b", line["text"], re.I
        ):
            meaning = "〜へ向かう／〜へ行くところ"
            hint = "to の後の行き先を聞きます。移動の going to は、予定を表す gonna と区別します。"
        if item.name == "I would" and re.search(r"\bI(?: would|[’']d) always\b", line["text"], re.I):
            meaning = "以前はいつも〜していた／私ならいつも〜する"
            hint = "always の前の短い would を探します。過去の習慣か仮定かを前後から考えましょう。"
        return scene | {
            "text": text,
            "tr": meaning,
            "note": hint,
            "variants": item.forms.split("|"),
            "count": 1,
            "others": [],
        }
    return scene | {"text": line["text"], "tr": scene["translation"], "note": "", "count": 1, "others": []}


def _spans(store: Store, video_id: str) -> list:
    ranges = []
    for row in store.rows(
        "SELECT spans FROM sessions s JOIN watches w ON w.id=s.watch_id WHERE w.video_id=?", video_id
    ):
        ranges.extend(json.loads(row["spans"]))
    return sorted(ranges)


def _usable(video: dict, lines: list[dict]) -> list[tuple]:
    """(how well it suits practice, line, expressions in it) for every line worth hearing."""
    english = base_lang(video["lang"]) == "en"
    expressions = by_line([line["text"] for line in lines]) if english else [()] * len(lines)
    result = []
    for line, found in zip(lines, expressions, strict=True):
        text = line["text"]
        if not text.strip() or NOISE.fullmatch(text) or line["end"] <= line["start"]:
            continue
        if english and KEY_OR_NUMBER.fullmatch(text.strip()):
            continue
        # Favour a short, intact utterance over a cut-off fragment or a long monologue.
        quality = (
            int(text.rstrip().endswith((".", "?", "!", "。", "！", "？"))) * 2
            + int(text[0].isupper())
            - abs(line["end"] - line["start"] - 3100) / 1800
            - abs(len(text) - 38) / 45
        )
        result.append((quality, line, found))
    return result


def prepare(store: Store, video: dict) -> list[tuple]:
    """`_usable` for a saved transcript, kept until its subtitles change."""
    target = _target(store, video)
    return store.memo(
        ("usable", video["id"], video["rev"], video["lang"], target, video.get("added_at")),
        lambda: _usable(video, store.cues(video["id"], target)),
    )


def suggestions(
    store: Store,
    video: dict,
    lines: list[dict] | None,
    limit: int,
    *,
    exclude: set | None = None,
    watched_only=False,
    earlier=(),
) -> list[dict]:
    """Find repeatable expressions and contrast short, different scenes. No model calls.

    Without `lines`, the saved transcript is used.
    """
    if limit <= 0:
        return []
    if exclude is None:
        exclude = {_identity(p["text"], p["lang"]) for p in store.rows("SELECT text,lang FROM phrases")}
    spans = _spans(store, video["id"]) if watched_only else []
    groups = defaultdict(list)
    candidates = []
    i = 0
    for quality, line, found in prepare(store, video) if lines is None else _usable(video, lines):
        if spans:
            while i < len(spans) and spans[i][1] <= line["start"]:
                i += 1
            if i >= len(spans) or spans[i][0] >= line["end"]:
                continue
        seen = set()
        for pattern, word in found:
            name = pattern.name.casefold()
            if name in exclude or name in seen:
                continue
            seen.add(name)
            groups[name].append((quality, line, (pattern, word)))
        if not found and (not exclude or _identity(line["text"], video["lang"], found) not in exclude):
            candidates.append((quality, line))
    output = []
    history = list(earlier)
    used = {r["start"] for r in history}
    ordered = sorted(groups.values(), key=lambda group: (-len(group), group[0][1]["start"]))

    # Our playback includes audio on both sides. Avoid replaying part of the
    # previous answer. Only fall back to adjacent clips if there is no alternative.
    def separated(line):
        return all(line["start"] >= c["end"] + 1250 or line["end"] + 1250 <= c["start"] for c in history)

    nearby = []
    for choices, spread in ((ordered, True), (nearby, False)):
        for group in choices:
            examples = sorted(group, key=lambda x: -x[0]) if spread else group
            choice = next(
                (
                    item
                    for item in examples
                    if item[1]["start"] not in used
                    and (not spread or separated(item[1]))
                    and not _reprise(item[1], history)
                ),
                None,
            )
            if not choice:
                if spread:
                    nearby.append(examples)
                continue
            _, line, pair = choice
            card = _card(video, line, pair)
            card["count"] = len(examples)
            texts = {line["text"].casefold()}
            for _, other, _ in examples:
                if other["text"].casefold() not in texts and abs(other["start"] - line["start"]) >= 8000:
                    card["others"].append(_scene(video, other))
                    texts.add(other["text"].casefold())
                    if len(card["others"]) == 2:
                        break
            output.append(card)
            history.append(card)
            used.add(line["start"])
            if len(output) >= limit:
                return output
    # No English expression matched, or another language: still offer the actual short scenes.
    for _, line in sorted(candidates, key=lambda x: -x[0]):
        if line["start"] in used or any(c["context"].casefold() == line["text"].casefold() for c in output):
            continue
        if _reprise(line, history):
            continue
        card = _card(video, line)
        history.append(card)
        output.append(card)
        if len(output) >= limit:
            break
    return output


def _marked_line(video: dict, lines: list[dict], row: dict) -> dict:
    if row.get("end"):
        # The player may have joined several adjacent subtitle lines.
        selected = [c for c in lines if row["pos"] <= c["start"] < row["end"]]
        if selected:
            return selected[0] | {
                "end": row["end"],
                "text": join_text([c["text"] for c in selected], video["lang"]),
                "tr": " ".join(c["tr"] for c in selected if c.get("tr")),
            }
    # Only a raw keypress needs an allowance for reaction time.
    point = max(0, row["pos"] - (0 if row.get("end") else REACTION_MS))
    line = next((c for c in reversed(lines) if c["start"] <= point < c["end"] + GRACE_MS), None)
    if line is None:
        line = next((c for c in lines if point < c["start"] <= row["pos"]), None)
    if not line:
        line = {"start": max(0, row["pos"] - 6000), "end": row["pos"] + 600, "text": "", "tr": ""}
    return line


def _miss(video: dict, lines: list[dict], row: dict) -> dict:
    line = _marked_line(video, lines, row)
    pair = next(matches(line["text"]), None) if base_lang(video["lang"]) == "en" else None
    return _card(video, line, pair) | {"miss": row["id"], "reason": "聞き逃し", "at": row["pos"]}


def _saved(store, row: dict, cache: dict) -> dict:
    original = {
        k: row[k] for k in ("video_id", "title", "lang", "start", "end", "text", "tr", "context", "note")
    } | {
        "reason": "再挑戦" if row["reps"] == 0 and row["last_review"] else "保存した表現",
        "phrase": row["id"],
        "last_review": row["last_review"],
        "others": [],
        "count": 1,
        "translation": "",
    }

    # A learner can save just two words of a sentence. The sentence translation
    # belongs to the context, not to the selected expression.
    if row["video_id"] and row["context"]:
        video = store.video(row["video_id"])
        if video:
            target = _target(store, video)
            found = store.cues(video["id"], target, row["start"], row["end"])
            if found and all(item["tr"] for item in found):
                context = join_text([r["text"] for r in found], video["lang"])
                if context == row["context"]:
                    original.update(
                        translation=join_text([r["tr"] for r in found], target), engine=found[0]["engine"]
                    )

    # Vary the example while the original phrase retains its schedule and user edits.
    # A difficult card is replayed in the same context before trying a different one.
    if not row["video_id"] or row["origin"] not in {"listen", "pattern"} or base_lang(row["lang"]) != "en":
        return original
    phrase = next(matches(row["text"]), None)
    if not phrase or phrase[1].casefold() != row["text"].casefold():
        return original
    item = phrase[0]
    original["variants"] = item.forms.split("|")
    last = store.row("SELECT * FROM review_scenes WHERE review_id=?", row["last_review"])
    retry = not row["reps"] and last and last["alternate"] and last["video_id"]
    video = store.video(row["video_id"])
    if not video:
        return original
    if video["id"] not in cache:
        cache[video["id"]] = _lines(store, video)
    if not retry and not row["reps"]:
        return original
    prior = {
        (r["video_id"], r["start"]): r["latest"]
        for r in store.rows(
            "SELECT s.video_id,s.start,MAX(s.review_id) AS latest FROM review_scenes s JOIN reviews r ON r.id=s.review_id "
            "WHERE r.phrase_id=? GROUP BY s.video_id,s.start",
            row["id"],
        )
    }
    if "inventory" not in cache:
        cache["inventory"] = search.inventory(store)
    candidates = [
        v
        for v in cache["inventory"]
        if base_lang(v["lang"]) == "en" and (not retry or last["video_id"] == v["id"])
    ]
    candidates.sort(key=lambda v: (v["id"] == video["id"], v["channel"] == video["channel"]))
    best = None
    where = textindex.Places(store, original["variants"])
    for candidate in candidates:
        vid = candidate["id"]
        if vid in cache:
            lines = cache[vid]
        else:
            lines = [
                line
                for span in where.within(vid)
                for line in search.matching(
                    store, candidate, original["variants"], translations=False, within=span
                )
            ]
        if not lines:
            continue
        spans = _spans(store, vid)
        for line in lines:
            if retry and line["start"] != last["start"]:
                continue
            if vid == video["id"] and abs(line["start"] - row["start"]) < 8000:
                continue
            if (
                line["text"].casefold() == row["context"].casefold()
                or not 800 <= line["end"] - line["start"] <= 8000
            ):
                continue
            hit = next((m for m in matches(line["text"]) if m[0] == item), None)
            if not hit or spans and not any(a < line["end"] and b > line["start"] for a, b in spans):
                continue
            rank = (
                prior.get((vid, line["start"]), 0),
                vid == video["id"],
                abs(line["end"] - line["start"] - 3000),
            )
            if best is None or rank < best[0]:
                best = rank, candidate, line, hit
        if best and best[0][0] == 0:
            break
    if not best:
        return original
    _, other, selected, hit = best
    result = original | _card(other, selected, hit)
    reason = "同じ表現を別の動画で" if video["id"] != other["id"] else "同じ表現を別の場面で"
    result.update(reason="再挑戦" if retry else reason, alternate=True)
    return result


def _target(store, video):
    return target_for(store.settings(), video["lang"])


def _lines(store, video):
    return store.cues(video["id"], _target(store, video))


def video_lesson(store: Store, video_id: str, at: int | None = None) -> list[dict]:
    video = store.video(video_id)
    if not video:
        raise ValueError("動画が見つかりません")
    settings = store.settings()
    lines = None
    cards = []
    for row in store.rows(
        "SELECT m.*,c.end FROM misses m LEFT JOIN miss_ranges c ON c.miss_id=m.id "
        "WHERE m.video_id=? ORDER BY m.at DESC,m.id DESC",
        video_id,
    ):
        lines = lines or _lines(store, video)
        cards.append(_miss(video, lines, row))
    cards += suggestions(store, video, lines, settings["daily"], exclude=set())
    # A selected subtitle can be hours away from the automatically suggested scenes.
    if at is not None:
        selected = store.cues(video_id, _target(store, video), at, at + 1)
        if selected and all(card["start"] != at for card in cards):
            cards.append(_card(video, selected[0]))
    # A keypress, an exact caption bookmark and a suggestion may all point
    # to one clip. Prefer the requested mark, without deleting any records.
    clips = {}
    for card in cards:
        key = card["start"], card["end"]
        if key not in clips or (at is not None and card.get("at") == at):
            clips[key] = card
    return [coach.attach(store, card) for card in clips.values()]


def _unresolved(store):
    # The last caption at or before a mark is an indexed point lookup. Do
    # this even when today's graded slots are full, without decoding the
    # entire transcript for every mark still waiting for live captions.
    return store.rows(
        "SELECT m.*,c.end,v.title,COALESCE(("
        "SELECT u.end>m.pos-? FROM units u WHERE u.video_id=m.video_id AND u.start<=m.pos "
        "ORDER BY u.start DESC LIMIT 1),0) AS ready "
        "FROM misses m JOIN videos v ON v.id=m.video_id LEFT JOIN resolved_misses r ON r.miss_id=m.id "
        "LEFT JOIN miss_ranges c ON c.miss_id=m.id WHERE r.miss_id IS NULL ORDER BY m.at DESC,m.id DESC",
        REACTION_MS + GRACE_MS,
    )


def _options(store: Store, at: int, start: int, limit: int, reviewed, marks):
    # Act on explicit trouble spots before making additional suggestions.
    cache = {}
    extra = []
    first_miss = True
    for row in marks:
        if not row["ready"]:
            continue
        vid = row["video_id"]
        video = store.video(vid)
        if not video:
            continue
        if vid not in cache:
            cache[vid] = _lines(store, video)
        card = _miss(video, cache[vid], row)
        if not card["text"]:
            continue
        match = store.row(
            "SELECT p.id,COALESCE(MAX(r.id),0) AS last_review,MAX(r.at) AS reviewed_at "
            "FROM phrases p LEFT JOIN reviews r ON r.phrase_id=p.id "
            "WHERE p.video_id=? AND p.start=? AND p.text=? GROUP BY p.id",
            vid,
            card["start"],
            card["text"],
        )
        if match:
            if (match["reviewed_at"] or 0) >= start:
                continue
            card["last_review"] = match["last_review"]
        if first_miss:
            first_miss = False
            yield card
        else:
            extra.append(card)
            if len(extra) >= limit * 2:
                break
    for row in store.rows(
        "SELECT p.*,v.title,COALESCE((SELECT MAX(id) FROM reviews r WHERE r.phrase_id=p.id),0) AS last_review "
        "FROM phrases p LEFT JOIN videos v ON p.video_id=v.id WHERE p.learning=1 AND p.due_at<=? "
        "AND NOT EXISTS(SELECT 1 FROM reviews r WHERE r.phrase_id=p.id AND r.at>=?) "
        "ORDER BY p.due_at,p.id LIMIT ?",
        at,
        start,
        limit + 12,
    ):
        yield _saved(store, row, cache)
    yield from extra
    exclude = {
        _identity(r["text"], r["lang"]) for r in store.rows("SELECT text,lang FROM phrases WHERE learning=1")
    }
    # Offer a scene from each video before returning to the same broadcast.
    rest = []
    earlier = defaultdict(list)
    for card in reviewed:
        earlier[card["video_id"]].append(card)
    for row in store.rows(
        "SELECT v.id,MAX(w.last_at) AS recent, (SELECT MAX(r.at) FROM reviews r JOIN phrases p ON r.phrase_id=p.id "
        "WHERE p.video_id=v.id AND r.at<?) AS last_practice "
        "FROM videos v LEFT JOIN watches w ON v.id=w.video_id LEFT JOIN library l ON l.video_id=v.id "
        "WHERE (w.id IS NOT NULL OR l.video_id IS NOT NULL) AND EXISTS (SELECT 1 FROM units WHERE video_id=v.id) "
        "GROUP BY v.id ORDER BY last_practice ASC, recent DESC, (v.live='was_live') DESC,l.saved_at DESC,v.id",
        start,
    ):
        video = store.video(row["id"])
        cards = suggestions(
            store,
            video,
            cache.pop(row["id"], None),
            limit,
            exclude=exclude,
            watched_only=True,
            earlier=earlier.get(row["id"], ()),
        )
        if not cards:
            continue
        card = cards[0]
        card["reason"] = "視聴した動画" if row["recent"] else "保存した動画"
        if row["id"] in earlier:
            rest.extend(cards)
        else:
            yield card
            exclude.add(_identity(card["text"], card["lang"]))
            rest.extend(cards[1:])
    for card in rest:
        card["reason"] = "別の表現"
        yield card


def lesson(store: Store) -> dict:
    """Return at most today's allowance. Issue short-lived ids for Web/Muse answers."""
    at = now()
    start = day_start(at)
    limit = store.settings()["daily"]
    done = store.row("SELECT COUNT(DISTINCT phrase_id) AS n FROM reviews WHERE at>=?", start)["n"]
    since = int((datetime.fromtimestamp(start) - timedelta(days=6)).timestamp())
    progress = store.row(
        "SELECT COUNT(*) AS total,COUNT(DISTINCT r.phrase_id) AS expressions, "
        "COUNT(CASE WHEN s.alternate THEN 1 END) AS transfers, "
        "COUNT(CASE WHEN s.alternate AND r.grade=2 THEN 1 END) AS first_try "
        "FROM reviews r JOIN review_scenes s ON s.review_id=r.id WHERE r.at>=?",
        since,
    )
    result = {"limit": limit, "done": done, "day": start, "cards": [], "progress": progress}
    marks = _unresolved(store)
    pending = next((m for m in marks if not m["ready"]), None)
    if pending:
        # No grade or daily slot for a scene until its subtitle arrives.
        result["pending"] = {"video_id": pending["video_id"], "title": pending["title"], "at": pending["pos"]}
        job = store.row("SELECT state FROM archive_jobs WHERE video_id=?", pending["video_id"])
        if job and job["state"] in {"cancelled", "failed", "dismissed"}:
            result["pending"]["state"] = job["state"]
    if done >= limit:
        latest = next((m for m in marks if m["ready"]), None)
        if latest:
            result["latest_miss"] = {k: latest[k] for k in ("video_id", "title", "pos")}
        return result
    reviewed = store.rows(
        "SELECT p.text,p.lang,p.context,COALESCE(s.video_id,p.video_id) AS video_id,COALESCE(s.start,p.start) AS start, "
        "COALESCE(s.start,p.start) + (p.end-p.start) AS end "
        "FROM reviews r JOIN phrases p ON p.id=r.phrase_id LEFT JOIN review_scenes s ON s.review_id=r.id WHERE r.at>=?",
        start,
    )
    used = {_identity(r["text"], r["lang"]) for r in reviewed}
    positions = {(r["video_id"], r["start"]) for r in reviewed if r["video_id"]}
    for card in _options(store, at, start, limit, reviewed, marks):
        identity = _identity(card["text"], card["lang"])
        scene = (card["video_id"], card["start"])
        if identity in used or (card["video_id"] and scene in positions):
            continue
        used.add(identity)
        positions.add(scene)
        card = coach.attach(store, card)
        data = json.dumps(card, sort_keys=True, ensure_ascii=False)
        key = hashlib.sha256(f"{start}:{data}".encode()).hexdigest()[:20]
        result["cards"].append(card | {"key": key})
        if len(result["cards"]) >= limit - done:
            break
    with store.transaction():
        for card in result["cards"]:
            if card["text"] and (not card["video_id"] or store.video(card["video_id"])):
                store.run(
                    "INSERT OR IGNORE INTO lesson_cards(key,day,video_id,phrase_id,data) VALUES(?,?,?,?,?)",
                    card["key"],
                    start,
                    card["video_id"],
                    card.get("phrase"),
                    json.dumps(card, ensure_ascii=False),
                )
    return result


def review_day(store: Store, date: str | None = None) -> dict:
    """Open the issued scenes for one local study day. Only today's cards can be graded."""
    today = day_start(now())
    days = {
        datetime.fromtimestamp(row["day"]).date().isoformat(): row["day"]
        for row in store.rows("SELECT DISTINCT day FROM lesson_cards WHERE day < ? ORDER BY day DESC", today)
    }
    dates = {
        "today": datetime.fromtimestamp(today).date().isoformat(),
        "previous": list(days),
        "yesterday": (datetime.fromtimestamp(today).date() - timedelta(days=1)).isoformat(),
    }
    if date is None:
        return lesson(store) | dates
    if not isinstance(date, str) or date not in days:
        raise ValueError("この日の聞き取りは残っていません。")
    # Reopening a lesson after an edit may have issued another version of the same scene.
    # Keep the original order, preferring the graded version over a later draft.
    cards = {}
    for row in store.rows("SELECT data,graded FROM lesson_cards WHERE day=? ORDER BY rowid", days[date]):
        card = json.loads(row["data"])
        card.pop("key", None)
        scene = (card["video_id"], card["start"], card["text"])
        if scene not in cards or cards[scene]["grade"] is None:
            cards[scene] = card | {"grade": row["graded"]}
    return dates | {"day": days[date], "date": date, "cards": list(cards.values())}


def score(store: Store, key: str, grade: int) -> dict:
    """Only a card issued on this machine today can change the existing SM-2 schedule."""
    if type(grade) is not int or grade not in (0, 1, 2):
        raise ValueError("評価は 0、1、2 から選んでください")
    with store.transaction():
        start = day_start(now())
        row = store.row("SELECT * FROM lesson_cards WHERE key=? AND day=?", key, start)
        if not row:
            raise ValueError("今日の問題を読み直してください")
        if row["graded"] is not None:
            if row["graded"] != grade:
                raise ValueError("すでに評価した問題です")
            return {"recorded": False}
        done = store.row("SELECT COUNT(DISTINCT phrase_id) AS n FROM reviews WHERE at>=?", start)["n"]
        if done >= store.settings()["daily"]:
            raise ValueError("今日の分は終わりました")
        card = json.loads(row["data"])
        phrase_id = row["phrase_id"]
        if not phrase_id:
            existing = store.row(
                "SELECT * FROM phrases WHERE video_id=? AND start=? AND text=?",
                card["video_id"],
                card["start"],
                card["text"],
            )
            if existing:
                phrase_id = existing["id"]
                store.run("UPDATE phrases SET learning=1 WHERE id=?", phrase_id)
            else:
                phrase_id = store.run(
                    "INSERT INTO phrases(video_id,start,end,lang,text,tr,context,note,origin,created_at,due_at) "
                    "VALUES(?,?,?,?,?,?,?,?,?,?,?)",
                    card["video_id"],
                    card["start"],
                    card["end"],
                    card["lang"],
                    card["text"],
                    card["tr"],
                    card["context"],
                    card["note"],
                    "listen",
                    now(),
                    now(),
                )
        latest = store.row("SELECT MAX(id) AS id FROM reviews WHERE phrase_id=?", phrase_id)["id"] or 0
        if latest != card.get("last_review", 0):
            raise ValueError("復習の状態が変わりました。今日の問題を読み直してください")
        result = review.answer(store, phrase_id, grade)
        store.run(
            "INSERT INTO review_scenes(review_id,video_id,start,alternate) "
            "SELECT MAX(id),?,?,? FROM reviews WHERE phrase_id=?",
            card["video_id"],
            card["start"],
            int(bool(card.get("alternate"))),
            phrase_id,
        )
        if card.get("miss"):
            store.run("INSERT OR REPLACE INTO resolved_misses VALUES(?,?)", card["miss"], now())
        store.run("UPDATE lesson_cards SET graded=?,phrase_id=? WHERE key=?", grade, phrase_id, key)
        return {"recorded": True, "due_at": result["due_at"]}
