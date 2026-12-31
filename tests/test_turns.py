import numpy as np
import pytest

from ytll import quality, speakers, turns
from ytll.db import Store, now
from ytll.text import Unit, Word, mark_turns, sentences, to_units

VIDEO = "abcdefghijk"


@pytest.fixture
def store(tmp_path):
    made = Store(tmp_path / "ytll.db")
    made.touch_video(VIDEO, "題名", duration=600)
    made.set_video(VIDEO, lang="en", source="auto:en")
    yield made
    made.close()


def test_the_mark_leaves_the_text_and_starts_a_line_of_its_own():
    words = [Word(0, 400, "Wait."), Word(400, 800, " >> I"), Word(800, 1200, " know."), Word(1200, 1300, " >>"),
             Word(1300, 1900, " Run")]  # fmt: skip
    clean, begins = mark_turns(words)
    units = to_units(clean, "en", turns=begins)
    assert [u.text for u in units] == ["Wait.", "I know.", "Run"]
    assert {u.start for u in units[1:]} == begins


def test_sentences_are_joined_but_never_across_people_or_pauses():
    units = [Unit(0, 900, "I would like"), Unit(900, 1800, "to go."), Unit(1800, 2500, "you"),
             Unit(2500, 3000, "should"), Unit(5000, 5500, "run")]  # fmt: skip
    joined = [[u.text for u in group] for group in sentences(units, turns={2500})]
    assert joined == [["I would like", "to go."], ["you"], ["should"], ["run"]]


def test_lines_saved_with_marks_are_split_once(store):
    line = "Dude. >> Did not see >> Oh, he lagged."
    store.add_units(VIDEO, [Unit(1000, 4000, line), Unit(4000, 5000, "Go.")])
    store.add_cues(
        VIDEO, "ja", [(Unit(1000, 4000, line), "混ざった訳"), (Unit(4000, 5000, "Go."), "行け")], "local"
    )
    turns.tidy(store)
    units = store.units(VIDEO)
    assert [u.text for u in units] == ["Dude.", "Did not see", "Oh, he lagged.", "Go."]
    assert all(a.end <= b.start for a, b in zip(units, units[1:], strict=False))
    cues = turns.annotate(store, VIDEO, store.cues(VIDEO, "ja"))
    assert [(c["tr"], c.get("turn", False)) for c in cues] == [
        ("", False),
        ("", True),
        ("", True),
        ("行け", False),
    ]


def test_a_corrected_line_is_never_split(store):
    line = "Dude. >> Run"
    store.add_units(VIDEO, [Unit(1000, 4000, line)])
    store.add_cues(VIDEO, "ja", [(Unit(1000, 4000, line), "直した訳")], "edited")
    turns.tidy(store)
    assert store.cues(VIDEO, "ja")[0]["tr"] == "直した訳"


def test_only_a_better_translation_replaces_one(store):
    units = [Unit(0, 1000, "One."), Unit(1000, 2000, "Two."), Unit(2000, 3000, "Three.")]
    store.add_units(VIDEO, units)
    for unit, engine in zip(units, ("local", "claude:high", "edited"), strict=True):
        store.add_cues(VIDEO, "ja", [(unit, "訳")], engine)
    left = lambda **s: [  # noqa: E731
        u.text
        for u in store.pending_units(
            VIDEO, "ja", 0, 9000, quality.wanted({"ai": "auto", "ai_quality": "high"} | s)
        )
    ]
    assert left(ai="off") == []
    assert left(ai="local") == left() == ["One."]
    assert left(ai_quality="best") == ["One.", "Two."]


def test_results_from_before_levels_are_kept():
    assert quality.rank("muse") == quality.rank("claude") == quality.rank("claude:high")
    assert quality.rank("claude:fast") < quality.rank("codex:high") < quality.rank("claude:best")


def voice(*direction):
    return np.array([*direction, *[0.0] * (8 - len(direction))], dtype="<f4")


