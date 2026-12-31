import json
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime

import pytest

from ytll import history, listening, muse, review
from ytll.db import Store, now
from ytll.engine import Engine
from ytll.expressions import matches
from ytll.text import Unit

VID = "aaaaaaaaaaa"
OTHER = "bbbbbbbbbbb"


@pytest.fixture
def store(tmp_path, monkeypatch):
    monkeypatch.setenv("YTLL_HOME", str(tmp_path))
    db = Store()
    yield db
    db.close()


def seed(store, video=VID, lang="en", lines=None):
    lines = lines or [
        "I mean, that was kinda quick.",
        "You know the feeling.",
        "I dunno.",
        "I mean it.",
        "See you.",
        "Did you hear that?",
    ]
    store.touch_video(video, "Test video", "A channel", 62)
    store.set_video(video, lang=lang, source="manual:" + lang, checked_at=now())
    units = [Unit(i * 10000, i * 10000 + 3000, line) for i, line in enumerate(lines)]
    store.add_units(video, units)
    store.add_cues(video, "ja", [(item, "仮の訳" + str(i)) for i, item in enumerate(units)], "youtube")
    store.save_video(video)


def result(card, grade=1):
    return {"key": card["key"], "grade": grade}


def test_discovery_is_bounded_contextual_and_non_destructive(store):
    seed(store)
    cards = listening.lesson(store)["cards"]
    assert len(cards) == 3
    assert [c["key"] for c in cards] == [c["key"] for c in listening.lesson(store)["cards"]]
    top = cards[0]
    assert top["text"] == "I mean" and top["note"] and top["tr"]
    assert top["count"] == 2 and top["others"][0]["start"] == 30000
    assert len({c["start"] for c in cards}) == 3
    assert len(store.units(VID)) == 6
    assert not store.rows("select * from phrases")
    assert store.history()[0]["times"] == 0


def test_distinct_expressions_and_contractions():
    groups = list(matches("Do you know what I mean? I don’t know. I dunno. Want to?"))
    assert [hit[0].name for hit in groups] == [
        "do you know",
        "I mean",
        "I don't know",
        "I don't know",
        "want to",
    ]
    assert groups[2][1] == "I don’t know"
    assert not list(matches("unwanted significantly"))


def test_review_retries_and_limit(store):
    seed(store)
    cards = listening.lesson(store)["cards"]
    assert muse.apply_scores(store, [result(cards[0], 0)]) == 1
    assert muse.apply_scores(store, [result(cards[0], 0)]) == 0
    with pytest.raises(ValueError):
        muse.apply_scores(store, [result(cards[0], 2)])
    assert listening.lesson(store)["done"] == 1
    assert len(listening.lesson(store)["cards"]) == 2
    assert muse.apply_scores(store, [result(c) for c in cards[1:]]) == 2
    complete = listening.lesson(store)
    assert complete["cards"] == [] and complete["done"] == 3
    assert len(store.rows("select * from reviews")) == 3
    assert not muse.packet(complete)
    assert listening.video_lesson(store, VID)
    assert not store.rows("select * from watches")


def test_daily_card_with_no_video_link(store):
    engine = Engine(store)
    engine.save_phrase(None, 0, 0, "thanks", "ありがとう")
    engine.save_phrase(None, 0, 0, "okay", "わかった")
    cards = listening.lesson(store)["cards"]
    assert len(cards) == 2
    assert len(muse.handoff(listening.lesson(store))["cards"]) == 2
    assert muse.apply_scores(store, [result(c) for c in cards]) == 2


def test_concurrent_muse_and_web_are_once_only(store):
    seed(store)
    key = listening.lesson(store)["cards"][0]["key"]
    other = Store(store.path)
    try:
        with ThreadPoolExecutor(max_workers=2) as workers:
            results = list(workers.map(lambda db: listening.score(db, key, 1)["recorded"], [other, store]))
        assert sorted(results) == [False, True]
        assert len(store.rows("select * from reviews")) == 1
    finally:
        other.close()


