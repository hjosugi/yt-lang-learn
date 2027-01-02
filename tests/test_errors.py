"""What the viewer reads when something fails: our sentences, never a tool's raw output."""

import json
import re
import sqlite3
import subprocess
import time

import pytest

from ytll import errors, youtube
from ytll.ai import AI, AIError
from ytll.archive import Archive
from ytll.db import Store
from ytll.engine import RETRY_AFTER, Engine
from ytll.speech_usage import Rejected

RAW = re.compile(r"ERROR:|Errno|--cookies|https://|Traceback|Error\b")
AGE = (
    "ERROR: [youtube] age00000001: Sign in to confirm your age. This video may be inappropriate for "
    "some users. Use --cookies-from-browser or --cookies for the authentication. See https://github.com/"
)


@pytest.fixture
def store(tmp_path, monkeypatch):
    monkeypatch.setenv("YTLL_HOME", str(tmp_path))
    store = Store()
    yield store
    store.close()


@pytest.fixture
def engine(store):
    return Engine(store, ai=AI(lambda *_: "{}"), listener=None, look=None)


@pytest.mark.parametrize(
    ("said", "expected"),
    [
        (AGE, "年齢確認"),
        ("ERROR: [youtube] x: Join this channel to get access to members-only content", "メンバー限定"),
        ("ERROR: [youtube] x: Private video. Sign in if you've been granted access", "非公開"),
        ("ERROR: [youtube] x: This video requires payment to watch.", "有料"),
        ("ERROR: [youtube] x: Sign in to confirm you’re not a bot.", "一時的に取得を断って"),
        ("ERROR: unable to download video data: HTTP Error 403: Forbidden", "一時的に取得を断って"),
        ("ERROR: [youtube] x: This content isn't available, try again later.", "一時的に取得を断って"),
        ("ERROR: [youtube] x: The page needs to be reloaded.", "一時的に取得を断って"),
        ("ERROR: [youtube] x: The uploader has not made this video available in your country", "地域"),
        ("ERROR: [youtube] x: This live event will begin in 3 hours.", "まだ始まっていません"),
        ("ERROR: [youtube] x: This live stream recording is not available.", "録画を準備"),
        ("ERROR: [youtube] x: Video unavailable. This video has been removed", "公開が終了"),
        ("ERROR: [youtube] x: Requested format is not available", "更新してください"),
        ("ERROR: Unable to download API page: <urlopen error timed out>", "ネットワーク"),
        (
            "ERROR: Unable to download webpage: [Errno -3] Temporary failure in name resolution",
            "ネットワーク",
        ),
        ("ERROR: unable to write data: [Errno 28] No space left on device", "空き容量"),
        ("ERROR: ffmpeg is not installed", "ffmpeg"),
        ("ERROR: [youtube] x: something nobody has seen before", "字幕を取得できません"),
    ],
)
def test_youtube_says_what_to_do(said, expected):
    for what, saving in (("字幕を取得できません", False), ("動画を取得できません", True)):
        message = str(youtube._failed(what, RuntimeError(said), saving=saving))
        assert not RAW.search(message), message
        if expected != "字幕を取得できません":
            assert expected in message
    stored = errors.stored(f"動画の情報を読めません: {said}", "字幕の取得")
    assert not RAW.search(stored), stored


@pytest.mark.parametrize(
    ("error", "expected"),
    [
        (OSError(28, "No space left on device", "/home/x/動画/a.mkv"), "空き容量"),
        (sqlite3.OperationalError("database or disk is full"), "空き容量"),
        (PermissionError(13, "Permission denied", "/root/字幕"), "権限"),
        (sqlite3.OperationalError("database is locked"), "少し待って"),
        (sqlite3.DatabaseError("database disk image is malformed"), "壊れて"),
        (MemoryError(), "メモリー"),
        (FileNotFoundError(2, "No such file or directory", "ffmpeg"), "ffmpeg をインストール"),
        (RuntimeError("ffmpeg: Invalid data found when processing input"), "変換できません"),
        (FileNotFoundError(2, "No such file or directory", "model.bin"), "入れ直して"),
        (subprocess.TimeoutExpired(["x"], 5), "中止しました"),
        (TimeoutError("timed out"), "ネットワーク"),
        (ConnectionRefusedError(111, "Connection refused"), "ネットワーク"),
        (KeyError("tracks"), "再起動"),
        (ValueError("invalid literal for int() with base 10: 'x'"), "再起動"),
        (ValueError("could not convert string to float: '字幕'"), "再起動"),
        (UnicodeDecodeError("utf-8", b"\xff", 0, 1, "invalid start byte"), "再起動"),
        (RuntimeError("CUDA failed with error unknown"), "再起動"),
        (json.JSONDecodeError("Expecting value", "", 0), "再起動"),
    ],
)
def test_system_trouble_says_what_to_do(error, expected):
    message = errors.user_message(error, "音声認識")
    assert message.startswith("音声認識に失敗しました。") and expected in message, message
    assert not RAW.search(message) and "/home" not in message and "/root" not in message


