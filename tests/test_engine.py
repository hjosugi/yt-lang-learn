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

    def warm(self, model):
        pass

    def words(self, samples, model, lang="", scale=1.0, *, fixed=False, live=False):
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
    view, settings = Viewing(pos=100_000), store.settings() | {"ai": "auto"}
    batch = engine.next_batch(video, view, settings, 10)
    assert batch[0].start == 55_000 and len(batch) == 10
    engine.translate(video, batch, "auto")
    following = engine.next_batch(video, view, settings, 10)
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
    assert "読み取れません" in engine.status[VIDEO]["ai"]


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


def test_live_silence_language_consensus_and_partial_replay(engine, store, monkeypatch):
    store.touch_video(VIDEO)
    pcm = bytes(16000 * 2 * 4)
    words = [Word(0, 1000, " What's"), Word(1060, 2340, " up?")]
    samples = iter(
        [([], "en", 1), (words, "en", 0.6), (words, "es", 0.57), (words, "en", 0.66), (words, "en", 0.6)]
    )
    monkeypatch.setattr(engine.listener, "words", lambda *args, **kwargs: next(samples))
    engine.listen_live(VIDEO, 0, 1, pcm)
    assert not store.video(VIDEO)["source"] and not store.video(VIDEO)["lang"]
    assert "話し声" in engine.status[VIDEO]["capture"]
    store.add_units(VIDEO, [Unit(3000, 4500, "keep")])
    engine.listen_live(VIDEO, 3400, 1, pcm)
    assert store.units(VIDEO)[0].text == "keep"
    assert store.units(VIDEO)[-1].text.strip() == "up?"
    assert "判定" in engine.status[VIDEO]["capture"]
    for start in (8000, 12000):
        engine.listen_live(VIDEO, start, 1, pcm)
        assert not store.video(VIDEO)["lang"]
    engine.listen_live(VIDEO, 16000, 1, pcm)
    assert store.video(VIDEO)["lang"] == "en"
    assert "判定" not in engine.status[VIDEO]["capture"]


def test_archive_download_does_not_block_the_live_tab(engine, store, monkeypatch):
    import threading

    hold, downloading, received = (threading.Event() for _ in range(3))

    def download():
        downloading.set()
        hold.wait(7)
        return False

    monkeypatch.setattr(engine, "_listen_ahead", download)
    monkeypatch.setattr(engine, "_process_live", lambda *args: received.set())
    engine.start()
    try:
        assert downloading.wait(3)
        engine.hear(VIDEO, 0, 1, b"")
        assert received.wait(3)
    finally:
        hold.set()
        engine.close()
    assert not any(thread.is_alive() for thread in engine._threads)


def test_recorded_speech_wakes_translation_after_commit(store, engine, monkeypatch):
    import sqlite3

    video = ready(store, units=0, source="")
    monkeypatch.setattr("ytll.engine.read_pcm", lambda *_: None)
    visible = []

    def on_wake():
        # A second connection can only see committed captions.
        reader = sqlite3.connect(store.path)
        try:
            visible.append(
                reader.execute(
                    "SELECT source, EXISTS(SELECT 1 FROM units WHERE video_id=?) FROM videos WHERE id=?",
                    (VIDEO, VIDEO),
                ).fetchone()
            )
        finally:
            reader.close()

    monkeypatch.setattr(engine, "wake", on_wake)
    engine.listen_slot(video, 0, None, "base")
    assert visible == [("asr", 1)]


def test_what_is_being_said_is_translated_first(store, engine):
    video = ready(store, units=100)
    settings = store.settings() | {"ai": "local"}
    batch = engine.next_batch(video, Viewing(pos=100_000), settings, 32)
    assert batch[0].end > 100_000 and len(batch) <= 6
    store.add_cues(
        VIDEO, "ja", [(u, "x") for u in store.units(VIDEO, 100_000 - 5000, 121_000)], "local:sentence"
    )
    batch = engine.next_batch(video, Viewing(pos=100_000), settings, 32)
    assert batch[0].start < 100_000  # then what was just said, and what comes next


class NoTrack:
    live, lang, manual, auto, has_chat = "not_live", "en", {}, {}, False
    info = {"title": "t", "duration": 60}

    def __init__(self, quick, track=None):
        self.quick, self.track = quick, track

    def spoken_track(self):
        return self.track

    def human_track(self, _lang):
        return None


