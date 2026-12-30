import subprocess
import sys
import time
from datetime import UTC, datetime

import pytest

from ytll import usage

NOW = 1_798_600_000
RESET = NOW + 1200
ISO = datetime.fromtimestamp(RESET, UTC).isoformat()


def test_codex_uses_duration_not_position_or_duplicate_limits():
    week = {"usedPercent": 11, "windowDurationMins": 10080, "resetsAt": RESET}
    limits = {"primary": week, "planType": "prolite", "credits": {"balance": "private"}}
    result = usage._summary("codex", {"rateLimits": limits, "rateLimitsByLimitId": {"codex": limits}}, NOW)
    assert result == {
        "checked_at": NOW,
        "plan": "Pro Lite",
        "windows": [{"label": "週間", "used": 11, "reset": RESET}],
    }
    limits["secondary"] = {"usedPercent": 0, "windowDurationMins": 300}
    assert usage._summary("codex", {"rateLimits": limits}, NOW)["windows"][1] == {
        "label": "5時間",
        "used": 0,
        "reset": None,
    }


def test_claude_distinguishes_account_and_model_limits():
    data = {
        "subscription_type": "max",
        "rate_limits_available": True,
        "rate_limits": {
            "five_hour": {"utilization": 0.5, "resets_at": ISO},
            "seven_day": {"utilization": 100, "resets_at": ISO},
            "seven_day_sonnet": {"utilization": 15},
            "seven_day_opus": None,
            "extra_usage": {"utilization": 86},
        },
    }
    assert usage._summary("claude", data, NOW) == {
        "plan": "Max",
        "checked_at": NOW,
        "windows": [
            {"label": "5時間", "used": 0.5, "reset": RESET},
            {"label": "週間", "used": 100, "reset": RESET},
            {"label": "週間（Sonnet）", "used": 15, "reset": None},
        ],
    }
    data["rate_limits_available"] = False
    with pytest.raises(ValueError):
        usage._summary("claude", data, NOW)


def test_muse_and_hermes_keep_only_public_limits():
    data = {"allowance": {"weekly": {"usedPercent": 101, "resetsAtMs": RESET * 1000}}}
    assert usage._summary("muse", data, NOW)["windows"] == [{"label": "週間", "used": 100, "reset": RESET}]
    data = {
        "plan": "private",
        "details": ["private"],
        "windows": [{"label": "Monthly", "used_percent": 42, "resets_at": ISO, "detail": "private"}],
    }
    assert usage._summary("hermes", data, NOW) == {
        "plan": "",
        "checked_at": NOW,
        "windows": [{"label": "月間", "used": 42, "reset": RESET}],
    }


@pytest.mark.parametrize(
    "item",
    [
        {},
        {"usedPercent": "10"},
        {"usedPercent": True},
        {"usedPercent": -1},
        {"usedPercent": 0, "resetsAt": NOW},
        {"usedPercent": 50, "resetsAt": "unavailable"},
        {"usedPercent": float("nan")},
        {"usedPercent": float("inf")},
    ],
)
def test_missing_invalid_or_expired_is_unknown(item):
    with pytest.raises(ValueError):
        usage._summary("codex", {"rateLimits": {"primary": item}}, NOW)


@pytest.mark.parametrize("provider", ["codex", "claude"])
def test_control_messages_never_start_a_model_turn(provider, monkeypatch, tmp_path):
    # The CLI needs a live stdin until it sends the second response.
    command = tmp_path / provider
    command.write_text(
        f"#!{sys.executable}\n"
        + """
import json, sys, os
assert "OPENAI_API_KEY" not in os.environ
assert "ANTHROPIC_API_KEY" not in os.environ
def send(obj):
    print(json.dumps(obj), flush=True)
send({"method":"notification"})
if sys.argv[1] == "app-server":
    assert sys.argv[2:] == ["--stdio"]
    first = json.loads(input())
    assert first["method"] == "initialize"
    send({"id":first["id"],"result":{}})
    assert json.loads(input()) == {"method":"initialized"}
    second = json.loads(input())
    assert second == {"id":2,"method":"account/rateLimits/read"}
    send({"id":2,"result":{"rateLimits":{"primary":{"usedPercent":39}},"other":"private"}})
else:
    assert "--no-session-persistence" in sys.argv
    for kind, data in [("initialize",{"email":"private"}),("get_usage",{"rate_limits":{"seven_day":{"utilization":39}}})]:
        message = json.loads(input())
        assert message["type"] == "control_request" and message["request"] == {"subtype":kind}
        send({"type":"control_response","response":{
            "request_id":message["request_id"],"subtype":"success","response":data}})
"""
    )
    command.chmod(0o700)
    monkeypatch.setenv("PATH", str(tmp_path))
    monkeypatch.setenv("OPENAI_API_KEY", "unused")
    monkeypatch.setenv("ANTHROPIC_API_KEY", "unused")
    assert usage.installed() == [provider]
    result = usage.read(provider)
    assert result["windows"][0]["used"] == 39 and "private" not in str(result)


def test_unresponsive_cli_is_stopped(tmp_path, monkeypatch):
    cli = tmp_path / "codex"
    cli.write_text(f"#!{sys.executable}\nimport time\ntime.sleep(10)\n")
    cli.chmod(0o700)
    monkeypatch.setenv("PATH", str(tmp_path))
    monkeypatch.setattr(usage, "TIMEOUT", 0.2)
    before = time.monotonic()
    assert "error" in usage.read("codex")
    assert time.monotonic() - before < 3
    assert "インストール" in usage.read("claude")["error"]


def test_connection_error_is_localized_without_cli_output(monkeypatch):
    def failed(args, **kwargs):
        assert args == ["hermes", "usage", "--json"] and kwargs["timeout"]
        return subprocess.CompletedProcess(args, 1, b"", b"HTTP 401 private")

    monkeypatch.setattr(subprocess, "run", failed)
    result = usage.read("hermes")
    assert "ログイン" in result["error"] and "private" not in str(result)
