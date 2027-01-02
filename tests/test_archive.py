import hashlib
import io
import json
from types import SimpleNamespace

import pytest

from ytll import localmt
from ytll.ai import AI, AIError
from ytll.archive import Archive
from ytll.db import Store, now
from ytll.engine import Engine, Viewing
from ytll.export import to_ass
from ytll.text import Unit, Word
from ytll.youtube import Look, YouTubeError, parse_live_chat

V = "abcde123456"


@pytest.fixture
def app(tmp_path, monkeypatch):
    monkeypatch.setenv("YTLL_HOME", str(tmp_path / "home"))
    store = Store()
    store.touch_video(V, "Title", "Channel", 6000)
    store.set_video(V, lang="en", source="manual:en", checked_at=now())
    store.add_units(V, [Unit(0, 1000, "I get it."), Unit(600000, 601000, "What's up?")])
    bg = Archive(Engine(store))
    yield bg
    store.close()


def ready(bg):
    bg.store.run("UPDATE archive_jobs SET next_try=0")


def test_members_only_metadata_stops_archive_retries_but_accepts_playing_tab_audio(app, monkeypatch):
    s, engine = app.store, app.engine
    s.set_video(V, source="", checked_at=0)
    s.update_settings({"speakers": "on", "asr": "ahead", "ai": "off"})
    calls = []

    def unavailable(vid):
        calls.append(vid)
        raise YouTubeError("Join this channel to get access to members-only content.")

    engine._look = unavailable
    app.enqueue(V)
    assert app.step() and not app.step()
    job = app.active()[0]
    assert calls == [V] and job["tab_only"] and "yt-lang-learn アイコン" in job["message"]
    assert engine.next_slot(s.video(V), Viewing(), s.settings()) is None
    assert not engine._listen_ahead()
    monkeypatch.setattr(engine.listener, "words", lambda *a, **k: ([Word(0, 700, "Hello.")], "en", 0.99))
    engine.listen_live(V, 10_000, 1, bytes(32000))
    assert s.units(V, 10000, 12000) == [Unit(10000, 10700, "Hello.")]
    assert s.video(V)["source"] == "live"
    assert engine.next_voice_slot(s.video(V), Viewing(), s.settings()) is None
    assert "3区間保存済み" in app.active()[0]["message"]
    assert app.active()[0]["last_caption"] == 600000
    assert "subs" not in engine.status[V]
    app.cancel(V, dismiss=True)
    assert not app.active() and len(s.units(V)) == 3


def test_legacy_member_title_is_only_a_hint_for_existing_failures(app):
    s = app.store
    s.set_video(V, title="【MEMBERS ONLY】Test", source="live")
    app.enqueue(V)
    assert not app.active()[0].get("tab_only")
    app._state({"video_id": V}, "failed", "字幕を取得できませんでした")
    assert app.active()[0]["tab_only"]
    assert not s.video(V)["tracks"].get("members_only")
    s.set_video(V, title="Members only? A public explainer")
    assert not app.active()[0].get("tab_only")


def test_automatic_watch_finishes_full_local_only_and_retires(app, monkeypatch):
    monkeypatch.setattr(app.engine.japanese, "translate", lambda rows: [(r, "訳") for r in rows])
    app.enqueue(V)
    assert app.step()
    assert app.active()[0]["state"] == "waiting"
    assert not app.engine._watched(for_audio=True)
    assert app.engine._translate_next()
    assert not app.engine._translate_next()
    assert not app.engine.views
    assert len([c for c in app.store.cues(V, "ja") if c["tr"]]) == 2
    ready(app)
    assert app.step() and not app.active()
    assert not app.store.media(V)
    app.enqueue(V)
    assert not app.step()


def test_never_launch_agent_for_offline_queue(app):
    app.enqueue(V)
    assert app.step()
    app.store.update_settings({"ai": "auto"})
    app.engine.ai = AI(lambda *_: pytest.fail("no agent for a local backfill"))
    assert not app.engine._translate_next()
    assert not app.engine.views


def test_failed_info_limited_and_can_retry(app, monkeypatch):
    app.store.set_video(V, duration=0, source="", checked_at=0)
    app.engine._look = lambda _: (_ for _ in ()).throw(YouTubeError("offline"))
    app.enqueue(V)
    for _ in range(3):
        ready(app)
        assert app.step()
    assert app.active()[0]["state"] == "failed"
    assert not app.step()
    app.retry(V)
    assert app.active()[0]["state"] == "waiting"
    app.engine.forget(V)
    assert app.active() == []


