import random
import sqlite3
import time

import pytest

from ytll import listening, search, textindex
from ytll.db import Store
from ytll.expressions import PHRASES, by_line, matches
from ytll.text import Unit

WORDS = [
    "would",
    "Christmas",
    "I'd",
    "I’d",
    "sweater",
    "設定する",
    "準備",
    "字幕",
    "you know",
    "100%",
    'say "hi"',
    "ＡＢＣ",
]


@pytest.fixture
def store(tmp_path):
    made = Store(tmp_path / "x.db")
    yield made
    made.close()


@pytest.fixture
def indexed(store):
    if not store.indexed:
        pytest.skip("Requires SQLite with FTS5 contentless_delete support")


def fill(store, videos=6, lines=250, seed=1):
    rnd = random.Random(seed)
    for n in range(videos):
        vid = f"video{n:06d}"
        store.touch_video(vid, f"title {n}")
        store.set_video(vid, lang="en")
        store.record_watch(vid, 0, 1000)
        units = [Unit(i * 4000, i * 4000 + 3500, " ".join(rnd.choices(WORDS, k=3))) for i in range(lines)]
        store.add_units(vid, units)
        store.add_cues(vid, "ja", [(u, rnd.choice(WORDS)) for u in units if rnd.random() < 0.7], "x")


def answers(store):
    queries = [
        *WORDS,
        "設定",
        "準",
        "zzqq",
        "SWEATER",
        "%",
        "_",
        '"',
        "d y",
        "幕",
        "定す",
        "字幕を",
        "ü",
        "title 3",
    ]
    found = {q: [(v["id"], v["units"], v["translated"]) for v in store.history(q)] for q in queries}
    return found | {f"scene {q}": search.scenes(store, q, n) for q in queries for n in (0, 12)}


@pytest.mark.usefixtures("indexed")
def test_the_index_never_changes_an_answer(store):
    fill(store)
    before = answers(store)  # nothing is indexed yet, so every line is read
    assert store.indexed and textindex.refresh(store) == 6
    assert textindex.expression(store, ["設定"]) != textindex.expression(store, ["zz"]) == ""
    assert answers(store) == before
    store.indexed = False
    assert answers(store) == before


@pytest.mark.usefixtures("indexed")
def test_a_long_broadcast_is_indexed_an_hour_at_a_time(store):
    fill(store, videos=1, lines=3000)  # 3 hours 20 minutes
    before = answers(store)
    steps = 0
    while textindex.refresh(store, 1):
        steps += 1
        assert answers(store) == before
    assert steps == 4


@pytest.mark.usefixtures("indexed")
def test_changes_are_found_at_once_and_only_they_are_indexed_again(store):
    fill(store)
    textindex.refresh(store)
    unit = Unit(700_000, 701_000, "a brandnew line")
    store.add_cues("video000002", "ja", [(unit, "新品の行")], "x")
    for _ in range(2):  # before and after the index has caught up
        assert [v["id"] for v in store.history("brandnew")] == ["video000002"]
        assert [s["start"] for s in search.scenes(store, "新品")["scenes"]] == [700_000]
        assert textindex.refresh(store) in (0, 1)
    row = store.row("SELECT lo FROM video_index WHERE video_id='video000002'")
    assert row["lo"] is None
    store.add_cues("video000002", "ja", [(unit, "")], "x")
    assert not search.scenes(store, "新品")["scenes"]


@pytest.mark.usefixtures("indexed")
def test_a_forgotten_video_leaves_nothing_behind(store):
    fill(store, videos=2)
    textindex.refresh(store)
    store.drop_subtitles("video000000")
    assert store.history()[0]["units"] in (0, 250) and len(store.history("would")) == 1
    textindex.refresh(store)
    store.run("DELETE FROM videos")
    assert not store.rows("SELECT rowid FROM text_index WHERE text_index MATCH '\"wou\"'")
    assert not store.rows("SELECT * FROM video_index")


@pytest.mark.usefixtures("indexed")
def test_a_library_made_by_an_older_version_is_taken_over(tmp_path):
    first = Store(tmp_path / "older.db")
    fill(first, videos=2)
    first.close()
    db = sqlite3.connect(tmp_path / "older.db")
    for kind, name in db.execute(
        "SELECT type,name FROM sqlite_master WHERE type='trigger' OR name IN ('video_index','text_index','text_terms')"
        " ORDER BY type DESC, name='text_index'"
    ).fetchall():
        db.execute(f"DROP {kind} {name}")
    db.commit()
    db.close()
    store = Store(tmp_path / "older.db")
    assert {v["units"] for v in store.history()} == {250}
    assert textindex.refresh(store) == 2 and len(store.history("sweater")) == 2
    store.close()


@pytest.mark.usefixtures("indexed")
def test_the_keeper_works_in_the_background(store):
    fill(store, videos=3)
    keeper = textindex.Keeper(store)
    keeper.start()
    deadline = time.monotonic() + 10
    while store.row("SELECT 1 FROM video_index WHERE lo IS NOT NULL LIMIT 1") and time.monotonic() < deadline:
        time.sleep(0.01)
    keeper.close()
    assert not keeper.thread.is_alive()
    assert textindex.expression(store, ["設定"]) != textindex.expression(store, ["zz"]) == ""


def test_search_does_not_require_fts(tmp_path, monkeypatch):
    monkeypatch.setattr(textindex, "TEXT", "CREATE VIRTUAL TABLE text_index USING no_such_module()")
    db = Store(tmp_path / "old-sqlite.db")
    try:
        assert not db.indexed
        fill(db, videos=1)
        assert textindex.refresh(db) == 0
        assert len(db.history("sweater")) == 1
        assert search.scenes(db, "would")["scenes"]
    finally:
        db.close()


def test_expressions_are_the_same_one_line_or_many_at_a_time():
    forms = [form for item in PHRASES for form in item.forms.split("|")]
    rnd = random.Random(3)
    lines = [form.upper() for form in forms] + ["", "do you knowing", "I’D"]
    lines += [" ".join(rnd.choices([*forms, "well,", "it"], k=4)) for _ in range(300)]
    assert by_line(lines) == [list(matches(line)) for line in lines]
    for form in forms:  # the longest form wins, as it stands
        assert next(matches(form))[1] == form


def test_practice_follows_the_subtitles(store):
    fill(store, videos=1)
    first = listening.video_lesson(store, "video000000")
    assert first == listening.video_lesson(store, "video000000")
    store.drop_subtitles("video000000")
    store.add_units("video000000", [Unit(0, 3000, "Something else entirely.")])
    assert [c["context"] for c in listening.video_lesson(store, "video000000")] == [
        "Something else entirely."
    ]