def test_nothing_found_quickly_is_looked_up_again_while_listening(store, engine):
    asked = []

    def look(video_id, thorough=False):
        asked.append(thorough)
        assert engine.fetching(video_id) is not thorough
        return NoTrack(not thorough, ("auto:en", [Unit(0, 2000, "found after all")]) if thorough else None)

    engine._look = look
    store.touch_video(VIDEO)
    engine.fetch(VIDEO, wait=True)
    assert asked == [False, True] and not engine.fetching(VIDEO)
    assert store.video(VIDEO)["source"] == "auto:en" and [u.text for u in store.units(VIDEO)] == [
        "found after all"
    ]


def test_a_failed_second_look_changes_nothing(store, engine):
    def look(_video_id, thorough=False):
        if thorough:
            raise RuntimeError("offline")
        return NoTrack(True)

    engine._look = look
    store.touch_video(VIDEO)
    engine.fetch(VIDEO, wait=True)
    assert "subs" not in engine.status[VIDEO]
    assert store.video(VIDEO)["checked_at"] and not engine.fetching(VIDEO)


def test_a_look_that_needs_the_whole_player_still_works(monkeypatch):
    from ytll import youtube

    tried = []

    def read(self, options):
        tried.append(bool(options))
        if options:
            raise youtube.YouTubeError("no")
        return {"language": "en"}

    monkeypatch.setattr(youtube.Look, "_read", read)
    look = youtube.Look("aaaaaaaaaaa")
    assert tried == [True, False] and look.lang == "en" and not look.quick


def test_only_the_format_that_is_read_is_listed(monkeypatch):
    import yt_dlp

    from ytll import youtube

    def extract(ydl, _url, download, process):
        assert not download and not process
        return {"formats_built": ydl.get_info_extractor("Youtube")._SUBTITLE_FORMATS}

    monkeypatch.setattr(yt_dlp.YoutubeDL, "extract_info", extract)
    assert youtube.Look("aaaaaaaaaaa").info["formats_built"] == ("json3",)
    # A download goes through an extractor of its own and keeps every format.
    assert len(yt_dlp.YoutubeDL({"quiet": True}).get_info_extractor("Youtube")._SUBTITLE_FORMATS) > 1


def test_the_original_voice_is_heard_not_a_dubbed_one(tmp_path, monkeypatch):
    import yt_dlp

    from ytll import youtube

    def sound(name, lang, preference, abr):
        codec = {"ext": "m4a", "acodec": "mp4a.40.5", "vcodec": "none", "abr": abr}
        return codec | {
            "format_id": name,
            "url": f"https://example.com/{name}",
            "language": lang,
            "language_preference": preference,
        }

    formats = [
        sound("tiny", "ja", 10, 30),
        sound("dub", "en-US", -1, 49),
        sound("real", "ja", 10, 49),
        sound("large", "ja", 10, 130),
    ]

    def download(ydl, _urls):
        page = {"id": VIDEO, "title": "T", "extractor": "youtube", "webpage_url": "https://example.com"}
        chosen = ydl.process_video_result(page | {"formats": formats}, download=False)
        (tmp_path / f"{VIDEO}.m4a").write_text(chosen["format_id"])

    monkeypatch.setattr(yt_dlp.YoutubeDL, "download", download)
    assert youtube.download_audio(VIDEO, tmp_path).read_text() == "real"


def test_delayed_slow_lookup_cannot_recreate_a_deleted_video(store, engine):
    store.touch_video(VIDEO)

    def lookup(_video_id, thorough=False):
        if thorough:
            engine.forget(VIDEO)
        return NoTrack(not thorough)

    engine._look = lookup
    engine.fetch(VIDEO, wait=True)
    assert not engine.fetching(VIDEO)
    assert store.video(VIDEO) is None and VIDEO not in engine.status


def test_model_warmup_does_not_install_files_for_an_unknown_language(store, monkeypatch):
    from ytll import localmt

    translator = localmt.Japanese()
    monkeypatch.setattr(translator, "_load", lambda: pytest.fail("must not run installer"))
    translator.warm()
    assert not localmt.model_dir().exists()


