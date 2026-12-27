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


def describe(data, at):
    limits = data.get("allowance") if isinstance(data, dict) else None
    if not isinstance(limits, dict):
        return UNKNOWN
    used, resets = [], []
    for key, label in [("window", "短時間"), ("weekly", "週間")]:
        item = limits.get(key)
        if not isinstance(item, dict):
            continue
        percent, ms = item.get("usedPercent"), item.get("resetsAtMs")
        if type(percent) not in (int, float) or not 0 <= percent < 10000:
            continue
        if type(ms) not in (int, float) or not at * 1000 < ms < (at + 32 * 86400) * 1000:
            continue
        if percent >= 100:
            resets.append(ms / 1000)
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


def check():
    try:
        with tempfile.TemporaryDirectory(prefix="ytll-usage-") as cwd:
            done = subprocess.run(
                ["muse", "usage", "--json"],
                cwd=cwd,
                env=environment(),
                stdin=subprocess.DEVNULL,
                stdout=subprocess.PIPE,
                stderr=subprocess.DEVNULL,
                timeout=8,
                check=False,
            )
        if not done.returncode:
            return describe(json.loads(done.stdout), time.time())
    except (OSError, ValueError, subprocess.TimeoutExpired):
        pass
    return UNKNOWN