def test_our_own_sentences_pass_unchanged():
    for error in (
        ValueError("保存する文がありません"),
        AIError("claude が 60 秒以内に答えませんでした"),
        youtube.YouTubeError("字幕の取得先がありません"),
        Rejected("音声認識APIでエラー（429）。利用枠か送信頻度を確認してください。"),
        InterruptedError("キャンセルしました"),
    ):
        assert errors.user_message(error, "操作") == str(error)
    assert errors.stored("字幕の取得待ち", "字幕の取得") == "字幕の取得待ち"
    assert errors.stored("", "字幕の取得") == ""


def test_age_restricted_video_asks_for_the_tab_and_stops_retrying(store, engine, monkeypatch):
    video = "age00000001"

    def refuse(*_args, **_kwargs):
        raise youtube._failed("動画の情報を取得できません", RuntimeError(AGE)) from RuntimeError(AGE)

    engine._look = refuse
    store.touch_video(video, duration=600)
    engine.fetch(video, wait=True)
    told = engine.problem(video)
    assert "年齢確認" in told and errors.tab_part(told) and not RAW.search(told)
    assert store.video(video)["tracks"]["age"] and not engine.needs_fetch(store.video(video))
    # After a restart the memory is empty; the reason is still said.
    engine.status.clear()
    engine.report(video, 1000, 0, playing=True)
    assert errors.tab_part(engine.problem(video))


def test_passing_trouble_is_looked_at_again(store, engine, monkeypatch):
    video = "aaaaaaaaaaa"

    def offline(*_args, **_kwargs):
        raise youtube._failed("動画の情報を取得できません", RuntimeError("ERROR: timed out"))

    engine._look = offline
    store.touch_video(video, duration=600)
    engine.fetch(video, wait=True)
    told = engine.problem(video)
    # The viewer may well be watching already: capture on this PC does not need the download.
    assert (
        "ネットワーク" in told
        and errors.RETRY_NOTE in told
        and errors.tab_part(told).startswith(errors.URGENT)
    )
    assert told.startswith(engine.reason(store.video(video)))
    assert not engine.needs_fetch(store.video(video))
    store.set_video(video, checked_at=store.video(video)["checked_at"] - RETRY_AFTER)
    assert engine.needs_fetch(store.video(video))


def test_a_part_that_failed_to_be_heard_rests_then_tries_again(engine, monkeypatch):
    key = ("aaaaaaaaaaa", "asr", 0)
    engine._tries[key] = 2
    engine._gave_up[key] = time.monotonic()
    assert not engine._may_listen(key)
    engine._gave_up[key] -= RETRY_AFTER + 1
    assert engine._may_listen(key) and key not in engine._tries


def test_failures_in_any_order_leave_a_true_notice(store, engine):
    """Seeded: failures, successes, restarts and waiting, in random order."""
    import random
    from types import SimpleNamespace

    raw = [AGE, "ERROR: timed out", "ERROR: [youtube] x: Video unavailable", "ERROR: something new", "", None]
    video = "aaaaaaaaaaa"
    store.touch_video(video, duration=600)
    answer = None

    def look(*_args, **_kwargs):
        if answer is None:
            return SimpleNamespace(
                info={"duration": 600},
                manual={},
                auto={},
                has_chat=False,
                live="",
                lang="en",
                quick=False,
                spoken_track=lambda: None,
            )
        cause = RuntimeError(answer)
        raise youtube._failed("動画の情報を取得できません", cause) from cause

    engine._look = look
    for seed in range(40):
        choose = random.Random(seed)
        for step in range(30):
            operation = choose.choice(["fetch", "report", "restart", "wait", "refresh"])
            answer = choose.choice(raw)
            if operation == "fetch":
                engine.fetch(video, wait=True)
                told = engine.problem(video)
                if answer is None:
                    assert not told, (seed, step, told)
                else:
                    assert told and not RAW.search(told), (seed, step, told)
                    restricted = "年齢確認" in told
                    assert bool(store.video(video)["tracks"].get("age")) == restricted or not restricted
            elif operation == "restart":
                engine.status.clear()
                engine._problems.clear()
            elif operation == "wait":
                store.set_video(video, checked_at=max(1, store.video(video)["checked_at"] - RETRY_AFTER))
            elif operation == "refresh":
                engine.status.pop(video, None)
            else:
                engine.fetch = lambda *_a, **_k: None  # no background threads in a seeded run
                engine.report(video, 1000, 0, playing=True)
                del engine.fetch
            told = engine.problem(video)
            assert not RAW.search(told), (seed, step, operation, told)
            assert all(not RAW.search(v) for v in engine.status.get(video, {}).values())


