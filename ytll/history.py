"""Cumulative playback reports and optional Google Takeout watch-history.json import."""

from __future__ import annotations

import json
import re
from datetime import datetime
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

from .db import Store, now
from .youtube import VIDEO_ID


def snapshot(store: Store, video_id: str, body: dict) -> bool:
    key = body.get("session")
    if not isinstance(key, str) or not re.fullmatch(r"[a-zA-Z0-9-]{8,64}", key):
        raise ValueError("視聴記録の識別子がありません")
    fields = ("seq", "started", "at", "first", "pos", "total")
    if any(type(body.get(key)) is not int or not 0 <= body[key] < 1 << 48 for key in fields):
        raise ValueError("再生位置や視聴時間が不正です")
    if not 0 < body["started"] <= body["at"] <= now() + 300:
        raise ValueError("視聴日時が不正です")
    spans = body.get("spans", [])
    if (
        not isinstance(spans, list)
        or len(spans) > 4096
        or any(
            not isinstance(pair, list)
            or len(pair) != 2
            or any(type(n) is not int for n in pair)
            or not 0 <= pair[0] <= pair[1] < 1 << 48
            for pair in spans
        )
    ):
        raise ValueError("視聴区間が不正です")
    with store.transaction():
        if not store.video(video_id):
            store.touch_video(
                video_id,
                str(body.get("title") or "")[:300],
                str(body.get("channel") or "")[:200],
                body["duration"]
                if type(body.get("duration")) is int and 0 < body["duration"] < 1 << 32
                else 0,
            )
        return store.session(video_id, "tab:" + key, *(body[k] for k in fields), spans)


def takeout_id(url: str) -> str | None:
    try:
        parsed = urlsplit(url)
        pieces = parsed.path.strip("/").split("/")
        if parsed.hostname == "youtu.be":
            candidate = pieces[0]
        elif parsed.hostname in {"youtube.com", "www.youtube.com", "m.youtube.com", "music.youtube.com"}:
            if pieces[0] == "watch":
                candidate = parse_qs(parsed.query).get("v", [""])[0]
            elif len(pieces) >= 2 and pieces[0] in {"shorts", "live", "embed"}:
                candidate = pieces[1]
            else:
                return None
        else:
            return None
        return candidate if VIDEO_ID.fullmatch(candidate) else None
    except (ValueError, TypeError, AttributeError):
        return None


def import_takeout(store: Store, path: Path, *, captions: bool = False) -> dict:
    """Import recorded dates only. Never open a URL from the archive or guess viewing duration."""
    return import_entries(store, json.loads(path.read_text(encoding="utf-8-sig")), captions=captions)


def import_entries(store: Store, entries: list, *, captions: bool = False) -> dict:
    if not isinstance(entries, list):
        raise ValueError("Google Takeout の再生履歴 JSON を指定してください")
    counts = {"added": 0, "duplicates": 0, "skipped": 0}
    if captions:
        counts["queued"] = 0
    # One transaction per chunk keeps the UI responsive even on a large archive.
    for offset in range(0, len(entries), 500):
        with store.transaction():
            for item in entries[offset : offset + 500]:
                vid = takeout_id(item.get("titleUrl", "")) if isinstance(item, dict) else None
                try:
                    date = datetime.fromisoformat(item["time"]) if vid else None
                    at = int(date.timestamp()) if date and date.tzinfo else 0
                except (KeyError, TypeError, ValueError, OverflowError, OSError):
                    at = 0
                if not vid or not at or not 0 < at <= now() + 300:
                    counts["skipped"] += 1
                    continue
                extra = item.get("subtitles")
                channel = (
                    extra[0].get("name")
                    if isinstance(extra, list) and extra and isinstance(extra[0], dict)
                    else ""
                )
                title = re.sub(r"^Watched | を視聴しました$", "", str(item.get("title") or ""))
                if not store.video(vid):
                    store.touch_video(vid, title[:300], str(channel or "")[:200])
                key = f"takeout:{vid}:{at}:{date.microsecond}"
                # A matching extension viewing already contains better timing information.
                known = store.row(
                    "SELECT 1 FROM watches w JOIN sessions s ON s.watch_id=w.id WHERE w.video_id=? AND s.key LIKE 'tab:%' AND ? BETWEEN w.started_at-5 AND w.last_at+5 LIMIT 1",
                    vid,
                    at,
                )
                made = not known and store.session(vid, key, 0, at, at, 0, 0, 0, [])
                counts["added" if made else "duplicates"] += 1
                # Re-import can request captions for an earlier history-only import.
                # Only a validated video id is queued. No media or arbitrary URL is saved.
                if captions:
                    counts["queued"] += int(store.queue_captions(vid, at, imported=True))
    return counts
