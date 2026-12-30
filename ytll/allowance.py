"""Read just the subscription counters reported by Muse, without a model turn."""

from __future__ import annotations

import json
import os
import subprocess
import tempfile
import time
from datetime import datetime

UNKNOWN = {"busy": False, "message": "利用枠を確認できません。端末で muse usage を確認してください。"}


def environment():
    # Do not select a metered API through the parent shell.
    exclude = {
        "META_API_KEY",
        "MODEL_API_KEY",
        "OPENAI_API_KEY",
        "ANTHROPIC_API_KEY",
        "ANTHROPIC_AUTH_TOKEN",
        "CODEX_API_KEY",
        "CLAUDE_CODE_USE_BEDROCK",
        "CLAUDE_CODE_USE_VERTEX",
        "CLAUDE_CODE_USE_FOUNDRY",
    }
    return {k: v for k, v in os.environ.items() if k not in exclude}


def windows(data, at):
    limits = data.get("allowance") if isinstance(data, dict) else None
    if not isinstance(limits, dict):
        return
    for key, label in [("window", "短時間"), ("weekly", "週間")]:
        item = limits.get(key)
        if not isinstance(item, dict):
            continue
        percent, ms = item.get("usedPercent"), item.get("resetsAtMs")
        if type(percent) not in (int, float) or not 0 <= percent < 10000:
            continue
        if type(ms) not in (int, float) or not at * 1000 < ms < (at + 32 * 86400) * 1000:
            continue
        yield label, percent, ms / 1000


def describe(data, at):
    used, resets = [], []
    for label, percent, reset in windows(data, at):
        if percent >= 100:
            resets.append(reset)
            used.append(f"{label}の上限に到達")
        else:
            used.append(f"{label} {percent:g}% 使用")
    if not used:
        return UNKNOWN
    if resets:
        limit = max(resets)
        when = datetime.fromtimestamp(limit).strftime("%m/%d %H:%M:%S")
        return {
            "busy": True,
            "until": limit,
            "message": "Muse　" + "、".join(used) + f"。再開予定 {when}（PC の時刻）",
        }
    return {"busy": False, "message": "Muse　" + "、".join(used)}


def fetch(provider="muse"):
    if provider not in ("muse", "hermes"):
        raise ValueError("未対応のサービスです。")
    with tempfile.TemporaryDirectory(prefix="ytll-usage-") as cwd:
        done = subprocess.run(
            [provider, "usage", "--json"],
            cwd=cwd,
            env=environment(),
            stdin=subprocess.DEVNULL,
            capture_output=True,
            timeout=8,
            check=False,
        )
    if done.returncode:
        if b"401" in (done.stderr or b"") or b"no credential" in (done.stderr or b""):
            raise PermissionError
        raise ValueError
    return json.loads(done.stdout)


def check():
    try:
        return describe(fetch(), time.time())
    except (OSError, ValueError, subprocess.TimeoutExpired):
        return UNKNOWN