@pytest.mark.parametrize("bad", [True, 3, -1, None, "1", 1.5])
def test_muse_result_batch_rolls_back_entirely(store, bad):
    seed(store)
    a, b, *_ = listening.lesson(store)["cards"]
    with pytest.raises(ValueError):
        muse.apply_scores(store, [result(a), result(b, bad)])
    assert not store.rows("select * from reviews")
    assert not store.rows("select * from phrases")


def test_daily_limit_and_settings_are_atomic(store):
    seed(store)
    assert store.update_settings({"daily": -1})["daily"] == 1
    assert len(listening.lesson(store)["cards"]) == 1
    assert store.update_settings({"daily": 999})["daily"] == 10
    with pytest.raises(ValueError):
        store.update_settings({"daily": 2, "ai": "unknown"})
    assert store.settings()["daily"] == 10
    before = store.video(VID)["rev"]
    store.update_settings({"native": "fr"})
    assert store.video(VID)["rev"] > before


def test_new_day_before_dawn(monkeypatch, store):
    seed(store)
    two = int(datetime(2026, 1, 30, 2).timestamp())
    four = int(datetime(2026, 1, 30, 4).timestamp())
    monkeypatch.setattr(listening, "now", lambda: two)
    monkeypatch.setattr(review, "now", lambda: two)
    cards = listening.lesson(store)["cards"]
    assert listening.day_start(two) == int(datetime(2026, 1, 29, 4).timestamp())
    first = listening.score(store, cards[0]["key"], 1)
    assert first["due_at"] == four
    monkeypatch.setattr(listening, "now", lambda: four)
    with pytest.raises(ValueError):
        listening.score(store, cards[1]["key"], 2)
    fresh = listening.lesson(store)
    assert fresh["done"] == 0 and fresh["cards"][0]["text"] == cards[0]["text"]
    assert fresh["cards"][0]["key"] != cards[0]["key"]
    today = listening.review_day(store)
    assert today["today"] == "2026-01-30"
    assert today["previous"] == [today["yesterday"]] == ["2026-01-29"]
    before = store.rows("SELECT * FROM lesson_cards")
    archived = listening.review_day(store, "2026-01-29")
    assert [c["text"] for c in archived["cards"]] == [c["text"] for c in cards]
    assert all("key" not in c for c in archived["cards"])
    assert archived["cards"][0]["grade"] == 1 and archived["cards"][1]["grade"] is None
    for unavailable in ("2026-01-30", "2026-01-28", []):
        with pytest.raises(ValueError):
            listening.review_day(store, unavailable)
    assert store.rows("SELECT * FROM lesson_cards") == before
    assert listening.review_day(store) == today


def test_open_practice_at_a_subtitle_outside_the_suggestions(store):
    seed(store)
    store.update_settings({"daily": 1})
    assert 50000 not in {c["start"] for c in listening.video_lesson(store, VID)}
    cards = listening.video_lesson(store, VID, at=50000)
    assert cards[-1]["context"] == "Did you hear that?"
    assert cards[-1]["translation"] == "仮の訳5"
    assert len(listening.video_lesson(store, VID, at=cards[0]["start"])) == 1
    assert not store.rows("SELECT * FROM lesson_cards")


def test_delayed_word_then_bookmark_reused_later(store, monkeypatch):
    when = listening.day_start(now()) + 600
    monkeypatch.setattr(listening, "now", lambda: when)
    monkeypatch.setattr(review, "now", lambda: when)
    miss = listening.mark(store, VID, 21600)
    assert listening.mark(store, VID, 23000) == miss
    (waiting,) = listening.video_lesson(store, VID)
    assert waiting["start"] == 15600 and not waiting["text"]
    assert muse.packet(listening.lesson(store)) == ""
    seed(store)
    card = listening.lesson(store)["cards"][0]
    assert card["miss"] == miss and card["text"] == "I dunno"
    listening.score(store, card["key"], 2)
    assert listening.video_lesson(store, VID)[0]["miss"] == miss
    assert not any(c.get("miss") for c in listening.lesson(store)["cards"])
    when += 86400
    assert listening.mark(store, VID, 21600) == miss
    new = listening.lesson(store)["cards"][0]
    assert new["miss"] == miss
    listening.score(store, new["key"], 0)
    assert len(store.rows("SELECT * FROM phrases")) == 1
    assert len(store.rows("SELECT * FROM reviews")) == 2


