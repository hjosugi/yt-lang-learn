import json
import subprocess
import threading

import pytest

from ytll import ai, usage, video_usage
from ytll.db import Store, now
from ytll.engine import Engine
from ytll.text import Unit
from ytll.video_usage import Meter, changes, record, report

VIDEO = "abcdefghijk"
NEXT = "abcdefghijl"


def reading(weekly, five=10, *, reset=900, plan="Plus"):
    return {
        "plan": plan,
        "checked_at": 500,
        "windows": [
            {"label": "5時間", "used": five, "reset": reset},
            {"label": "週間", "used": weekly, "reset": 2000},
        ],
    }


@pytest.fixture
def store():
    store = Store(":memory:")
    for vid in (VIDEO, NEXT):
        store.touch_video(vid, "Title", duration=100)
        store.set_video(vid, source="manual:en", lang="en", checked_at=now())
        store.save_video(vid)
    yield store
    store.close()


def test_only_comparable_windows_are_added():
    assert changes(reading(11), reading(11)) == {"週間": 0, "5時間": 0}
    assert changes(reading(10), reading(12, 12, reset=1200)) == {"週間": 2}
    assert changes(reading(10), reading(12, 9)) == {"週間": 2}
    assert changes(reading(10), reading(12, plan="Team")) == {}
    assert changes(reading(10), {"error": "offline"}) == {}
    assert changes(reading(10), reading(15) | {"checked_at": 1000}) == {"週間": 5}


def test_long_job_playback_and_second_video_have_independent_totals(store, monkeypatch):
    values = iter([10, 11.5, 13, 14, 40, 42])
    monkeypatch.setattr(usage, "read", lambda p: reading(next(values)))
    meter = Meter(store)
    meter.start(VIDEO, 12000, "codex")
    meter.before.result(timeout=2)
    for _ in range(8):
        meter.start(VIDEO, 12000, "codex")
    meter.started -= video_usage.CHECKPOINT
    meter.start(VIDEO, 12000, "codex")
    meter.before.result(timeout=2)
    assert report(store, VIDEO, 12000)[0]["windows"]["週間"] == {"points": 1.5, "measured": 9}
    meter.start(NEXT, 0, "codex")
    meter.before.result(timeout=2)
    meter.finish().result(timeout=2)
    assert not meter.pending()
    # Another app uses the account between viewings.
    meter.start(VIDEO, 0, "codex")
    meter.before.result(timeout=2)
    meter.close()
    assert report(store, NEXT)["total"][0]["windows"]["週間"]["points"] == 1
    data = report(store, VIDEO)
    assert data["total"][0]["windows"]["週間"]["points"] == 5
    assert data["latest"][0]["windows"]["週間"] == {"points": 3, "measured": 10}
    assert data["started"] == 12
    assert store.history()[0]["has_usage"]
    assert "Plus" not in str(store.rows("SELECT * FROM translation_usage"))


def test_partial_or_missing_is_distinct_from_no_change(store):
    record(store, VIDEO, 0, "claude", 3, {"5時間": 2, "週間": 1})
    record(store, VIDEO, 12000, "claude", 1, {"週間": 1})
    record(store, VIDEO, 13000, "codex", 2, {})
    record(store, VIDEO, 13000, "codex", 3, {"週間": 0})
    data = report(store, VIDEO)
    assert data["latest"] == [
        {"provider": "codex", "batches": 5, "windows": {"週間": {"points": 0, "measured": 3}}}
    ]
    assert data["total"][1]["windows"] == {
        "週間": {"points": 2, "measured": 4},
        "5時間": {"points": 2, "measured": 3},
    }
    assert video_usage.recent(store)[0]["id"] == VIDEO
    store.remove_video(VIDEO)
    record(store, VIDEO, 0, "claude", 2, {"週間": 8})
    store.update_settings({"history_skip": "en"})
    record(store, NEXT, 0, "claude", 2, {"週間": 8})
    assert video_usage.recent(store) == []


def test_short_or_failed_reads_do_not_block_or_report_zero(store, monkeypatch):
    release = threading.Event()
    calls = []

    def slow(provider):
        calls.append(provider)
        release.wait(3)
        raise RuntimeError("offline")

    monkeypatch.setattr(usage, "read", slow)
    meter = Meter(store)
    meter.start(VIDEO, 0, "hermes")
    saved = meter.finish()
    assert not saved.done()
    release.set()
    saved.result(timeout=2)
    meter.start(VIDEO, 0, "hermes")
    meter.close()
    assert calls == ["hermes"]
    assert report(store, VIDEO)["total"] == [{"provider": "hermes", "batches": 2, "windows": {}}]


def test_real_batch_path_counts_the_provider_used_and_keeps_cancelled_work(store, monkeypatch):
    engine = Engine(store)
    store.update_settings({"ai": "auto"})
    store.add_units(VIDEO, [Unit(0, 5000, "Good morning.")])
    values = iter([10, 12, 23, 24])
    monkeypatch.setattr(usage, "read", lambda p: reading(next(values)))
    monkeypatch.setattr(ai.shutil, "which", lambda p: p)

    def run(args, **kw):
        engine.meter.before.result(timeout=2)
        if args[0] == "claude":
            raise subprocess.TimeoutExpired(args, 120)
        return subprocess.CompletedProcess(
            args, 0, json.dumps({"c": [[0, 0, "Good morning.", "おはよう。"]]})
        )

    monkeypatch.setattr(ai.subprocess, "run", run)
    monkeypatch.setattr(ai.cli_stream, "run", lambda provider, args, *rest: run(args))
    monkeypatch.setattr(ai.subprocess, "Popen", lambda *a, **k: pytest.fail("Unexpected external command"))
    engine.want_all(VIDEO)
    job = engine._watched()[0][1].job
    engine.want_all(VIDEO)
    assert engine._watched()[0][1].job == job
    assert engine._translate_next()
    engine.cancel_full(VIDEO)
    engine.close()
    assert store.cues(VIDEO, "ja")[0]["tr"] == "おはよう。"
    assert [(g["provider"], g["windows"]["週間"]["points"]) for g in report(store, VIDEO, job)] == [
        ("claude", 2),
        ("codex", 1),
    ]
