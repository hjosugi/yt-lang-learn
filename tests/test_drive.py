import hashlib
import json
import os
from contextlib import closing

import pytest

from ytll import drive
from ytll.db import Store

VID = "abcde123456"


@pytest.fixture()
def movie(tmp_path, monkeypatch):
    monkeypatch.setenv("YTLL_HOME", str(tmp_path / "db"))
    movie = tmp_path / "見本 [abcde123456].mkv"
    movie.write_bytes(b"local video")
    monkeypatch.setattr(drive, "now", lambda: 100)
    remote = {
        "ID": "movie1",
        "Size": 11,
        "Hashes": {"sha256": hashlib.sha256(movie.read_bytes()).hexdigest()},
    }
    commands = []

    def rclone(*args, **kwargs):
        commands.append(args)
        if args[0] == "copyto":
            assert args[1] == str(movie)
            assert args[2] == f"gdrive:yt-lang-learn/videos/{movie.name}"
            assert "--immutable" in args
            return ""
        assert args[0] == "lsjson"
        return json.dumps(remote)

    monkeypatch.setattr(drive, "_rclone", rclone)
    with closing(Store()) as store:
        store.touch_video(VID)
        store.remember_media(VID, movie)
        store.update_settings({"video_keep_days": 7, "video_drive": "on"})
        drive.enqueue(store, VID, movie)
        yield store, movie, commands, remote


def record(store):
    return store.row("SELECT * FROM drive_videos ORDER BY id DESC LIMIT 1")


def test_expiry_counts_from_verification_and_only_removes_this_movie(movie, monkeypatch):
    store, path, commands, _ = movie
    subs = path.with_suffix(".srt")
    subs.write_text("字幕")
    drive.process(store, record(store))
    assert [c[0] for c in commands] == ["copyto", "lsjson"]
    deadline = 100 + drive.DAY * 7
    assert drive.status(store)[0]["expires"] == deadline
    monkeypatch.setattr(drive, "now", lambda: deadline - 1)
    drive.process(store, record(store))
    assert path.exists() and len(commands) == 2
    monkeypatch.setattr(drive, "now", lambda: deadline)
    drive.process(store, record(store))
    assert commands[-1][0] == "lsjson" and len(commands) == 3
    assert not path.exists() and store.media(VID) is None and subs.read_text() == "字幕"
    assert store.video(VID) and not store.row("SELECT * FROM media")
    assert record(store)["removed"] == deadline
    path.write_bytes(b"later version")
    drive.enqueue(store, VID, path)
    assert record(store)["remote"].endswith(" (1).mkv")


@pytest.mark.parametrize("failure", ["missing", "id", "size", "offline", "modified", "symlink", "hash"])
def test_cannot_expire_unconfirmed_or_changed_files(movie, monkeypatch, failure):
    store, path, _, remote = movie
    drive.process(store, record(store))
    monkeypatch.setattr(drive, "now", lambda: 100 + drive.DAY * 10)
    if failure == "missing":
        remote.pop("Hashes")
    elif failure == "id":
        remote["ID"] = "changed"
    elif failure == "size":
        remote["Size"] += 1
    elif failure == "offline":

        def unavailable(*args, **kwargs):
            raise ValueError("offline")

        monkeypatch.setattr(drive, "_rclone", unavailable)
    elif failure == "modified":
        old = path.stat()
        path.write_bytes(b"edited file")
        os.utime(path, ns=(old.st_atime_ns, old.st_mtime_ns))
    elif failure == "symlink":
        other = path.rename(path.with_suffix(".other"))
        path.symlink_to(other)
    else:
        remote["Hashes"]["sha256"] = "wrong"
    with pytest.raises(ValueError):
        drive.process(store, record(store))
    assert path.exists() and store.media(VID) == path and not record(store)["removed"]


def test_failed_upload_does_not_start_timer(movie):
    store, path, _, remote = movie
    remote["Hashes"] = {}
    with pytest.raises(ValueError):
        drive.process(store, record(store))
    assert path.is_file() and record(store)["uploaded"] == 0
    assert not drive.status(store)[0]["expires"]


def test_pausing_or_extending_retention_during_verification_protects_local_copy(movie, monkeypatch):
    store, path, commands, _ = movie
    drive.process(store, record(store))
    monkeypatch.setattr(drive, "now", lambda: 100 + drive.DAY * 8)
    for change in [{"video_drive": "off"}, {"video_drive": "on", "video_keep_days": 0}]:
        store.update_settings(change)
        drive.process(store, record(store))
        assert path.exists() and len(commands) == 2 and not drive.status(store)[0]["expires"]
    store.update_settings({"video_keep_days": 7})

    def extend(*args):
        store.update_settings({"video_keep_days": 30})

    monkeypatch.setattr(drive, "_verify_remote", extend)
    drive.process(store, record(store))
    assert path.exists() and not record(store)["removed"]


def test_replaced_video_reference_and_study_records_survive(movie, monkeypatch):
    store, path, _, _ = movie
    drive.process(store, record(store))
    other = path.with_suffix(".mp4")
    other.write_bytes(b"replacement")
    store.remember_media(VID, other)
    monkeypatch.setattr(drive, "now", lambda: 100 + drive.DAY * 8)
    drive.process(store, record(store))
    assert store.media(VID) == other and other.exists()
    path.with_suffix(".srt").write_text("字幕")
    with pytest.raises(ValueError):
        drive.enqueue(store, VID, path.with_suffix(".srt"))


def test_worker_resumes_after_restart_and_keeps_history_link(movie, monkeypatch):
    import time

    store, path, commands, _ = movie

    def run_until(done):
        worker = drive.Worker(store)
        worker.thread.start()
        try:
            for _ in range(200):
                if done(record(store)):
                    return
                time.sleep(0.01)
            pytest.fail("Drive worker did not finish")
        finally:
            worker.close()

    save = drive._rclone

    def offline(*args, **kwargs):
        raise ValueError("Google Drive に接続できません。")

    monkeypatch.setattr(drive, "_rclone", offline)
    run_until(lambda row: row["error"] == "Google Drive に接続できません。")
    assert record(store)["retry_at"] == 1000 and path.is_file()
    monkeypatch.setattr(drive, "_rclone", save)
    monkeypatch.setattr(drive, "now", lambda: 1000)
    run_until(lambda row: row["uploaded"])
    assert not record(store)["error"] and record(store)["uploaded"] == 1000
    monkeypatch.setattr(drive, "now", lambda: 1000 + 7 * drive.DAY)
    run_until(lambda row: row["removed"])
    assert not path.exists() and [c[0] for c in commands] == ["copyto", "lsjson", "lsjson"]
    saved = store.history(scope="saved")
    assert len(saved) == 1 and saved[0]["drive_id"] == "movie1" and not saved[0]["downloaded"]