def test_an_agent_replaces_the_local_draft_but_never_the_reverse(store, engine, monkeypatch):
    video = ready(store, units=12)
    monkeypatch.setattr("ytll.localmt.installed", lambda: True)
    monkeypatch.setattr(engine.japanese, "translate", lambda units: [(u, "下書き") for u in units])
    store.update_settings({"ai": "auto", "ai_quality": "high"})
    engine.views[VIDEO] = Viewing(pos=0, seen=float("inf"))
    while engine._draft_next():
        pass
    assert {c["engine"] for c in store.cues(VIDEO, "ja")} == {"local:sentence"}
    batch = engine.next_batch(video, Viewing(pos=0), store.settings(), 60)
    assert len(batch) == 12  # drafts still wait for the agent
    engine.translate(video, batch, "auto")
    assert {c["engine"] for c in store.cues(VIDEO, "ja")} == {"claude:high"}
    engine._translate_here(video, batch)  # a slow draft that arrives last
    assert {c["engine"] for c in store.cues(VIDEO, "ja")} == {"claude:high"}
    assert engine.next_batch(video, Viewing(pos=0), store.settings(), 60) is None
    assert "ai" not in engine.status.get(VIDEO, {})  # nothing to say while it works


def test_half_a_sentence_waits_for_its_end(store, engine, monkeypatch):
    seen = []
    monkeypatch.setattr(
        engine.japanese, "translate", lambda units: seen.extend(units) or [(u, "訳") for u in units]
    )
    store.touch_video(VIDEO, "Title", "Channel", 600)
    store.set_video(VIDEO, source="auto:en", lang="en", checked_at=1)
    parts = ["That is fine.", "I would like", "to know why."]
    store.add_units(VIDEO, [Unit(i * 1000, i * 1000 + 1000, text) for i, text in enumerate(parts)])
    units = store.units(VIDEO)
    engine._translate_here(store.video(VIDEO), units[:2])
    assert [u.text for u in seen] == ["That is fine."]
    engine._translate_here(store.video(VIDEO), units[1:])
    assert seen[-1].text == "I would like to know why."
    assert [(c["start"], c["end"]) for c in store.cues(VIDEO, "ja")] == [(0, 1000), (1000, 3000)]


def test_voices_are_told_apart_from_the_playhead_on(store, engine, monkeypatch):
    video = ready(store)
    settings = store.settings()
    view = Viewing(pos=125_000)
    slots = []
    while (slot := engine.next_voice_slot(video, view, settings)) is not None:
        slots.append(slot)
        store.run("INSERT INTO voiced VALUES(?,?)", VIDEO, slot)
    assert slots == [2, 3, 4, 5, 6, 7]  # the minute being watched, and five ahead
    store.set_video(VIDEO, live="is_live")
    assert engine.next_voice_slot(store.video(VIDEO), Viewing(pos=0), settings) is None


@pytest.mark.parametrize("protect", ["", "edited", "youtube", "phrase", "empty", "interrupted"])
def test_replay_repairs_only_cached_recognition_loops(store, engine, monkeypatch, protect):
    ready(store, units=0, source="asr", lang="ja")
    store.set_video(VIDEO, duration=30)
    left, right = Unit(0, 800, "前"), Unit(6100, 6700, "後")
    loop = [Unit(start, start + 2500, "私が" * 15) for start in (1000, 3500)]
    old = [left, *loop, right]
    store.add_units(VIDEO, old)
    store.add_cues(VIDEO, "en", [(left, "before"), (loop[0], "I " * 15), (right, "after")], "auto:high")
    store.run("INSERT INTO word_times VALUES(?,1000,1100,'私','whisper')", VIDEO)
    store.mark_heard(VIDEO, 0)
    video, settings = store.video(VIDEO), store.settings()
    view = Viewing(pos=4000, seen=1)
    assert engine.next_slot(video, Viewing(everything=True), settings) is None
    assert engine.next_slot(video, view, settings) == 0
    # An edit may arrive after the audio job has been scheduled.
    if protect in ("edited", "youtube"):
        store.add_cues(VIDEO, "en", [(loop[-1], "keep me")], protect)
    if protect == "phrase":
        store.save_phrase(VIDEO, 2000, 2100, "私", "I")
    before = store.cues(VIDEO, "en")
    words = [] if protect == "empty" else [Word(1000, 3000, " My"), Word(3000, 6000, " friends")]
    monkeypatch.setattr("ytll.engine.read_pcm", lambda *_: None)
    monkeypatch.setattr(engine.listener, "words", lambda *_, **kwargs: (words, "ja", 1))
    if protect == "interrupted":
        with monkeypatch.context() as stop:
            stop.setattr("ytll.timing.save", lambda *_: pytest.fail("interrupted"))
            with pytest.raises(pytest.fail.Exception, match="interrupted"):
                engine.listen_slot(video, 0, None, "base")
        assert store.cues(VIDEO, "en") == before
        assert store.units(VIDEO) == old
        assert engine.next_slot(video, view, settings) == 0
    engine.listen_slot(video, 0, None, "base")
    assert engine.next_slot(store.video(VIDEO), view, settings) is None
    assert store.heard(VIDEO) == {0}
    tokens = store.tuples("SELECT token FROM word_times WHERE video_id=? ORDER BY start", VIDEO)
    if protect in ("edited", "youtube", "phrase", "empty"):
        assert store.units(VIDEO) == old
        assert store.cues(VIDEO, "en") == before
        assert tokens == [("私",)]
    else:
        assert store.units(VIDEO) == [left, Unit(1000, 6000, "My friends"), right]
        assert [c["tr"] for c in store.cues(VIDEO, "en")] == ["before", "", "after"]
        assert tokens == [("My",), ("friends",)]