def test_misses_due_then_fresh_and_free_muse_without_keys(store):
    seed(store)
    seed(store, OTHER, "es", ["Hola, ¿qué tal?", "[Music]", "Hay que ver."])
    engine = Engine(store)
    phrase = engine.save_phrase(OTHER, 0, 3000, "qué tal", "どう？")
    listening.mark(store, VID, 1400)
    listening.mark(store, VID, 12000)
    cards = listening.lesson(store)["cards"]
    assert cards[0]["reason"] == "聞き逃し" and cards[1]["phrase"] == phrase
    assert cards[2]["reason"] == "聞き逃し"
    packet = muse.packet(listening.lesson(store))
    assert "https://youtu.be/" + VID in packet
    assert not any(
        field in packet for field in ("title", "watched_ms", "Test video", "A channel", "sessions")
    )
    data = muse.for_video(store, OTHER)
    assert {c["lang"] for c in data["cards"]} == {"es"}
    assert "[Music]" not in muse.packet(data)
    assert '"key"' not in muse.packet(data) and "自由練習" in muse.packet(data)


def test_watch_only_preserves_seek_and_full_practice(store):
    seed(store)
    t = now()
    history.snapshot(
        store,
        VID,
        dict(
            session="abc123test",
            seq=1,
            started=t,
            at=t,
            first=12000,
            pos=23500,
            total=2500,
            spans=[[12000, 13000], [22000, 23500]],
        ),
    )
    daily = listening.lesson(store)
    assert {c["start"] for c in daily["cards"]} == {10000, 20000}
    assert listening.video_lesson(store, VID)[0]["start"] == 0


def test_watch_snapshots_delayed_and_racing(store):
    t = now()
    rec = dict(
        session="xy-12345678",
        seq=12,
        started=t - 22,
        at=t,
        first=4500,
        pos=12000,
        total=6650,
        spans=[[4500, 12000]],
        title="100%_real",
    )
    assert history.snapshot(store, VID, rec)
    assert not history.snapshot(store, VID, rec)
    assert not history.snapshot(store, VID, rec | {"seq": 7, "total": 1200})
    assert history.snapshot(store, VID, rec | {"seq": 13, "pos": 3500, "total": 7865})
    assert history.snapshot(store, VID, rec | {"session": "second-tab-id", "first": 3500, "pos": 14000})
    (vid,) = store.history("%_")
    assert vid["times"] == 2 and vid["watched_ms"] == 14515 and vid["last_pos"] == 14000
    assert not store.history("_not")
    with pytest.raises(ValueError):
        history.snapshot(store, OTHER, rec)
    assert not store.video(OTHER)
    for change in [
        {"seq": True},
        {"spans": [[3, 1]]},
        {"spans": [[1, True]]},
        {"at": t + 800},
        {"session": "x"},
    ]:
        with pytest.raises(ValueError):
            history.snapshot(store, VID, rec | change)


def test_history_import_no_invented_listening_and_pagination(store, tmp_path):
    path = tmp_path / "watch-history.json"
    item = {
        "titleUrl": "https://youtube.com/watch?v=" + VID,
        "time": "2022-05-02T10:21:42.799Z",
        "title": "Watched News",
        "subtitles": [{"name": "Channel"}],
    }
    extra = [
        {"titleUrl": "https://youtu.be/" + str(i).zfill(11), "time": "2022-05-02T09:00:00Z"}
        for i in range(207)
    ]
    path.write_text(
        json.dumps(
            [
                item,
                item,
                {},
                False,
                {"titleUrl": "https://example.com/watch?v=" + OTHER, "time": item["time"]},
                *extra,
            ]
        ),
        encoding="utf-8-sig",
    )
    assert history.import_takeout(store, path) == {"added": 208, "duplicates": 1, "skipped": 3}
    assert history.import_takeout(store, path)["added"] == 0
    rows = store.history()
    assert len(rows) == 200 and len(store.history(offset=200)) == 8
    assert rows[0]["title"] == "News" and rows[0]["channel"] == "Channel"
    assert rows[0]["watched_ms"] == 0 and rows[0]["times"] == 1
    assert listening.lesson(store)["cards"] == []
    assert not store.video(OTHER)


