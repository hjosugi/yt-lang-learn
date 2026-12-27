"""Reversible translation edits never change original captions, ratings or the media clock."""

import pytest

from ytll import reader, search, textindex, timing, translations
from ytll.db import Store
from ytll.text import Unit, Word

VID = "zzzzzzzzzzz"
A = Unit(0, 900, "I'll be")
B = Unit(1000, 1900, "right back.")


@pytest.fixture
def store():
    db = Store(":memory:")
    db.touch_video(VID)
    db.set_video(VID, lang="en")
    db.save_video(VID)
    db.add_units(VID, [A, B])
    db.add_cues(VID, "ja", [(A, "私は"), (B, "右に戻る")], "local")
    timing.save(db, VID, [Word(1000, 1290, "right")], "youtube")
    yield db
    db.close()


def merged(db):
    return reader.window(db, db.video(VID), "ja")["rows"][0]


def change(store, *values):
    return translations.edit(store, VID, "ja", list(values))


def test_restore_after_two_edits_and_search(store):
    before = merged(store)
    line = before["parts"][1]
    assert line["tr"] == "右に戻る"
    change(store, line | {"value": "すぐ帰る"})
    after = merged(store)
    assert after["words"] == before["words"]
    assert after["parts"][0] == before["parts"][0]
    assert after["parts"][1]["prior"] == "右に戻る"
    assert after["tr"] == "私はすぐ帰る"
    change(store, after["parts"][1] | {"value": "すぐ戻るね"})
    textindex.refresh(store)
    assert search.scenes(store, "すぐ戻る")["scenes"][0]["start"] == B.start
    assert not search.scenes(store, "右に戻る")["scenes"]
    assert merged(store)["parts"][1]["prior"] == "右に戻る"
    change(store, merged(store)["parts"][1] | {"restore": True})
    assert merged(store) == before
    assert store.units(VID) == [A, B]
    assert not store.rows("SELECT * FROM reviews")


def test_refresh_keeps_exact_edit_only_and_allows_restoring_new_provider(store):
    change(store, merged(store)["parts"][1] | {"value": "すぐ戻るよ"})
    store.drop_subtitles(VID)
    store.add_units(VID, [A, B])
    assert store.cues(VID, "ja")[-1]["tr"] == "すぐ戻るよ"
    store.add_cues(VID, "ja", [(B, "すぐに戻ります")], "youtube")
    row = store.cues(VID, "ja")[-1]
    assert row["tr"] == "すぐ戻るよ"
    change(store, row | {"restore": True})
    row = store.cues(VID, "ja")[-1]
    assert row["tr"] == "すぐに戻ります" and row["engine"] == "youtube"
    change(store, row | {"value": "すぐ戻る"})
    store.drop_subtitles(VID)
    store.add_units(VID, [A, Unit(B.start, B.end, "different")])
    assert store.cues(VID, "ja")[-1]["tr"] == ""
    store.remove_video(VID)
    assert not store.rows("SELECT * FROM translation_edits")


def test_plain_caption_returns_to_queue_and_does_not_mutate_saved_phrases(store):
    c = Unit(3000, 5000, "Oh!")
    store.add_units(VID, [c])
    row = store.cues(VID, "ja")[-1]
    change(store, row | {"value": "おっ"})
    assert not store.pending_units(VID, "ja", 0, 6000)
    change(store, store.cues(VID, "ja")[-1] | {"restore": True})
    assert store.pending_units(VID, "ja", 0, 6000) == [c]
    assert not store.rows("SELECT * FROM phrases")


def test_no_partial_writes_or_stale_changes(store):
    one, two = merged(store)["parts"]
    change(store, two | {"value": "今の訳"})
    with pytest.raises(ValueError, match="更新"):
        change(store, one | {"value": "先頭"}, two | {"value": "別の訳"})
    assert store.cues(VID, "ja")[0] == one
    assert store.cues(VID, "ja")[1]["tr"] == "今の訳"
    with pytest.raises(ValueError, match="翻訳先"):
        translations.edit(store, VID, "es", [one | {"value": "hola"}])
    with pytest.raises(ValueError, match="元の訳"):
        change(store, one | {"restore": True})
    for value in (" ", 1, "a" * 1001, "zero\0"):
        with pytest.raises(ValueError):
            change(store, one | {"value": value})
    assert len(store.rows("SELECT * FROM translation_edits")) == 1
