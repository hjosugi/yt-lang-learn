"""Improve machine translations with surrounding speech, retaining the actual caption clock."""

from __future__ import annotations

import json
import re

from . import quality
from .ai import AIError, lang_name
from .text import Unit

CHUNK = 30


def prompt(rows, before, after, language, target):
    return (
        f"Translate informal {lang_name(language)} video speech to compact, natural spoken {lang_name(target)} subtitles. "
        "Use context to identify discourse markers, hedges, banter, irony and phrasal verbs. Some lines are fragments "
        "of a longer utterance. Translate each part ONCE, never repeat its neighbours. Preserve uncertainty, negation, "
        "names, numbers, jokes and speaker register. Do not invent absent information or infer gender from a fragment. "
        "For corrupted audio transcripts translate only what is clear. Leave unintelligible names as heard. "
        "Keep the original wording including contractions and slang. Supply corrected source only for obvious spelling "
        "or punctuation fixes. Never supply an explanation. Output compact JSON with all consecutive zero-based "
        'indices exactly once: {"c":[[index,"translation"],[index,"translation","optional corrected source"],...]}. '
        f"Return exactly {len(rows)} rows, starting at 0 and ending at {len(rows) - 1}. "
        "Do not merge fragments. Keep repeated words, fillers and even identical rows at separate indices. "
        "Translate all rows in lines, none from before or after.\n\n"
        + json.dumps(
            {"before": before, "lines": [[i, c["text"]] for i, c in enumerate(rows)], "after": after},
            ensure_ascii=False,
            separators=(",", ":"),
        )
    )


def check(value, rows):
    data = value.get("c")
    if not isinstance(data, list) or len(data) != len(rows):
        received = len(data) if isinstance(data, list) else 0
        raise AIError(
            f"字幕は{len(rows)}行のうち{received}行が返りました。行数が合わないため前の訳を残しました。"
        )
    result = []
    for index, (row, item) in enumerate(zip(rows, data, strict=True)):
        if (
            not isinstance(item, list)
            or len(item) not in (2, 3)
            or type(item[0]) is not int
            or item[0] != index
        ):
            raise AIError("字幕行の順番が変わったため前の訳を残しました。")
        tr = item[1]
        if not isinstance(tr, str) or not tr.strip() or len(tr) > max(180, 5 * len(row["text"])):
            raise AIError("字幕に使えない行があり、前の訳を残しました。")
        text = row["text"]
        if len(item) == 3 and isinstance(item[2], str) and item[2].strip():
            # Keep the voice and wording. Do not accept semantic rewrites as corrections.
            source = " ".join(item[2].split())
            if letters(text) and letters(source) == letters(text):
                text = source
        result.append((Unit(row["start"], row["end"], text), " ".join(tr.split())))
    return result


def plain(row):
    """Nothing but this machine's own translation so far."""
    return quality.rank(row["engine"]) <= quality.rank(quality.LOCAL)


def letters(text):
    return re.sub(r"[^\w]+", "", text.casefold())


def run(store, video_id, engine, limit=1, say=print, from_ms=0, chunk=CHUNK):
    video = store.video(video_id)
    if not video:
        raise ValueError("先に動画を登録してください")
    if not video["lang"]:
        raise ValueError("字幕の言語を確認してください")
    target = engine.target(video)
    rows = store.cues(video_id, target)
    if not rows:
        raise ValueError("先に字幕を準備してください")
    if not 1 <= chunk <= 160 or limit < 0:
        raise ValueError("1回の行数は1～160、回数は0以上にしてください")
    count = calls = 0
    i = 0
    while i < len(rows) and (limit == 0 or calls < limit):
        row = rows[i]
        if row["start"] < from_ms or not plain(row):
            i += 1
            continue
        end = i
        chars = 0
        while end < len(rows) and end < i + chunk and plain(rows[end]):
            chars += len(rows[end]["text"])
            if end > i and chars > 7000:
                break
            end += 1
        part = rows[i:end]
        request = prompt(
            part,
            [x["text"] for x in rows[max(0, i - 3) : i]],
            [x["text"] for x in rows[end : end + 3]],
            video["lang"],
            target,
        )
        _, result = engine.ai.ask(
            "muse", lambda _p, request=request: request, lambda value, part=part: check(value, part)
        )
        with store.transaction():
            # Another process may have refreshed a live archive or changed the language while we waited.
            current = store.video(video_id)
            if not current or engine.target(current) != target:
                raise ValueError("動画か言語が変わりました。もう一度実行してください")
            latest = [
                r for r in store.cues(video_id, target) if part[0]["start"] <= r["start"] <= part[-1]["start"]
            ]
            if latest != part:
                raise ValueError("字幕が更新されました。前の作業を残して停止します")
            store.add_cues(video_id, target, result, "muse")
        count += len(result)
        calls += 1
        say(f"Muse で調整　{count}行　{calls}回　{part[-1]['end'] // 1000}秒まで")
        i = end
    return count
