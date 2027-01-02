"""Store exported movies in Google Drive and expire only verified, unchanged local copies."""

from __future__ import annotations

import hashlib
import json
import stat
import subprocess
import threading
from pathlib import Path

from .db import Store, now
from .errors import user_message

DESTINATION = "gdrive:yt-lang-learn/videos"
DAY = 86400


def enqueue(store: Store, video_id: str, path: Path) -> None:
    """Only a movie created by an export may enter the queue. Never scan the user's folder."""
    path = path.parent.resolve() / path.name
    info = path.lstat()
    if path.suffix.lower() not in {".mkv", ".mp4"} or not stat.S_ISREG(info.st_mode) or not info.st_size:
        raise ValueError("保存した動画ファイルを確認できません。")
    with store.transaction():
        remote = f"{DESTINATION}/{path.name}"
        # A new local export can reuse a name after its predecessor has expired.
        index = 0
        while store.row("SELECT 1 FROM drive_videos WHERE remote=?", remote):
            index += 1
            remote = f"{DESTINATION}/{path.stem} ({index}){path.suffix}"
        store.run(
            "INSERT INTO drive_videos(video_id,path,remote,size,mtime,inode) VALUES(?,?,?,?,?,?)",
            video_id,
            str(path),
            remote,
            info.st_size,
            info.st_mtime_ns,
            info.st_ino,
        )


def _rclone(*args: str, timeout: int = 120) -> str:
    try:
        result = subprocess.run(
            ["rclone", *args], timeout=timeout, stdin=subprocess.DEVNULL, capture_output=True, text=True
        )
    except FileNotFoundError as error:
        raise ValueError("このPCに rclone が見つかりません。") from error
    except subprocess.TimeoutExpired as error:
        raise ValueError("Google Drive の応答を待っています。後でもう一度試します。") from error
    if result.returncode:
        if "invalid_grant" in result.stderr:
            raise ValueError("端末で rclone config reconnect gdrive: を実行してください。")
        raise ValueError("Google Drive に接続できないか、保存先を確認できません。")
    return result.stdout


def _verify_remote(row: dict, digest: str) -> str:
    remote = json.loads(_rclone("lsjson", row["remote"], "--stat", "--hash", "--hash-type", "sha256"))
    if (
        not isinstance(remote, dict)
        or not isinstance(remote.get("Hashes"), dict)
        or not remote.get("ID")
        or remote.get("Size") != row["size"]
        or remote["Hashes"].get("sha256") != digest
        or (row["drive_id"] and remote["ID"] != row["drive_id"])
    ):
        raise ValueError("Google Drive の動画と一致しないため、PCの動画を残しました。")
    return remote["ID"]


def _unchanged(path: Path, row: dict) -> None:
    info = path.lstat()
    if not (
        stat.S_ISREG(info.st_mode)
        and info.st_size == row["size"]
        and info.st_mtime_ns == row["mtime"]
        and info.st_ino == row["inode"]
    ):
        raise ValueError("PCのファイルが変わったため、処理を止めました。")


def _due(row: dict, settings: dict) -> int:
    days = settings["video_keep_days"]
    return row["uploaded"] + days * DAY if days and row["uploaded"] else 0


def process(store: Store, row: dict) -> None:
    settings = store.settings()
    if row["removed"] or settings["video_drive"] != "on":
        return
    due = _due(row, settings)
    if row["uploaded"] and (not due or due > now()):
        return
    path = Path(row["path"])
    _unchanged(path, row)
    with path.open("rb") as stream:
        digest = hashlib.file_digest(stream, "sha256").hexdigest()
    _unchanged(path, row)
    if not row["uploaded"]:
        _rclone("copyto", str(path), row["remote"], "--checksum", "--immutable", timeout=7200)
        drive_id = _verify_remote(row, digest)
        _unchanged(path, row)
        store.run(
            "UPDATE drive_videos SET digest=?,drive_id=?,uploaded=?,error='',retry_at=0 WHERE id=?",
            digest,
            drive_id,
            now(),
            row["id"],
        )
        return

    if digest != row["digest"]:
        raise ValueError("PCの動画の内容が変わったため、削除しませんでした。")
    _verify_remote(row, digest)
    # The user may have turned off expiry or extended it during the checks.
    with store.transaction():
        settings = store.settings()
        if settings["video_drive"] != "on" or not 0 < _due(row, settings) <= now():
            return
        current = store.row("SELECT * FROM drive_videos WHERE id=?", row["id"])
        if current != row:
            return
        _unchanged(path, row)
        path.unlink()
        store.run("DELETE FROM media WHERE video_id=? AND path=?", row["video_id"], str(path))
        store.run("UPDATE drive_videos SET removed=?,error='',retry_at=0 WHERE id=?", now(), row["id"])


def status(store: Store) -> list[dict]:
    settings = store.settings()
    rows = store.rows(
        "SELECT id,path,remote,drive_id,uploaded,removed,error FROM drive_videos "
        "ORDER BY removed=0 DESC, id DESC"
    )
    for row in rows:
        row["enabled"] = settings["video_drive"] == "on"
        row["expires"] = _due(row, settings) if row["enabled"] and not row["removed"] else 0
    return rows


class Worker:
    """Resume unfinished transfers after restart. A missing or changed remote blocks expiry."""

    def __init__(self, store: Store):
        self.store = store
        self.wake = threading.Event()
        self.stop = threading.Event()
        self.thread = threading.Thread(target=self._run, name="drive-videos", daemon=True)

    def close(self):
        self.stop.set()
        self.wake.set()
        self.thread.join(timeout=5)

    def _run(self):
        while not self.stop.is_set():
            self.wake.clear()
            settings = self.store.settings()
            if settings["video_drive"] == "on":
                days = settings["video_keep_days"]
                rows = self.store.rows(
                    "SELECT * FROM drive_videos WHERE removed=0 AND retry_at<=? "
                    "AND (uploaded=0 OR (? > 0 AND uploaded<=?)) ORDER BY id",
                    now(),
                    days,
                    now() - days * DAY,
                )
                for row in rows:
                    if self.stop.is_set():
                        return
                    try:
                        process(self.store, row)
                    except (ValueError, OSError) as error:
                        self.store.run(
                            "UPDATE drive_videos SET error=?,retry_at=? WHERE id=?",
                            user_message(error, "Google Drive への保存"),
                            now() + 900,
                            row["id"],
                        )
            self.wake.wait(60)
