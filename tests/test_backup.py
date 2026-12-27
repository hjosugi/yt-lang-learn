import importlib.util
import json
import shutil
from contextlib import closing
from pathlib import Path

import pytest

from ytll.backup import backup
from ytll.db import Store, now
from ytll.review import export_cards
from ytll.text import Unit


@pytest.fixture
def helper():
    spec = importlib.util.spec_from_file_location(
        "invitation", Path(__file__).parents[1] / "hermes" / "ytll-review.py"
    )
    script = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(script)
    return script


def test_hermes_invitation_does_not_spoil_answers(helper):
    rows = [{"text": "hidden", "tr": "翻訳", "due_at": 1}] * 20
    assert not helper.message({"cards": rows}, 0)
    result = helper.message({"cards": rows}, 1)
    assert "3問" in result and "hidden" not in result and "翻訳" not in result
    assert not helper.message({"remaining": 0}, 1)
    assert "1問" in helper.message({"remaining": 1}, 1)


def test_reminder_export_omits_phrase_text_and_video(tmp_path, helper):
    with closing(Store(tmp_path / "test.db")) as store:
        store.run(
            "INSERT INTO phrases(text, tr, note, created_at, due_at) VALUES(?,?,?,?,?)",
            "a private phrase",
            "訳",
            "メモ",
            1,
            10,
        )
        data = json.loads(export_cards(store))
    assert data["cards"] == [{"due_at": 10}]
    assert not helper.message(data, 9)
    assert helper.message(data, 10).splitlines()[0] == "今日の聞き取り　あと1問"


def test_snapshot_can_be_read_on_another_machine(tmp_path, monkeypatch, helper):
    if not shutil.which("rclone"):
        pytest.skip("rclone is optional")
    monkeypatch.setenv("YTLL_HOME", str(tmp_path / "home"))
    monkeypatch.setenv("RCLONE_CONFIG", str(tmp_path / "local-test.conf"))
    dest = tmp_path / "backup"
    with closing(Store()) as store:
        vid = "aaaaaaaaaaa"
        store.touch_video(vid)
        store.set_video(vid, lang="en", source="manual:en", checked_at=now())
        store.add_units(vid, [Unit(0, 1000, "You know, I tried.")])
        store.save_video(vid)
        backup(store, str(dest))
    data = json.loads((dest / "review.json").read_text())
    assert "1問" in helper.message(data, now())
    assert not helper.message(data, data["until"])
    assert {p.name for p in dest.iterdir()} == {"ytll.db", "muse.txt", "review.json", "phrases.tsv"}
    with closing(Store(dest / "ytll.db")) as copy:
        assert copy.row("PRAGMA integrity_check")["integrity_check"] == "ok"
        assert copy.history()[0]["id"] == vid
        assert copy.units(vid)[0].text == "You know, I tried."
        assert not copy.rows("SELECT * FROM reviews")