def test_auto_never_saves_video_and_keeps_only_transcript(app, monkeypatch):
    app.store.drop_subtitles(V)
    app.store.set_video(V, source="", duration=64, checked_at=now())
    app.store.update_settings({"ai": "off"})
    app.enqueue(V)
    assert app.step()
    assert app.engine._watched(for_audio=True)[0][1].local_audio
    assert not app.store.media(V)
    app.engine.views[V].pos = 62000
    assert app.engine.next_slot(app.store.video(V), app.engine.views[V], app.store.settings()) == 2
    app.store.mark_heard(V, 2)
    assert app.engine.next_slot(app.store.video(V), app.engine.views[V], app.store.settings()) == 0
    app.store.mark_heard(V, 0)
    app.store.mark_heard(V, 1)
    ready(app)
    assert app.step() and not app.active()
    assert not app.engine._translate_next() and not app.engine.views


def test_finished_asr_deletes_only_its_own_temp_file(app, tmp_path, monkeypatch):
    from ytll.db import data_dir

    folder = data_dir() / "audio"
    folder.mkdir()
    app.store.set_video(V, duration=20, source="asr")
    monkeypatch.setattr("ytll.engine.read_pcm", lambda *args: None)
    monkeypatch.setattr(app.engine.listener, "words", lambda *args, **kwargs: ([], "en", 1.0))
    temp = folder / (V + ".webm")
    temp.write_bytes(b"temporary")
    app.engine.listen_slot(app.store.video(V), 0, temp, "base")
    assert not temp.exists()
    user = tmp_path / "chosen.mkv"
    user.write_bytes(b"saved")
    app.store.remember_media(V, user)
    app.engine.listen_slot(app.store.video(V), 0, app.engine._sound_of(V), "base")
    assert user.read_bytes() == b"saved"


def test_live_waits_for_archive_and_refresh_does_not_drop_original(app):
    app.store.set_video(V, live="is_live")
    app.enqueue(V)
    assert app.step() and "配信終了" in app.active()[0]["message"]
    before = app.store.units(V)
    app.engine._look = lambda _: (_ for _ in ()).throw(YouTubeError("429"))
    app.engine.fetch(V, wait=True)
    assert app.store.units(V) == before
    assert "429" in app.engine.status[V]["subs"]

    class ArchiveLook:
        lang = "en"
        live = "was_live"
        has_chat = True
        info = {"title": "archive", "duration": 200}
        manual = {}
        auto = {"en-orig": True}

        def spoken_track(self):
            return "auto:en-orig", [Unit(10, 1000, "Hi there.")]

        def human_track(self, target):
            return "manual:ja", [Unit(10, 1000, "やあ。")]

    app.engine._look = lambda _: ArchiveLook()
    app.store.set_video(V, checked_at=now() - 301)
    ready(app)
    assert app.step() and not app.active()
    assert app.store.cues(V, "ja")[0]["tr"] == "やあ。"
    assert app.store.video(V)["live"] == "was_live"


def test_discards_late_result_after_forget(app):
    def late(rows):
        app.engine.forget(V)
        return [(r, "late") for r in rows]

    app.engine.japanese.translate = late
    app.engine.translate(app.store.video(V), app.store.units(V), "local")
    assert app.store.video(V) is None and not app.store.cues(V, "ja")


def test_retry_on_asr_stops_after_two_errors(app):
    tries = []
    app.store.drop_subtitles(V)
    app.store.set_video(V, source="", duration=120, checked_at=now())

    def broken(*args):
        tries.append(1)
        raise RuntimeError("no audio")

    app.engine._sound_of = broken
    with pytest.raises(RuntimeError, match="停止"):
        app.engine.prepare(V)
    assert len(tries) == 2


def test_local_installer_recovers_and_verifies(tmp_path, monkeypatch):
    monkeypatch.setenv("YTLL_HOME", str(tmp_path))
    monkeypatch.setattr(localmt, "FILES", {"model.bin": hashlib.sha256(b"good").hexdigest()})

    def fake(value):
        monkeypatch.setattr(localmt, "urlopen", lambda url, timeout: io.BytesIO(value))

    fake(b"broken")
    with pytest.raises(AIError):
        localmt.install()
    fake(b"good")
    path = localmt.install() / "model.bin"
    assert path.read_bytes() == b"good"
    fake(b"bad")
    assert localmt.install() == path.parent
    path.write_bytes(b"faulty")
    with pytest.raises(AIError):
        localmt.install()
    assert path.read_bytes() == b"faulty"


def test_local_inference_splits_long_input_and_preserves_untranslated_names():
    model = localmt.Japanese()
    model.source = SimpleNamespace(encode=lambda s, out_type: list(s))
    model.target = SimpleNamespace(decode=lambda tokens: "".join(tokens))

    def mock(parts, **kwargs):
        assert all(len(p) <= 129 and p[-1] == "</s>" for p in parts)
        return [SimpleNamespace(hypotheses=[["⁇" if p[0] == "X" else "訳"]]) for p in parts]

    model.model = SimpleNamespace(translate_batch=mock)
    rows = [Unit(0, 1000, ">> " + "z" * 260), Unit(2000, 2300, "X")]
    assert model.translate(rows) == [(rows[0], "訳訳訳"), (rows[1], "")]
    assert localmt.supports("en-US", "ja") and not localmt.supports("es", "ja")


