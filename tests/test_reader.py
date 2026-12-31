"""Invariants of a partial transcript and word alignment, including old databases."""

import pytest

from ytll import reader, textindex, timing
from ytll.db import Store
from ytll.text import Unit, Word

VID = "12345abcdef"


@pytest.fixture
def store():
    db = Store(":memory:")
    db.touch_video(VID, "Stream", "Test", duration=7000)
    db.set_video(VID, lang="en", source="manual:en")
    db.save_video(VID)
    yield db
    db.close()


def page(db, **options):
    return reader.window(db, db.video(VID), "ja", **options)


def test_collapse_is_reversible_and_active_occurrence_is_preserved(store):
    units = [Unit(1000 * i, 1000 * i + 990, "Go back.") for i in range(15)]
    store.add_units(VID, units)
    store.add_cues(VID, "ja", [(u, "戻って" + str(i)) for i, u in enumerate(units)], "youtube")
    timing.save(store, VID, [Word(u.start, u.start + 360, "Go") for u in units], "youtube")
    data = page(store, at=11100)
    assert (data["index"], data["total"], data["count"]) == (0, 15, 1)
    row = data["rows"][0]
    assert row["start"] == 11000 and row["occurrence"] == 11 and row["group_start"] == 0
    assert [r["words"][0][0] for r in row["instances"]] == [u.start for u in units]
    assert page(store, query="戻って8")["rows"][0]["occurrence"] == 8
    row["instances"][0]["text"] = "previous response changed"
    assert page(store)["rows"][0]["text"] == "Go back."
    raw = page(store, raw=True, at=11100)
    assert len(raw["rows"]) == reader.SIZE and raw["count"] == 15
    assert raw["rows"][raw["index"]]["start"] == 11000
    assert len(store.cues(VID, "ja")) == 15


def test_caption_revision_invalidates_cache_and_settings_target(store):
    store.add_units(VID, [Unit(0, 600, "Hi.")])
    assert page(store)["rows"][0]["tr"] == ""
    store.add_cues(VID, "ja", [(Unit(0, 600, "Hi."), "こんにちは")], "manual")
    assert page(store)["rows"][0]["tr"] == "こんにちは"
    assert reader.window(store, store.video(VID), "es")["rows"][0]["tr"] == ""
    assert page(store)["rows"][0]["tr"] == "こんにちは"


def test_long_pause_and_untranslated_line_never_get_lost(store):
    rows = [
        Unit(10, 300, "I would"),
        Unit(300, 1300, "love to."),
        Unit(6000, 6500, "No"),
        Unit(6600, 7100, "way"),
        Unit(13000, 13900, "way"),
    ]
    store.add_units(VID, rows)
    store.add_cues(VID, "ja", [(rows[0], "ぜひ"), (rows[1], "行きたい。"), (rows[2], "まさか")], "manual")
    data = page(store)
    row = data["rows"][0]
    assert data["total"] == 5 and data["count"] == 4
    assert (row["text"], row["tr"], row["end"]) == ("I would love to.", "ぜひ行きたい。", 1300)
    assert page(store, query="would LOVE")["count"] == 1
    assert page(store, query="absent")["rows"] == []
    with pytest.raises(ValueError):
        page(store, query="a" * 161)


def test_search_over_many_hours_only_fetches_words_of_actual_hits(store, monkeypatch):
    store.add_units(
        VID, [Unit(i * 1000, i * 1000 + 900, "Rare." if i % 1800 == 0 else "Other.") for i in range(7200)]
    )
    timing.save(store, VID, [Word(i * 1000, i * 1000 + 870, "Rare") for i in range(0, 7200, 1800)], "youtube")
    reads = []
    previous = store.rows

    def counted(sql, *args):
        if "FROM word_times" in sql:
            reads.append(args[-1] - args[-2])
        return previous(sql, *args)

    monkeypatch.setattr(store, "rows", counted)
    result = page(store, query="rare", raw=True)
    assert result["count"] == 4 and reads == [900] * 4
    assert all(item["words"] for item in result["rows"])


def test_offsets_are_unicode_code_points_and_inexact_words_are_not_invented():
    rows = [
        dict(token="it's", start=10, end=110, source="youtube"),
        dict(token="okay", start=160, end=260, source="youtube"),
    ]
    assert timing.spans("👋 It’s okay!", rows) == [[10, 110, 2, 6], [160, 260, 7, 11]]
    assert timing.spans("It’s great!", rows) == [[10, 110, 0, 4]]
    assert timing.spans("雨だ", [dict(token="雨", start=60, end=200)]) == [[60, 200, 0, 1]]
    assert timing.spans("The cat.", [dict(token="he", start=10, end=70, source="aligned")]) == []
    assert timing.spans("It’s fine.", [dict(token="it's", start=10, end=70, source="aligned")]) == [
        [10, 70, 0, 4]
    ]