def test_download_crossing_slot_boundary_still_repairs_watched_line(store, engine, monkeypatch):
    import time

    ready(store, units=0, source="asr", lang="ja")
    store.set_video(VIDEO, duration=60)
    store.add_units(VIDEO, [Unit(24000, 27000, "私が" * 15), Unit(27000, 30000, "私が" * 15)])
    for slot in (0, 1):
        store.mark_heard(VIDEO, slot)
    engine.views[VIDEO] = Viewing(pos=29000, seen=time.monotonic())

    def download(_):
        engine.views[VIDEO].pos = 32000

    monkeypatch.setattr(engine, "_sound_of", download)
    monkeypatch.setattr("ytll.engine.read_pcm", lambda *_: None)
    monkeypatch.setattr(
        engine.listener, "words", lambda *_, **kwargs: ([Word(24000, 29000, " My friends")], "ja", 1)
    )
    assert engine._listen_ahead()
    assert store.units(VIDEO) == [Unit(24000, 29000, "My friends")]
    assert not engine._listen_ahead()


def test_changing_language_restores_archived_text_and_edits(store, engine):
    ready(store, 4)
    store.record_watch(VIDEO, 12000, 8000)
    store.add_cues(VIDEO, "ja", [(Unit(0, 4000, "line 0"), "手直し")], "edited")
    store.mark_heard(VIDEO, 0)
    store.run("INSERT INTO turns VALUES(?,5000)", VIDEO)
    store.run("INSERT INTO word_times VALUES(?,0,1000,'line','youtube')", VIDEO)
    store.run("INSERT INTO coaching VALUES(?,0,'ja','line','test','','')", VIDEO)
    original = {t: store.tuples(f"SELECT * FROM {t}") for t in store._caption_columns}
    assert engine.configure_recognition(VIDEO, {"fixed_lang": "ja", "speaker_count": 2})
    assert engine.target(store.video(VIDEO)) == "en"
    assert not any(store.tuples(f"SELECT * FROM {t}") for t in store._caption_columns)
    engine._look = lambda _: NoTrack(False, ("auto:en-orig", [Unit(0, 100, "wrong")]))
    engine._take(VIDEO, engine._epoch[VIDEO])
    assert not store.units(VIDEO) and store.video(VIDEO)["lang"] == "ja"
    engine._look = lambda _: NoTrack(False, ("manual:ja", [Unit(0, 100, "正しい")]))
    engine._take(VIDEO, engine._epoch[VIDEO])
    assert store.units(VIDEO)[0].text == "正しい"
    for _ in range(2):
        assert not engine.configure_recognition(VIDEO, {"fixed_lang": ""})
        assert store.video(VIDEO)["speaker_count"] == 2
        assert store.video(VIDEO)["lang"] == "en"
        assert {t: store.tuples(f"SELECT * FROM {t}") for t in store._caption_columns} == original
        assert not engine.configure_recognition(VIDEO, {"fixed_lang": "ja"})
        assert store.units(VIDEO)[0].text == "正しい"
    assert len(store.rows("SELECT * FROM watches")) == 1
    engine.forget(VIDEO)
    assert not store.rows("SELECT * FROM caption_versions") and not store.rows("SELECT * FROM recognition")