def test_phrase_suggestion_cost_for_long_stream_is_one_request(app, monkeypatch):
    app.store.update_settings({"ai": "claude", "daily": 2})
    app.store.add_units(V, [Unit(i * 4000, i * 4000 + 3000, f"something {i}") for i in range(1500)])
    prompts = []

    def fake(provider, prompt):
        data = json.loads(prompt.split("\n\n")[-1])
        prompts.append(data)
        return json.dumps({"p": [[i, line, "訳", "ヒント"] for i, line in data["lines"][:5]]})

    monkeypatch.setattr("ytll.ai.shutil.which", lambda p: p)
    app.engine.ai = AI(fake)
    assert app.engine.find_phrases(V) == 2
    assert len(prompts) == 1 and len(prompts[0]["lines"]) <= 90
    assert app.store.row("SELECT SUM(learning) AS n FROM phrases")["n"] == 0


def test_spoken_track_never_picks_translated_automatic_suffix():
    look = Look.__new__(Look)
    look.lang = "en"
    look.manual = {}
    look.auto = {"en-de": True, "ja-orig": True}
    look._units = lambda _data, code: [Unit(0, 500, code)]
    assert look.spoken_track() is None
    look.auto["en-orig"] = True
    assert look.spoken_track()[0] == "auto:en-orig"
    look.manual = {"en-US": True}
    assert look.spoken_track()[0] == "manual:en-US"


def test_comments_preserve_multiple_at_same_time_and_clip_ends(tmp_path):
    def item(text):
        return {
            "addChatItemAction": {
                "item": {"liveChatTextMessageRenderer": {"message": {"runs": [{"text": text}]}}}
            }
        }

    path = tmp_path / "chat.json"
    action = {"replayChatItemAction": {"videoOffsetTimeMsec": "3400", "actions": [item("one"), item("two")]}}
    path.write_text("bad\n" + json.dumps(action) + "\n")
    comments = parse_live_chat(path)
    assert len(comments) == 2
    cues = [{"start": 500, "end": 5000, "text": "text", "tr": "訳"}]
    rendered = to_ass(cues, comments, 3000, 1000)
    assert rendered.count("Dialogue:") == 3
    assert rendered.count(",0:00:03.00,") == 3
    assert "0:00:11.40" not in rendered


def test_takeout_backfill_can_pause_and_live_viewing_preempts_it(app, monkeypatch):
    from ytll.history import import_entries

    store = app.store
    a, b, c = "aaaaaaaaaaa", "bbbbbbbbbbb", "ccccccccccc"
    history = [
        {"titleUrl": "https://www.youtube.com/watch?v=" + key, "time": f"2022-01-0{i + 1}T04:11:27Z"}
        for i, key in enumerate((a, b, c))
    ]
    assert import_entries(store, history)["added"] == 3
    assert not app.active()
    assert import_entries(store, history, captions=True)["queued"] == 3
    assert import_entries(store, history, captions=True)["queued"] == 0
    store.update_settings({"takeout": "off"})
    assert not app.step() and app.active()[0]["state"] == "paused"
    calls = []

    def fetch(vid, wait):
        assert wait
        calls.append(vid)
        store.set_video(vid, source="manual:en", lang="en", checked_at=now(), duration=12)
        store.add_units(vid, [Unit(0, 3000, "It helps.")])

    monkeypatch.setattr(app.engine, "fetch", fetch)
    app.enqueue(a)
    assert app.step() and calls == [a]
    store.update_settings({"takeout": "on"})
    assert app.step() and calls == [a, c]
    assert not app.step()
    app.next_import = 0
    assert not app.step()
    store.run("UPDATE archive_jobs SET state='done' WHERE state='waiting'")
    assert app.step() and calls == [a, c, b]
    assert not store.rows("SELECT * FROM media")


def test_forget_leaves_chosen_and_unrelated_files(app):
    from ytll.db import data_dir

    folder = data_dir() / "audio"
    folder.mkdir()
    chosen = folder / (V + ".webm")
    note = folder / (V + ".md")
    part = folder / (V + ".m4a.part")
    other = folder / "bbbbbbbbbbb.m4a"
    for path in chosen, note, part, other:
        path.write_bytes(b"1234")
    app.store.remember_media(V, chosen)
    app.engine.forget(V)
    assert chosen.exists() and note.exists() and other.exists()
    assert not part.exists()


