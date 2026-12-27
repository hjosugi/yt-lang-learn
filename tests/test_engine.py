import json

import pytest

from ytll import review
from ytll.ai import AI
from ytll.asr import choose_model
from ytll.db import Store
from ytll.engine import Engine, Viewing
from ytll.text import Unit, Word

VIDEO = "aaaaaaaaaaa"


class FakeListener:
    def __init__(self):
        self.calls = 0

    def words(self, samples, model, lang="", scale=1.0):
        self.calls += 1
        return (
            [Word(int(i * 500 * scale), int((i * 500 + 400) * scale), f" w{i}") for i in range(6)],
            "en",
            0.99,
        )


def translate_all(provider, prompt):
    data = json.loads(prompt.split("\n\n")[-1])
    return json.dumps({"c": [[i, i, text.upper(), f"訳{i}"] for i, text in data["lines"]]})


@pytest.fixture
def store(tmp_path, monkeypatch):
    monkeypatch.setenv("YTLL_HOME", str(tmp_path))
    store = Store()
    yield store
    store.close()


@pytest.fixture
def engine(store, monkeypatch):
    monkeypatch.setattr("ytll.ai.shutil.which", lambda name: name)
    return Engine(store, ai=AI(translate_all), listener=FakeListener(), look=None)


def ready(store, units=40, source="auto:en", lang="en"):
    store.touch_video(VIDEO, "Title", "Channel", 600)
    store.set_video(VIDEO, source=source, lang=lang, checked_at=1)
    store.add_units(VIDEO, [Unit(i * 5000, i * 5000 + 4000, f"line {i}") for i in range(units)])
    return store.video(VIDEO)


def test_batch_starts_near_the_playhead_and_skips_finished_cues(store, engine):
    video = ready(store)
    view = Viewing(pos=100_000)
    batch = engine.next_batch(video, view, store.settings(), 10)
    assert batch[0].start == 55_000 and len(batch) == 10
    engine.translate(video, batch, "auto")
    following = engine.next_batch(video, view, store.settings(), 10)
    assert following[0].start == 105_000
    cues = store.cues(VIDEO, "ja")
    assert len(cues) == 40
    assert [c["text"] for c in cues if c["tr"]][0] == "LINE 11"


def test_no_call_while_enough_is_ready_ahead(store, engine):
    video = ready(store, units=100)
    engine.translate(video, store.units(VIDEO, 0, 200_000), "auto")
    assert engine.next_batch(video, Viewing(pos=10_000), store.settings(), 60) is None


def test_a_batch_that_fails_twice_is_left_alone(store, engine):
    video = ready(store, units=3)
    engine.ai = AI(lambda provider, prompt: "no json")
    for _ in range(2):
        engine.translate(video, store.units(VIDEO), "claude")
    assert engine.next_batch(video, Viewing(), store.settings(), 60) is None
    assert "JSON" in engine.status[VIDEO]["ai"]


def test_video_in_your_language_is_translated_into_the_one_you_learn(store, engine):
    assert engine.target(ready(store, lang="ja")) == "en"
    assert engine.target({"lang": "ko"}) == "ja"


def test_listening_order(store, engine):
    store.touch_video(VIDEO, duration=300)
    store.set_video(VIDEO, checked_at=1)
    video, settings = store.video(VIDEO), store.settings() | {"asr_ahead_min": 1}
    assert engine.next_slot(video, Viewing(pos=95_000), settings) == 3
    for slot in (3, 4, 5):
        store.mark_heard(VIDEO, slot)
    assert engine.next_slot(video, Viewing(pos=95_000), settings) is None
    assert engine.next_slot(video, Viewing(pos=95_000, everything=True), settings) == 6
    for slot in range(6, 10):
        store.mark_heard(VIDEO, slot)
    assert engine.next_slot(video, Viewing(pos=95_000, everything=True), settings) == 0
    assert engine.next_slot(video | {"live": "is_live"}, Viewing(), settings) is None
    assert engine.next_slot(video | {"source": "manual:en"}, Viewing(), settings) is None
    assert engine.next_slot(video, Viewing(), settings | {"asr": "off"}) is None


def test_live_sound_is_placed_in_the_video_and_not_heard_twice(store, engine):
    store.touch_video(VIDEO)
    pcm = b"\0\0" * 16000 * 4
    engine.listen_live(VIDEO, 60_000, 1.5, pcm)
    units = store.units(VIDEO)
    assert units[0].start == 60_000 and units[-1].end == 60_000 + int(2900 * 1.5)
    assert store.video(VIDEO)["source"].startswith("live")
    engine.listen_live(VIDEO, 60_000, 1.5, pcm)
    assert engine.listener.calls == 1


def test_fast_model_until_well_ahead():
    assert [choose_model("auto", lead) for lead in (-5000, 30_000, 90_000)] == ["base", "base", "small"]
    assert choose_model("tiny", 90_000) == "tiny"


def test_history_counts_viewings(store):
    store.touch_video(VIDEO, "Title")
    store.record_watch(VIDEO, 1000, 5000)
    store.record_watch(VIDEO, 6000, 5000)
    store.run("UPDATE watches SET last_at=last_at-7200, started_at=started_at-7200")
    store.record_watch(VIDEO, 9000, 3000)
    (video,) = store.history()
    assert (video["times"], video["watched_ms"], video["last_pos"]) == (2, 13_000, 9000)
    assert store.history("tit") and not store.history("100%")


def test_history_finds_words_in_subtitles(store):
    ready(store)
    store.record_watch(VIDEO, 0, 1000)
    assert len(store.history("line 39")) == 1


def test_phrases_and_review(store, engine):
    ready(store)
    phrase = engine.save_phrase(VIDEO, 0, 4000, " line  0 ", "訳")
    assert engine.save_phrase(VIDEO, 0, 4000, "line 0", "訳") is None
    hidden = engine.save_phrase(VIDEO, 5000, 9000, "line 1", "訳", origin="ai", learning=False)
    assert [c["id"] for c in review.due(store)] == [phrase]
    assert engine.save_phrase(VIDEO, 5000, 9000, "line 1", "訳") == hidden
    assert review.answer(store, phrase, review.GOOD)["interval_days"] == 1
    assert [c["id"] for c in review.due(store)] == [hidden]
    store.run("DELETE FROM videos WHERE id=?", VIDEO)
    assert len(store.rows("SELECT * FROM phrases")) == 2


def test_intervals_grow_and_reset():
    interval, ease, reps = 0.0, 2.5, 0
    seen = []
    for _ in range(4):
        interval, ease, reps = review.schedule(interval, ease, reps, review.GOOD)
        seen.append(interval)
    assert seen == [1, 3, 7.5, 18.75]
    assert review.schedule(interval, ease, reps, review.AGAIN) == (0.0, 2.3, 0)


def test_a_short_look_is_in_the_history_but_a_paused_tab_is_not(store, engine):
    engine.fetch = lambda video_id, wait=False: None
    engine.report(VIDEO, 0, 0, "Title")
    assert store.history() == []
    engine.report(VIDEO, 0, 0, "Title", playing=True)
    assert len(store.history()) == 1
