import json
import subprocess
import time

import pytest

from ytll import ai, allowance
from ytll.db import Store
from ytll.engine import Engine
from ytll.text import Unit


def test_only_timing_and_percentages_leave_the_usage_process(monkeypatch):
    at = int(time.time())
    usage = {
        "allowance": {
            "window": {"usedPercent": 101, "resetsAtMs": (at + 1200) * 1000},
            "weekly": {"usedPercent": 38, "resetsAtMs": (at + 2000) * 1000},
        },
        "other": "private",
    }

    def fake(cmd, **kwargs):
        assert cmd == ["muse", "usage", "--json"]
        assert "META_API_KEY" not in kwargs["env"]
        return subprocess.CompletedProcess(cmd, 0, json.dumps(usage).encode())

    monkeypatch.setenv("META_API_KEY", "unused")
    monkeypatch.setattr(allowance.subprocess, "run", fake)
    result = allowance.check()
    assert result["busy"] and result["until"] == at + 1200
    assert "再開予定" in result["message"] and "38%" in result["message"]
    assert "private" not in str(result)
    usage["allowance"]["weekly"]["usedPercent"] = 100
    assert allowance.check()["until"] == at + 2000
    assert allowance.describe(usage, at + 2100) == allowance.UNKNOWN


def test_unreported_allowance_is_not_a_lockout(monkeypatch):
    def fail(cmd, **kwargs):
        raise subprocess.TimeoutExpired(cmd, 8)

    monkeypatch.setattr(allowance.subprocess, "run", fail)
    assert not allowance.check()["busy"]
    assert (
        allowance.describe({"allowance": {"weekly": {"usedPercent": "100", "resetsAtMs": 9000}}}, 1)
        == allowance.UNKNOWN
    )


def test_reported_limit_keeps_the_transcript_and_never_sends_it(monkeypatch):
    invocations = []

    def mock():
        invocations.append("usage")
        return {"busy": True, "until": time.time() + 240, "message": "利用枠の上限"}

    monkeypatch.setattr(allowance, "check", mock)
    monkeypatch.setattr(ai.shutil, "which", lambda name: name)
    monkeypatch.setattr(ai.subprocess, "run", lambda *args, **kwargs: pytest.fail("unexpected model request"))
    store = Store(":memory:")
    try:
        vid = "123456789ab"
        store.touch_video(vid)
        store.set_video(vid, lang="en")
        batch = [Unit(0, 900, "No way.")]
        store.add_units(vid, batch)
        engine = Engine(store)
        engine.translate(store.video(vid), batch, "muse")
        assert not engine._tries and "上限" in engine.status[vid]["ai"]
        assert store.pending_units(vid, "ja", 0, 1000) == batch
        assert engine.ai.candidates("muse") == []
        with pytest.raises(ai.MuseBusy, match="上限"):
            engine.ai.ask("muse", lambda _: "", lambda _: True)
        assert invocations == ["usage"]
    finally:
        store.close()