def test_live_gap_filling_preserves_existing_words_and_time(app, tmp_path, monkeypatch):
    from ytll.text import Word

    app.store.drop_subtitles(V)
    app.store.set_video(V, source="live", lang="", duration=15, checked_at=now())
    app.store.add_units(V, [Unit(100, 200, "live")])
    monkeypatch.setattr("ytll.engine.read_pcm", lambda *args: None)
    monkeypatch.setattr(
        app.engine.listener,
        "words",
        lambda *args, **kwargs: (
            [Word(0, 80, "before"), Word(100, 180, "repeat"), Word(200, 250, "after")],
            "en",
            0.99,
        ),
    )
    app.engine.listen_slot(app.store.video(V), 0, tmp_path / "recording.mkv", "base")
    assert app.store.units(V) == [Unit(0, 80, "before"), Unit(100, 200, "live"), Unit(200, 250, "after")]
    video = app.store.video(V)
    assert video["source"] == "asr" and video["lang"] == "en"
    app.store.update_settings({"ai": "muse"})
    from ytll.engine import Viewing

    assert len(app.engine.next_batch(video, Viewing(everything=True), app.store.settings(), 60)) == 3


def test_early_queue_schema_and_interrupted_sync(tmp_path):
    import sqlite3

    from ytll.history import import_entries, snapshot

    path = tmp_path / "legacy.db"
    legacy = sqlite3.connect(path)
    legacy.execute(
        "CREATE TABLE archive_jobs(video_id TEXT PRIMARY KEY REFERENCES videos(id) ON DELETE CASCADE,"
        "mode TEXT NOT NULL, state TEXT NOT NULL, message TEXT NOT NULL DEFAULT '',"
        "created INTEGER NOT NULL, next_try INTEGER NOT NULL DEFAULT 0, attempts INTEGER NOT NULL DEFAULT 0)"
    )
    legacy.close()
    db = Store(path)
    archive = Archive(Engine(db))
    db.touch_video(V)
    archive.enqueue(V)
    db.run("UPDATE archive_jobs SET state='running', attempts=1 WHERE video_id=?", V)
    other, skip, lost = "aaaaaaaaaaa", "bbbbbbbbbbb", "ccccccccccc"

    def entry(key):
        return [{"titleUrl": "https://www.youtube.com/watch?v=" + key, "time": "2025-01-02T05:00:00Z"}]

    assert import_entries(db, entry(other), captions=True)["queued"] == 1
    assert import_entries(db, entry(skip))["added"] == 1
    t = now()
    assert snapshot(db, lost, dict(session="lost-tab", seq=1, started=t, at=t, first=0, pos=2000, total=2000))
    db.close()
    db = Store(path)
    archive = Archive(Engine(db))
    archive.recover()
    archive.recover()
    assert db.rows("SELECT video_id,mode,state,attempts FROM archive_jobs ORDER BY video_id") == [
        dict(video_id=other, mode="captions", state="queued", attempts=0),
        dict(video_id=V, mode="captions", state="waiting", attempts=1),
        dict(video_id=lost, mode="captions", state="waiting", attempts=0),
    ]
    assert db.row("SELECT COUNT(*) AS n FROM watches")["n"] == 3
    db.close()


def test_cancel_and_dismiss_survive_late_result_and_restart(app):
    app.enqueue(V)
    job = app.active()[0]
    app._state(job, "running")
    app._finish(V, audio=True)
    app.cancel(V)
    app._state(job, "done")
    app._finish(V, audio=True)
    assert not app.engine.views.get(V)
    app.recover()
    app.enqueue(V)
    assert app.active()[0]["state"] == "cancelled"
    app.retry(V)
    app._state(job, "failed")
    app.cancel(V, dismiss=True)
    assert not app.active()
    assert app.store.units(V)


def test_export_waiting_and_running_can_stop(app, monkeypatch):
    import threading
    import time

    from ytll import server

    started, resume = threading.Event(), threading.Event()

    def fake_video(*args, check, **kwargs):
        started.set()
        resume.wait(timeout=3)
        check()
        pytest.fail("cancelled export reached final save")

    monkeypatch.setattr(server, "make_video", fake_video)
    service = server.App(app.store, app.engine)
    first = service.start_export(app.store.video(V), {"section": None})
    assert started.wait(timeout=3)
    next_job = service.start_export(app.store.video(V), {"section": None})
    service.cancel_export(next_job["id"], False)
    service.cancel_export(first["id"], False)
    assert [j["state"] for j in service.exports] == ["cancelled", "cancelling"]
    resume.set()
    for _ in range(100):
        if service.exports[1]["state"] == "cancelled":
            break
        time.sleep(0.01)
    for job in (first, next_job):
        service.cancel_export(job["id"], True)
    assert not service.exports