def test_word_alignment_does_not_reuse_overlapping_audio_or_fill_gaps():
    rows = [Unit(100, 660, "I said hello."), Unit(690, 1330, "Hello there!")]
    words = [Word(5, 350, "I"), Word(370, 460, "say"), Word(500, 750, "hello"), Word(830, 1490, "there")]
    assert timing.align(rows, words) == [
        Word(100, 350, "I"),
        Word(500, 660, "hello"),
        Word(830, 1330, "there"),
    ]


def test_missing_word_data_keeps_line_and_deleting_video_clears_timings(store):
    store.add_units(VID, [Unit(200, 700, "I see.")])
    before = store.video(VID)["rev"]
    assert "words" not in page(store)["rows"][0]
    assert timing.save(store, VID, [Word(210, 210, "I"), Word(200, 280, "I")], "whisper") == 1
    assert store.video(VID)["rev"] > before
    assert page(store)["rows"][0]["words"] == [[200, 280, 0, 1]]
    store.run("DELETE FROM videos WHERE id=?", VID)
    assert not store.rows("SELECT * FROM word_times")


def test_history_filters_apply_before_paging_and_like_is_literal(store):
    with store.transaction():
        for i in range(234):
            vid = f"other{i:06d}"
            store.touch_video(vid, f"v{i}", duration=100)
            store.save_video(vid)
        store.run(
            "INSERT INTO watches(video_id,started_at,last_at,first_pos,last_pos,watched_ms) VALUES(?,?,?,?,?,?)",
            VID,
            1,
            2,
            0,
            30000,
            5000,
        )
        store.add_units(VID, [Unit(0, 900, "A 100% real_example.")])
    assert len(store.history(limit=30)) == 30
    assert store.history(limit=30, offset=210)[0]["matches"] == 235
    assert store.history(scope="halfway", limit=1)[0]["id"] == VID
    assert store.history(scope="new")[0]["matches"] == 234
    assert store.library_summary()["watched"] == 1
    for q in ("%", "_", "100% real_"):
        assert [item["id"] for item in store.history(query=q)] == [VID]
    assert not store.history(query="100%example")
    with pytest.raises(ValueError):
        store.history(order="invalid")
    with pytest.raises(ValueError):
        store.history(scope="invalid")


def test_watch_state_is_independent_of_storage_and_missed(store, tmp_path):
    finished, pending = "other000001", "other000002"
    for video in (finished, pending):
        store.touch_video(video, "Other", duration=100)
        store.save_video(video)
    store.record_watch(finished, 97000, 4000)
    store.record_watch(VID, 12000, 4000)
    file = tmp_path / "test.webm"
    file.touch()
    store.remember_media(finished, file)
    store.remember_media(pending, file)
    store.run("INSERT INTO misses(video_id,pos,at) VALUES(?,?,?)", finished, 1500, 5)
    store.run(
        "INSERT INTO drive_videos(video_id,path,remote,size,mtime,inode,uploaded) VALUES(?,?,?,?,?,?,?)",
        VID,
        "test.mkv",
        "remote",
        1,
        2,
        3,
        4,
    )

    def ids(**options):
        return {item["id"] for item in store.history(**options)}

    assert ids(scope="finished") == {finished}
    assert ids(scope="halfway") == {VID}
    assert ids(scope="new") == {pending}
    assert ids(scope="finished", storage="pc", missed=True) == {finished}
    assert ids(scope="halfway", storage="drive") == {VID}
    assert ids(scope="new", storage="pc", missed=True) == set()
    assert ids(storage="saved") == {VID, finished, pending}
    assert {r["id"]: r["viewing"] for r in store.history()} == {
        VID: "halfway",
        finished: "finished",
        pending: "new",
    }
    file.unlink()
    assert ids(storage="none") == {finished, pending}
    with pytest.raises(ValueError):
        store.history(storage="bad")


def test_typed_seconds_match_displayed_labels_but_links_are_precise(store):
    store.add_units(VID, [Unit(2000, 5000, "First."), Unit(9300, 12000, "Second.")])
    exact = page(store, at=9000)
    assert exact["rows"][exact["index"]]["start"] == 2000
    typed = page(store, at=9000, whole_second=True)
    assert typed["rows"][typed["index"]]["start"] == 9300


@pytest.mark.parametrize(("line", "query"), [("Let’s go.", "let's go"), ("Let's go.", "LET’S GO")])
def test_find_spoken_contractions_with_either_apostrophe(store, line, query):
    store.add_units(VID, [Unit(0, 1800, line)])
    assert page(store, query=query)["rows"][0]["text"] == line
    assert store.history(query)[0]["id"] == VID
    textindex.refresh(store)
    assert store.history(query)[0]["id"] == VID
    store.save_phrase(VID, 0, 1800, line, "行こう")
    assert store.phrase_page("learning", query, 0)["items"][0]["text"] == line
