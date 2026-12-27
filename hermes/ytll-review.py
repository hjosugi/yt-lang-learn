#!/usr/bin/env python3
"""Show one short, spoiler-free invitation. Run locally, or read an explicit backup."""

import json
import os
import shutil
import subprocess
import sys
import time


def load(source):
    if os.path.exists(source):
        with open(source, encoding="utf-8") as handle:
            return json.load(handle)
    done = subprocess.run(["rclone", "cat", source], capture_output=True, text=True, timeout=60)
    if done.returncode != 0:
        sys.exit("指定された review.json を読み込めませんでした")
    return json.loads(done.stdout)


def message(data, at):
    if "remaining" in data:
        count = data["remaining"]
    elif data.get("day", 0) <= at < data.get("until", 0):
        count = data["today"]
    else:
        due = sum(c["due_at"] <= at for c in data["cards"])
        count = min(data.get("daily", 3), due)
    if not count:
        return ""
    return f"今日の聞き取り　あと{count}問\nhttp://127.0.0.1:4820/#review\nMuse で復習　ytll study"


if __name__ == "__main__":
    source = os.environ.get("YTLL_REVIEW")
    if source:
        data = load(source)
    elif shutil.which("ytll"):
        data = json.loads(subprocess.check_output(["ytll", "muse", "--next"], timeout=60, text=True))
    else:
        sys.exit("ytll をインストールするか、YTLL_REVIEW に review.json の場所を指定してください。")
    text = message(data, time.time())
    if text:
        print(text)