def test_muse_schema_and_rejected_answers(store):
    seed(store)
    blind = muse.front(store, listening.lesson(store))
    assert set(blind) == {"remaining", "key", "offline", "url", "stop_seconds"}
    item = muse.question(store, blind["key"])
    assert muse.reveal(store, item)["line"] == item["context"]
    assert "line" not in blind and "hint" not in blind
    for malformed in [{}, [], [{"key": "x", "grade": 1}], [{"key": "a" * 20, "grade": 2}], [None]]:
        with pytest.raises(ValueError):
            muse.apply_scores(store, malformed)


def test_library_search_translated_or_stored_phrase(store):
    seed(store)
    assert len(store.history("仮の訳3")) == 1
    Engine(store).save_phrase(VID, 20000, 23000, "outside the transcript", "日常")
    assert len(store.history("outside")) == len(store.history("日常")) == 1


def test_successful_card_rotates_context_without_splitting_review_schedule(store, monkeypatch):
    when = listening.day_start(now()) + 30
    monkeypatch.setattr(listening, "now", lambda: when)
    monkeypatch.setattr(review, "now", lambda: when)
    seed(store, lines=["I don't know about that.", "I dunno, maybe.", "I dunno, it was hard."])
    store.update_settings({"daily": 1})
    (card,) = listening.lesson(store)["cards"]
    listening.score(store, card["key"], 1)
    when += 86400
    (again,) = listening.lesson(store)["cards"]
    assert again["start"] != card["start"] and again["alternate"]
    assert "I dunno" in again["variants"]
    listening.score(store, again["key"], 2)
    stats = listening.lesson(store)["progress"]
    assert stats == {"expressions": 1, "total": 2, "transfers": 1, "first_try": 1}
    assert store.row("SELECT start FROM phrases")["start"] == card["start"]
    assert store.row("SELECT COUNT(*) AS n FROM phrases")["n"] == 1


def test_difficult_card_and_unwatched_context_stay_at_the_original_scene(store, monkeypatch):
    when = listening.day_start(now()) + 10
    monkeypatch.setattr(listening, "now", lambda: when)
    monkeypatch.setattr(review, "now", lambda: when)
    seed(store, lines=["I dunno, not today.", "I don't know about you."])
    store.session(VID, "mock-session", 1, when, when, 0, 4000, 4000, [[0, 4000]])
    (card,) = listening.lesson(store)["cards"]
    listening.score(store, card["key"], 0)
    when += 86400
    (same,) = listening.lesson(store)["cards"]
    assert same["start"] == 0 and not same.get("alternate")
    listening.score(store, same["key"], 1)
    when += 86400
    (same,) = listening.lesson(store)["cards"]
    assert same["start"] == 0 and not same.get("alternate")


def test_search_groups_reductions_and_rotates_videos(store):
    from ytll.search import scenes

    seed(store, lines=["I don’t know."] * 21)
    seed(store, OTHER, lines=["I dunno."] * 6)
    first = scenes(store, "I don't know")
    second = scenes(store, "I dunno", 12)
    third = scenes(store, "dunno", 24)
    assert first["more"] and second["more"] and not third["more"]
    assert [len(p["scenes"]) for p in (first, second, third)] == [12, 12, 3]
    assert len({(c["video_id"], c["start"]) for p in (first, second, third) for c in p["scenes"]}) == 27
    assert {c["video_id"] for c in first["scenes"][:2]} == {VID, OTHER}
    assert not scenes(store, "100%_")["scenes"]
    assert scenes(store, "仮の訳18")["scenes"][0]["start"] == 180000
    store.update_settings({"native": "fr"})
    assert not scenes(store, "仮の訳")["scenes"]
    with pytest.raises(ValueError):
        scenes(store, "  ")