def test_captured_sound_and_the_library_carry_the_reason(store, engine):
    video = "bbbbbbbbbbb"

    def bot(*_args, **_kwargs):
        cause = RuntimeError("ERROR: [youtube] x: Sign in to confirm you're not a bot")
        raise youtube._failed("字幕を取得できません", cause) from cause

    engine._look = bot
    store.touch_video(video)
    engine.fetch(video, wait=True)
    told = engine.problem(video)
    assert errors.tab_part(told).startswith(errors.URGENT) and errors.RETRY_NOTE in told
    reason = engine.reason(store.video(video))
    assert reason == "字幕を取得できません。YouTube が一時的に取得を断っています。"
    app = Archive(engine)
    app.enqueue(video)
    for _ in range(3):
        store.run("UPDATE archive_jobs SET next_try=0")
        assert app.step()
    job = app.active()[0]
    assert job["state"] == "failed" and job["message"].startswith(reason) and "再生すると" in job["message"]


def test_a_removed_video_is_not_left_waiting_or_offered_a_retry(store, engine):
    video = "ccccccccccc"

    def removed(*_args, **_kwargs):
        cause = RuntimeError("ERROR: [youtube] x: Video unavailable. This video has been removed")
        raise youtube._failed("字幕を取得できません", cause) from cause

    engine._look = removed
    store.touch_video(video)
    app = Archive(engine)
    app.enqueue(video)
    assert app.step()
    job = app.active()[0]
    assert job["state"] == "failed" and job["final"] and engine.is_final(video)
    told = engine.problem(video)
    # It may still play in the viewer's browser, so the way out is offered on that condition only.
    assert errors.tab_part(told).startswith(errors.IF_PLAYS) and errors.RETRY_NOTE not in told


def test_silence_is_explained_when_automatic_listening_is_off(store, engine):
    from types import SimpleNamespace

    video = "ddddddddddd"
    engine._look = lambda *_a, **_k: SimpleNamespace(
        info={"duration": 60},
        manual={},
        auto={},
        has_chat=False,
        live="",
        lang="",
        spoken_track=lambda: None,
    )
    store.update_settings({"asr": "off"})
    store.touch_video(video)
    engine.fetch(video, wait=True)
    assert engine.problem(video).startswith(errors.NO_CAPTIONS)
    engine.status.clear()  # a restart forgets what was said
    engine.report(video, 0, 0)
    assert engine.problem(video).startswith(errors.NO_CAPTIONS)


def test_output_of_a_tool_is_not_shown_for_naming_a_japanese_file(capsys):
    error = RuntimeError("ffmpeg: /home/u/Videos/ゲーム配信 [abc].mkv: Permission denied")
    told = errors.user_message(error, "動画の保存")
    assert "ffmpeg:" not in told and ".mkv" not in told and told.startswith("動画の保存に失敗しました。")
    assert "Permission denied" in capsys.readouterr().err


def test_a_refused_download_is_not_asked_for_again_at_every_next_stretch(store, monkeypatch):
    from types import SimpleNamespace

    import ytll.engine

    calls = []

    def refused(video_id, *_args):
        calls.append(video_id)
        raise youtube.YouTubeError("字幕にする音声を取得できません。YouTube が一時的に取得を断っています。")

    monkeypatch.setattr(ytll.engine, "download_audio", refused)
    engine = Engine(store, ai=AI(lambda *_: "{}"), listener=SimpleNamespace(warm=lambda *_: None), look=None)
    video = "eeeeeeeeeee"
    store.touch_video(video, duration=3600)
    store.set_video(video, checked_at=int(time.time()), tracks={"manual": []})
    store.update_settings({"asr": "ahead", "ai": "off", "speakers": "off"})
    for pos in range(0, 600_000, 30_000):  # ten minutes of playing, moving on every half minute
        engine.report(video, pos, 30_000)
        for _ in range(3):
            engine._listen_ahead()
    assert calls == [video] and errors.RETRY_NOTE in engine.problem(video)
    engine._refused[video] = (time.monotonic() - RETRY_AFTER - 1, engine._refused[video][1])
    engine._listen_ahead()
    assert calls == [video, video]
