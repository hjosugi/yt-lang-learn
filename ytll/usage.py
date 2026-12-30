"""Read the signed-in CLI's plan limits on demand, without starting a model turn."""

from __future__ import annotations

import json
import shutil
import subprocess
import tempfile
import threading
import time
from datetime import datetime

from . import __version__, allowance

PROVIDERS = ("claude", "codex", "hermes", "muse")
CLAUDE_WINDOWS = {
    "five_hour": "5時間",
    "seven_day": "週間",
    "seven_day_opus": "週間（Opus）",
    "seven_day_sonnet": "週間（Sonnet）",
    "seven_day_oauth_apps": "週間（連携アプリ）",
}
HERMES_WINDOWS = {
    "session": "セッション",
    "current session": "セッション",
    "5h": "5時間",
    "weekly": "週間",
    "current week": "週間",
    "7d": "週間",
    "monthly": "月間",
    "daily": "日間",
    "opus week": "週間（Opus）",
    "sonnet week": "週間（Sonnet）",
    "api key quota": "API",
}
PLANS = {p.lower(): p for p in ("Free", "Plus", "Pro", "Team", "Business", "Enterprise", "Max", "Go", "Edu")}
PLANS.update({"prolite": "Pro Lite", "pro_lite": "Pro Lite"})
TIMEOUT = 10


def installed():
    return [name for name in PROVIDERS if shutil.which(name)]


def _request(proc, message, request_id):
    """Keep stdin open through the reply. Notifications can arrive between replies."""
    print(json.dumps(message), file=proc.stdin, flush=True)
    for line in proc.stdout:
        event = json.loads(line)
        if event.get("type") == "control_response":
            reply = event["response"]
            if reply.get("request_id") == request_id:
                if reply["subtype"] != "success":
                    raise ValueError
                return reply["response"]
        elif event.get("id") == request_id:
            return event["result"]
    raise ValueError


def _rpc(provider):
    args = (
        ["codex", "app-server", "--stdio"]
        if provider == "codex"
        else [
            "claude",
            "-p",
            "--input-format",
            "stream-json",
            "--output-format",
            "stream-json",
            "--verbose",
            "--no-session-persistence",
            "--disable-slash-commands",
            "--tools",
            "",
            "--strict-mcp-config",
            "--setting-sources",
            "",
        ]
    )
    with (
        tempfile.TemporaryDirectory(prefix="ytll-usage-") as cwd,
        subprocess.Popen(
            args,
            cwd=cwd,
            env=allowance.environment(),
            text=True,
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
        ) as proc,
    ):
        timer = threading.Timer(TIMEOUT, proc.kill)
        timer.start()
        try:
            if provider == "codex":
                client = {"name": "ytll", "title": "yt-lang-learn", "version": __version__}
                _request(proc, {"id": 1, "method": "initialize", "params": {"clientInfo": client}}, 1)
                print('{"method":"initialized"}', file=proc.stdin, flush=True)
                return _request(proc, {"id": 2, "method": "account/rateLimits/read"}, 2)

            def control(kind):
                return _request(
                    proc, {"type": "control_request", "request_id": kind, "request": {"subtype": kind}}, kind
                )

            control("initialize")
            return control("get_usage")
        finally:
            proc.terminate()
            try:
                proc.wait(timeout=1)
            except subprocess.TimeoutExpired:
                proc.kill()
            timer.cancel()


def _duration(minutes, fallback):
    if type(minutes) is not int or minutes <= 0:
        return fallback
    if minutes == 10080:
        return "週間"
    if minutes % 1440 == 0:
        return f"{minutes // 1440}日間"
    if minutes % 60 == 0:
        return f"{minutes // 60}時間"
    return f"{minutes}分"


def _summary(provider, data, now):
    # Whitelist the fields we return. CLI replies may include private account details.
    windows = []
    plan = ""

    def add(label, used, reset):
        if type(used) not in (int, float) or not 0 <= used < 10000:
            return
        if isinstance(reset, str):
            try:
                reset = datetime.fromisoformat(reset).timestamp()
            except (ValueError, OverflowError, OSError):
                return
        if reset is not None and (type(reset) not in (int, float) or not now < reset < now + 366 * 86400):
            return
        windows.append({"label": label, "used": min(used, 100), "reset": reset})

    if provider == "codex":
        limits = (data.get("rateLimitsByLimitId") or {}).get("codex") or data.get("rateLimits") or {}
        plan = limits.get("planType")
        for key, label in [("primary", "利用枠"), ("secondary", "追加の利用枠")]:
            item = limits.get(key)
            if isinstance(item, dict):
                add(
                    _duration(item.get("windowDurationMins"), label),
                    item.get("usedPercent"),
                    item.get("resetsAt"),
                )
    elif provider == "claude":
        plan = data.get("subscription_type")
        for key, label in CLAUDE_WINDOWS.items():
            item = (data.get("rate_limits") or {}).get(key)
            if isinstance(item, dict) and data.get("rate_limits_available") is not False:
                add(label, item.get("utilization"), item.get("resets_at"))
    elif provider == "hermes":
        plan = data.get("plan")
        for index, item in enumerate(data.get("windows") or [], 1):
            if isinstance(item, dict):
                label = HERMES_WINDOWS.get(str(item.get("label")).lower(), f"利用枠 {index}")
                add(label, item.get("used_percent"), item.get("resets_at"))
    else:
        for window in allowance.windows(data, now):
            add(*window)
    if not windows:
        raise ValueError
    return {"plan": PLANS.get(str(plan).lower(), ""), "windows": windows, "checked_at": now}


def read(provider):
    if provider not in PROVIDERS:
        raise ValueError("使用率を確認するサービスを選んでください。")
    try:
        data = _rpc(provider) if provider in ("claude", "codex") else allowance.fetch(provider)
        return _summary(provider, data, int(time.time()))
    except FileNotFoundError:
        return {"error": "このPCにインストールされていません。"}
    except PermissionError:
        if provider in ("hermes", "muse"):
            command = "hermes model" if provider == "hermes" else "muse login"
            return {
                "error": f"使用率を取得できません。端末で {command} を実行し、ログインを確認してください。"
            }
        return {"error": "使用率を取得できません。端末で起動できるか確認してください。"}
    except (OSError, ValueError, KeyError, AttributeError, TypeError, subprocess.TimeoutExpired):
        return {"error": "使用率を取得できません。ログイン状態とプランの対応状況を確認してください。"}