def test_cross_video_transfer_and_retry_remember_the_actual_scene(store, monkeypatch):
    when = listening.day_start(now()) + 15
    monkeypatch.setattr(listening, "now", lambda: when)
    monkeypatch.setattr(review, "now", lambda: when)
    store.update_settings({"daily": 1})
    seed(store, lines=["I dunno about it.", "I don't know her."])
    (first,) = listening.lesson(store)["cards"]
    listening.score(store, first["key"], 1)
    seed(store, OTHER, lines=["I don't know yet.", "I dunno, maybe.", "Well, I dunno."])
    store.session(OTHER, "heard-video", 1, when, when, 0, 13000, 3200, [[10000, 13000]])
    when += 86400
    (alternate,) = listening.lesson(store)["cards"]
    assert alternate["video_id"] == OTHER and alternate["start"] == 10000 and alternate["alternate"]
    assert "別の動画" in alternate["reason"]
    listening.score(store, alternate["key"], 0)
    when += 86400
    (again,) = listening.lesson(store)["cards"]
    assert again["video_id"] == OTHER and again["start"] == 10000 and again["reason"] == "再挑戦"
    assert again["phrase"] == alternate["phrase"]
    listening.score(store, again["key"], 1)
    when += 86400
    (fresh,) = listening.lesson(store)["cards"]
    assert fresh["video_id"] == VID and fresh["start"] != first["start"]
    assert store.rows("SELECT video_id FROM phrases") == [{"video_id": VID}]


def test_filtered_search_preserves_selected_track_and_unicode(store):
    from ytll.search import scenes

    seed(store, lines=["I ‘d better go.", "KIND of short", "unrelated"])
    store.add_cues(VID, "ja", [(Unit(0, 13000, "I’d better go: kinda short"), "ÉDITION 100%_")], "manual")
    result = scenes(store, "kind of")
    assert len(result["scenes"]) == 1 and result["scenes"][0]["start"] == 0
    assert scenes(store, "édition")["scenes"] and scenes(store, "100%_")["scenes"]
    assert scenes(store, "I would")["scenes"][0]["matched"] == "I’d"
    assert not scenes(store, "I ‘d better")["scenes"]


def test_direction_and_habit_are_contextual(store):
    seed(store, lines=["I'm going to school.", "I would always go there."])
    by_word = {c["text"]: c for c in listening.video_lesson(store, VID)}
    assert "向かう" in by_word["going to"]["tr"]
    assert "always" in by_word["I would"]["note"]


def test_restatement_does_not_take_two_daily_slots_even_after_scoring(store):
    seed(
        store,
        lines=[
            "Well, the blue lamp is still there.",
            "The blue lamp we fixed is still there.",
            "That door makes such a funny noise!",
            "Nobody likes waiting outside.",
        ],
    )
    cards = listening.lesson(store)["cards"]
    assert len(cards) == 3
    assert sum("blue lamp" in c["text"] for c in cards) == 1
    lamp = next(c for c in cards if "blue lamp" in c["text"])
    listening.score(store, lamp["key"], 2)
    rest = listening.lesson(store)["cards"]
    assert len(rest) == 2
    assert not any("blue lamp" in c["text"] for c in rest)
    assert len(store.units(VID)) == 4


def test_shortcuts_are_searchable_but_not_auto_assigned(store):
    seed(store, lines=["F2.", "and me F5.", "105!", "I tried pressing F2.", "What the heck?"])
    cards = listening.lesson(store)["cards"]
    assert [c["text"] for c in cards] == ["What the heck", "I tried pressing F2."]
    assert len(store.units(VID)) == 5
    listening.mark(store, VID, 1000)
    first = listening.lesson(store)["cards"][0]
    assert first["reason"] == "聞き逃し" and first["context"] == "F2."


def test_lessons_prefer_separate_recordings_and_still_allow_adjacent_clips(store):
    seed(store, lines=["Other material."])
    video = store.video(VID)
    lines = [
        {"text": "Is it working?", "start": 1000, "end": 1800},
        {"text": "Let's see.", "start": 1800, "end": 2800},
        {"text": "I have everything set up.", "start": 13000, "end": 16000},
    ]
    cards = listening.suggestions(store, video, lines, 3)
    assert [c["text"] for c in cards] == ["Is it working", "set up", "Let's see"]
    assert listening.suggestions(store, video, lines, 1, earlier=cards[:1])[0]["text"] == "set up"
    assert all(c["note"] and c["tr"] for c in cards)