def test_live_changes_do_not_mix_in_flight_results_or_discard_the_past(store, engine):
    ready(store, 1, "live", "ja")
    store.set_video(VIDEO, live="is_live")
    calls = []

    def words(samples, model, lang, scale, *, fixed=False, live=False):
        assert live
        calls.append((lang, fixed))
        if len(calls) == 1:
            engine.configure_recognition(VIDEO, {"fixed_lang": "en"})
        return [Word(0, 500, "Yes.")], "en", 0.99

    engine.listener.words = words
    for t in [10000, 12000, 14000]:
        if t == 14000:
            engine.configure_recognition(VIDEO, {"fixed_lang": ""})
        engine.listen_live(VIDEO, t, 1, b"\0\0" * 16000)
    assert calls == [("ja", False), ("en", True), ("", False)]
    assert [u.start for u in store.units(VIDEO)] == [0, 12000, 14000]
    assert store.video(VIDEO)["lang"] == "en"


def test_archive_recheck_and_slot_follow_pinned_language(store, engine, monkeypatch):
    old = ready(store, 1, "asr", "ja")
    engine.configure_recognition(VIDEO, {"fixed_lang": "en"})
    engine._look = lambda _: NoTrack(False)
    engine._take(VIDEO, engine._epoch[VIDEO])
    assert store.video(VIDEO)["lang"] == "en"

    def words(samples, model, lang, rate, *, fixed, live):
        assert not live
        assert fixed and lang == "en"
        return [Word(0, 800, "Yes.")], "ja", 0.99

    monkeypatch.setattr("ytll.engine.read_pcm", lambda *args: [])
    engine.listener.words = words
    engine.listen_slot(old, 0, "sample", "base")
    assert store.units(VIDEO)[0].text == "Yes." and store.video(VIDEO)["lang"] == "en"


def test_live_wait_for_next_clause_but_release_a_final_fragment(store, engine):
    ready(store, 0, "live")
    store.set_video(VIDEO, live="is_live")
    video = store.video(VIDEO)
    store.add_units(
        VIDEO, [Unit(0, 1000, "All of them!"), Unit(1200, 2900, "With the whole management team")]
    )
    settings = store.settings() | {"ai": "auto"}
    engine._first_pending[VIDEO] = -60
    first = engine.next_batch(video, Viewing(), settings, 60)
    assert [u.start for u in first] == [0]
    store.add_cues(VIDEO, "ja", [(first[0], "全部！")], "claude:best")
    engine._first_pending[VIDEO] = -60
    assert [u.start for u in engine.next_batch(video, Viewing(), settings, 60)] == [1200]


def test_live_auto_ellipsis_never_hides_words_or_rewrites_a_human_edit(store, engine):
    ready(store, 0, "live")
    store.add_units(
        VIDEO, [Unit(0, 900, "With"), Unit(900, 4100, "the whole team."), Unit(4300, 5100, "Well…")]
    )
    store.add_cues(
        VIDEO,
        "ja",
        [(Unit(0, 4100, "With..."), "全員と……"), (Unit(4300, 5100, "Well…"), "あの…")],
        "claude:best",
    )
    first, second = store.cues(VIDEO, "ja")
    assert first["text"] == "With the whole team." and first["tr"] == "全員と"
    assert second["text"] == "Well…" and second["tr"] == "あの…"
    store.add_cues(VIDEO, "ja", [(Unit(0, 4100, "With..."), "ええと…")], "edited")
    assert store.cues(VIDEO, "ja")[0]["tr"] == "ええと…"


def test_priority_and_translation_windows_follow_the_playhead(store, engine):
    video = ready(store, 0, "asr")
    settings = store.settings() | {"asr_ahead_min": 1, "ai_ahead_min": 1, "ai": "auto"}
    for i in range(3):
        store.mark_heard(VIDEO, i)
    store.add_units(VIDEO, [Unit(90000, 94000, "Finally.")])
    assert engine.next_slot(video, Viewing(pos=0), settings) is None
    assert engine.next_slot(video, Viewing(pos=30000), settings) == 3
    assert engine.next_batch(video, Viewing(pos=0), settings, 60) is None
    assert engine.next_batch(video, Viewing(pos=65000), settings, 1)[0].start == 90000


