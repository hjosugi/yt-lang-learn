#!/usr/bin/env python3
"""今日復習するフレーズを表示する。Hermes の cron から --no-agent で呼ぶので AI のトークンは使わない。

データは `ytll backup` が Google Drive に置いた review.json を読む。出力が空なら Hermes は何も送らない。
標準ライブラリと rclone だけで動くので、yt-lang-learn を入れていない端末でも使える。
"""

import json
import os
import subprocess
import sys
import time

SOURCE = os.environ.get("YTLL_REVIEW", "gdrive:yt-lang-learn/review.json")
LIMIT = 8


def load(source):
    if os.path.exists(source):
        with open(source, encoding="utf-8") as handle:
            return json.load(handle)
    done = subprocess.run(["rclone", "cat", source], capture_output=True, text=True, timeout=60)
    if done.returncode != 0:
        sys.exit(f"review.json を読めません: {done.stderr.strip()[-200:]}")
    return json.loads(done.stdout)


def message(data, at):
    due = [card for card in data["cards"] if card["due_at"] <= at]
    if not due:
        return ""
    lines = [f"今日の復習: {len(due)} 件"]
    for card in due[:LIMIT]:
        lines += ["", card["text"], f"  {card['tr']}"]
        if card.get("video_id"):
            lines.append(f"  https://youtu.be/{card['video_id']}?t={card['start'] // 1000}")
    if len(due) > LIMIT:
        lines += ["", f"ほか {len(due) - LIMIT} 件"]
    return "\n".join(lines)


if __name__ == "__main__":
    text = message(load(SOURCE), time.time())
    if text:
        print(text)