def test_casual_speech_does_not_match_inside_a_word():
    assert [item.name for item, _ in matches("It’s a you issue. Nevermind! How 'bout now?")] == [
        "a you issue",
        "never mind",
        "how about",
    ]
    assert not list(matches("We bought a headset upgrade."))


def test_spoken_clause_with_two_different_fillers_is_one_question(store):
    seed(
        store,
        lines=[
            "Let's see, get the mic.",
            "Okay, get the mic, there we go.",
            "What the heck?",
            "Is it working?",
        ],
    )
    draft = listening.lesson(store)["cards"]
    assert len(draft) == 3
    assert [c["text"] for c in draft] == ["Let's see", "What the heck", "Is it working"]
    listening.score(store, draft[0]["key"], 1)
    assert not any("get the mic" in c["context"] for c in listening.lesson(store)["cards"])
    listening.mark(store, VID, 11000)
    assert listening.lesson(store)["cards"][0]["text"].lower() == "there we go"


def test_caption_not_ready_does_not_cost_a_daily_slot(store):
    listening.mark(store, OTHER, 21000)
    waiting = listening.lesson(store)
    assert not waiting["cards"]
    assert muse.front(store, waiting) == {"remaining": 0, "waiting": 1}
    assert waiting["pending"]["at"] == 21000
    assert not store.rows("select * from lesson_cards")
    seed(store)
    full = listening.lesson(store)
    assert len(full["cards"]) == 3
    assert full["pending"]["video_id"] == OTHER and "key" not in full["pending"]
    assert OTHER not in muse.packet(full)
    seed(store, OTHER)
    ready = listening.lesson(store)
    assert ready["cards"][0]["reason"] == "聞き逃し"
    assert ready["cards"][0]["video_id"] == OTHER
    assert "pending" not in ready


def test_capped_day_still_links_pending_marks_without_grading_more(store):
    seed(store)
    store.update_settings({"daily": 1})
    listening.score(store, listening.lesson(store)["cards"][0]["key"], 2)
    listening.mark(store, OTHER, 4000)
    full = listening.lesson(store)
    assert full["done"] == 1 and not full["cards"]
    assert full["pending"] == {"video_id": OTHER, "title": "", "at": 4000}
    seed(store, OTHER, lines=["Look here."])
    assert "pending" not in listening.lesson(store)
    assert listening.lesson(store)["latest_miss"]["pos"] == 4000
    assert not listening.lesson(store)["cards"]
    assert len(store.rows("SELECT * FROM reviews")) == 1


def test_visible_caption_mark_keeps_short_adjacent_and_grouped_lines(store):
    store.touch_video(VID)
    store.set_video(VID, lang="en", source="manual:en", checked_at=now())
    lines = [
        Unit(0, 2990, "Did anyone bring an umbrella?"),
        Unit(3000, 3990, "I left mine"),
        Unit(4000, 5990, "on the train."),
    ]
    store.add_units(VID, lines)
    listening.mark(store, VID, 3000, 5990)
    card = listening.lesson(store)["cards"][0]
    assert card["context"] == "I left mine on the train."
    assert (card["start"], card["end"]) == (3000, 5990)
    listening.mark(store, VID, 4000, 5990)
    assert listening.video_lesson(store, VID)[0]["context"] == "on the train."
    assert store.row("SELECT COUNT(*) AS n FROM misses")["n"] == 2


def test_video_practice_groups_marks_with_same_playback_range(store):
    seed(store)
    first = listening.mark(store, VID, 2100)
    second = listening.mark(store, VID, 0, 3000)
    for at, expected in [(2100, first), (0, second)]:
        same = [c for c in listening.video_lesson(store, VID, at) if c["start"] == 0]
        assert len(same) == 1 and same[0]["miss"] == expected
    assert len(store.rows("SELECT id FROM misses")) == 2


def test_cancelled_captions_are_not_silently_pending(store):
    listening.mark(store, VID, 2000)
    store.queue_captions(VID, now())
    store.run("UPDATE archive_jobs SET state='cancelled' WHERE video_id=?", VID)
    assert listening.lesson(store)["pending"]["state"] == "cancelled"
    store.run("UPDATE archive_jobs SET state='waiting' WHERE video_id=?", VID)
    assert "state" not in listening.lesson(store)["pending"]