def test_captured_audio_prioritises_the_live_edge_and_catches_up_without_loss(store, engine):
    store.touch_video(VIDEO)
    for n in range(30):
        engine.hear(VIDEO, n * 4000, 1.0, bytes([n]) * 128000)
    blocks = []
    while packet := engine._next_live():
        assert packet.video_id == VIDEO and packet.rate == 1 and packet.epoch == 0
        assert len(packet.pcm) <= 16 * 32000
        blocks.append((packet.start, packet.pcm))
    assert blocks[0][0] == 104000 and blocks[1][0] == 0 and len(blocks) == 8
    assert b"".join(block for _, block in sorted(blocks)) == b"".join(bytes([i]) * 128000 for i in range(30))


def test_live_queue_keeps_seeks_silence_rates_and_language_boundaries(store, engine):
    store.touch_video(VIDEO)
    for start, rate in [(1000, 1), (3000, 1), (8000, 2), (9000, 1), (10000, 1)]:
        engine.hear(VIDEO, start, rate, b"\0" * 32000)
    engine.configure_recognition(VIDEO, {"fixed_lang": "en"})
    engine.hear(VIDEO, 11000, 1, b"\0" * 32000)
    packets = []
    while packet := engine._next_live():
        packets.append((packet.start, packet.rate, len(packet.pcm), packet.epoch))
    assert sorted(packets) == [
        (1000, 1, 32000, 0),
        (3000, 1, 32000, 0),
        (8000, 2, 32000, 0),
        (9000, 1, 64000, 0),
        (11000, 1, 32000, 1),
    ]


def test_live_queue_warning_clears_on_recovery(store, engine):
    store.touch_video(VIDEO)
    for n in range(100):
        engine.hear(VIDEO, n * 1000, 1, b"\0" * 32000)
    assert "飛ばしました" in engine.status[VIDEO]["backlog"]
    assert "0:00:09" in engine.status[VIDEO]["backlog"]
    assert len(engine._audio) == 90
    engine._process_live = lambda *args: None
    engine._pause = engine.stop.set
    engine._live_loop()
    assert not engine._audio and "backlog" not in engine.status[VIDEO]


def test_opted_in_audio_only_for_this_capture(store, engine, monkeypatch):
    from ytll import speech, speech_usage

    store.touch_video(VIDEO)
    store.set_video(VIDEO, live="is_live")
    sent = []

    def remote(store, pcm, lang, rate, *, active):
        assert active()
        sent.append(pcm)
        if len(sent) > 1:
            raise ValueError("送信失敗")
        return [Word(0, 4000, "Hello there.")], "en", 1

    monkeypatch.setattr(speech, "transcribe", remote)
    pcm = bytes(128000)
    engine.api_capture(VIDEO, "trial", True)
    engine.listen_live(VIDEO, 0, 1, pcm, "trial")
    assert store.units(VIDEO)[0].text == "Hello there."
    assert not store.rows("SELECT * FROM word_times")
    engine.listen_live(VIDEO, 0, 1, pcm, "trial")
    engine.listen_live(VIDEO, 4000, 1, pcm)
    engine.listen_live(VIDEO, 8000, 1, pcm, "other")
    assert len(sent) == 1 and engine.listener.calls == 2
    engine.listen_live(VIDEO, 12000, 1, pcm, "trial")
    engine.listen_live(VIDEO, 16000, 1, pcm, "trial")
    assert len(sent) == 2 and engine.listener.calls == 4
    assert "送信失敗" in engine.status[VIDEO]["speech_api"]
    engine.api_capture(VIDEO, "again", True)
    engine.hear(VIDEO, 20000, 1, pcm, "again")
    engine.hear(VIDEO, 24000, 1, pcm)
    engine.api_capture(VIDEO, "again", False)
    engine._pause = engine.stop.set
    engine._live_loop()
    assert engine.listener.calls == 6 and len(sent) == 2
    assert speech_usage.usage(store)["today"]["local_seconds"] == 24
