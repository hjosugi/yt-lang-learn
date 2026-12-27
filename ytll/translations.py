"""Local subtitle corrections. Keep the source, word clock and review cards intact."""

from __future__ import annotations

from .text import target_for


def reapply(store, video, starts, target=None):
    """Keep an override only on an exact match, never move it to an adjacent line."""
    if not store.row("SELECT 1 FROM translation_edits WHERE video_id=? LIMIT 1", video):
        return
    sql = "SELECT * FROM translation_edits WHERE video_id=? AND start BETWEEN ? AND ?"
    if not starts:
        return
    args = (video, min(starts), max(starts))
    edits = store.rows(sql, *args) if target is None else store.rows(sql + " AND target=?", *args, target)
    for edit in edits:
        key = (video, edit["target"], edit["start"])
        cue = store.row("SELECT * FROM cues WHERE video_id=? AND target=? AND start=?", *key)
        if cue:
            if cue["engine"] == "edited" or cue["text"] != edit["text"] or cue["end"] != edit["end"]:
                continue
            # A newer translation can become the restore point. Do not discard the user's wording.
            store.run(
                "UPDATE translation_edits SET prior=?,provider=? WHERE video_id=? AND target=? AND start=? AND end=? AND text=?",
                cue["tr"],
                cue["engine"],
                *key,
                cue["end"],
                cue["text"],
            )
        elif target is not None or not store.row(
            "SELECT 1 FROM units WHERE video_id=?1 AND start=?3 AND end=?4 AND text=?5 "
            "AND NOT EXISTS (SELECT 1 FROM cues WHERE video_id=?1 AND target=?2 AND start<?3 AND end>?3)",
            *key,
            edit["end"],
            edit["text"],
        ):
            continue
        store.run(
            "INSERT OR REPLACE INTO cues VALUES(?,?,?,?,?,?,'edited')",
            *key,
            edit["end"],
            edit["text"],
            edit["tr"],
        )


def edit(store, video, target, changes):
    """Apply all the changed lines of a passage together. Reject stale forms."""
    if not isinstance(changes, list) or not 1 <= len(changes) <= 128:
        raise ValueError("変更する字幕を選んでください")
    with store.transaction():
        current = store.video(video)
        settings = store.settings()
        if not current or target != target_for(settings, current["lang"]):
            raise ValueError("動画か翻訳先が変わりました。字幕を開き直してください")
        rows = {c["start"]: c for c in store.cues(video, target)}
        for change in changes:
            if not isinstance(change, dict) or type(change.get("start")) is not int:
                raise ValueError("字幕の位置を確認してください")
            row = rows.pop(change["start"], None)
            if not row or any(change.get(k) != row[k] for k in ("end", "text", "tr")):
                raise ValueError("字幕が更新されました。開き直して変更を確認してください")
            key = (video, target, row["start"], row["end"], row["text"])
            match = " WHERE video_id=? AND target=? AND start=? AND end=? AND text=?"
            if change.get("restore") is True:
                original = store.row("SELECT prior,provider FROM translation_edits" + match, *key)
                if not original or row["engine"] != "edited":
                    raise ValueError("元の訳が見つかりません")
                store.run("DELETE FROM translation_edits" + match, *key)
                if not original["provider"]:
                    store.run("DELETE FROM cues" + match, *key)
                    continue
                text, provider = original["prior"], original["provider"]
            else:
                value = change.get("value")
                if not isinstance(value, str) or not value.strip() or len(value) > 1000 or "\0" in value:
                    raise ValueError("訳は1～1,000文字で入力してください")
                text, provider = " ".join(value.split()), "edited"
                if text == row["tr"]:
                    continue
                store.run(
                    "INSERT INTO translation_edits VALUES(?,?,?,?,?,?,?,?) "
                    "ON CONFLICT(video_id,target,start,end,text) DO UPDATE SET tr=excluded.tr",
                    *key,
                    text,
                    row["tr"],
                    row["engine"],
                )
            store.run("INSERT OR REPLACE INTO cues VALUES(?,?,?,?,?,?,?)", *key, text, provider)
        store.bump(video)
    return {"saved": len(changes)}