def test_the_same_voice_keeps_its_number_in_later_slots(store):
    ann, bob, cat = voice(1), voice(0, 1), voice(0, 0, 1)
    speakers.link(
        store, VIDEO, 0, {"segments": [[0, 9000, 0], [9000, 14000, 1]], "prints": {0: ann, 1: bob}}, 0
    )
    # Local numbers begin again in each slot. A cough of an unknown voice is nobody new.
    found = {"segments": [[0, 5000, 0], [5000, 9000, 1], [9000, 9800, 2]],
             "prints": {0: bob + 0.2 * ann, 1: ann, 2: cat}}  # fmt: skip
    speakers.link(store, VIDEO, 60_000, found, 1)
    heard = {(v["start"], v["speaker"]) for v in store.rows("SELECT * FROM voices")}
    assert heard == {(0, 1), (9000, 2), (60_000, 2), (65_000, 1)}
    assert [r["slot"] for r in store.rows("SELECT slot FROM voiced")] == [0, 1]

    store.add_units(VIDEO, [Unit(1000, 3000, "Hi."), Unit(9500, 11000, "Hey."), Unit(69_000, 69_800, "Hm.")])
    cues = turns.annotate(store, VIDEO, store.cues(VIDEO, "ja"))
    assert [c.get("speaker") for c in cues] == [1, 2, None]
    assert turns.rename(store, VIDEO, 2, " Bob ") == {1: "話者 1", 2: "Bob"}
    with pytest.raises(ValueError):
        turns.rename(store, VIDEO, 9, "誰か")


def test_one_voice_gets_no_label(store):
    speakers.link(store, VIDEO, 0, {"segments": [[0, 9000, 0]], "prints": {0: voice(1)}}, 0)
    store.add_units(VIDEO, [Unit(1000, 3000, "Hi.")])
    assert turns.names(store, VIDEO) == {}
    assert "speaker" not in turns.annotate(store, VIDEO, store.cues(VIDEO, "ja"))[0]


def test_languages_can_be_left_out_of_the_history(store):
    store.update_settings({"history_skip": "ja, und"})
    assert store.settings()["history_skip"] == "ja,und"
    assert store.keeps_history(store.video(VIDEO))
    other = "bbbbbbbbbbb"
    store.touch_video(other)
    assert store.keeps_history(store.video(other))  # not looked at yet
    store.session(other, "takeout:x", 0, 1000, 1000, 0, 0, 0, [])
    store.session(other, "tab:old-view", 1, now() - 9000, now() - 8000, 0, 9, 9, [])
    store.session(other, "tab:this-view", 1, now() - 5, now(), 0, 9, 9, [])
    store.set_video(other, lang="ja", checked_at=now())
    store.drop_unwanted_views(other)
    left = [
        r["key"]
        for r in store.rows(
            "SELECT key FROM sessions WHERE watch_id IN (SELECT id FROM watches) ORDER BY key"
        )
    ]
    assert left == ["tab:old-view", "takeout:x"]
    with pytest.raises(ValueError):
        store.update_settings({"history_skip": "日本語"})


def test_limit_groups_the_same_voice_and_keeps_names_when_changed_back(store):
    from ytll.engine import Engine, Viewing

    engine = Engine(store)
    for i, vector in enumerate([voice(1), voice(0, 1), voice(0, 0, 1)]):
        speakers.link(store, VIDEO, i * 5000, {"segments": [[0, 4900, 0]], "prints": {0: vector}})
    store.run("UPDATE speakers SET print=? WHERE id=3", voice(1, 0, 0.1).astype("<f4").tobytes())
    turns.rename(store, VIDEO, 3, "Ann")
    turns.rename(store, VIDEO, 2, "Bob")

    def annotated():
        return turns.annotate(store, VIDEO, [{"start": i, "end": i + 2000} for i in (0, 5000, 10000)])

    turns.save(store, VIDEO, {5000})
    engine.configure_recognition(VIDEO, {"speaker_count": 2})
    assert [r["speaker"] for r in annotated()] == [3, 2, 3]
    assert turns.names(store, VIDEO) == {2: "Bob", 3: "Ann"}
    engine.configure_recognition(VIDEO, {"speaker_count": 1})
    assert not turns.names(store, VIDEO) and not any("turn" in c or "speaker" in c for c in annotated())
    assert engine.next_voice_slot(store.video(VIDEO), Viewing(), store.settings()) is None
    engine.configure_recognition(VIDEO, {"speaker_count": 0})
    assert [r["speaker"] for r in annotated()] == [1, 2, 3]
    assert annotated()[1]["turn"] and turns.names(store, VIDEO)[3] == "Ann"


def test_similar_distinct_voices_can_fill_the_specified_count_across_live_blocks(store):
    from ytll.engine import Engine

    Engine(store).configure_recognition(VIDEO, {"speaker_count": 2})
    ann = voice(1)
    bob = voice(0.77, 0.63)
    for i, sample in enumerate([ann, ann, bob, ann, bob]):
        speakers.link(store, VIDEO, i * 4000, {"segments": [[0, 3200, 0]], "prints": {0: sample}})
    assert store.tuples("SELECT speaker FROM voices ORDER BY start") == [(1,), (1,), (2,), (1,), (2,)]
