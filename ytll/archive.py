"""Durable catch-up queue for captions. Only an explicit export can keep a media file."""

from __future__ import annotations

import re
import threading
import time

from . import localmt
from .db import now
from .engine import Viewing
from .errors import stored, tab_notice, user_message
from .youtube import tab_restriction

LIVE = ("is_live", "is_upcoming", "post_live")


class Archive:
    """Resume missed reports and local transcription after a browser or server restart."""

    def __init__(self, engine):
        self.engine = engine
        self.store = engine.store
        self.wake = threading.Event()
        self._commands = threading.Lock()
        self.next_import = 0.0
        self.thread = threading.Thread(target=self._loop, daemon=True, name="ytll-captions")

    def recover(self):
        # A tab may close or the server may exit after saving a watch but before scheduling
        # its captions. Keep a history-only Takeout import opt-in.
        with self.store.transaction():
            self.store.run("UPDATE archive_jobs SET state='waiting' WHERE state='running'")
            pending = self.store.rows(
                "SELECT w.video_id, MAX(w.last_at) AS at FROM watches w JOIN sessions s ON s.watch_id=w.id "
                "WHERE s.key LIKE 'tab:%' AND NOT EXISTS (SELECT 1 FROM archive_jobs a WHERE a.video_id=w.video_id) "
                "GROUP BY w.video_id"
            )
            for item in pending:
                self.store.queue_captions(item["video_id"], item["at"])

    def start(self):
        self.recover()
        self.thread.start()

    def enqueue(self, video_id: str):
        fetching = self.engine.fetching(video_id)
        with self.store.transaction():
            video = self.store.video(video_id)
            if not video:
                return
            existing = self.store.row("SELECT state FROM archive_jobs WHERE video_id=?", video_id)
            if existing:
                if existing["state"] != "queued" and not (
                    existing["state"] == "done" and (self.engine.needs_fetch(video) or fetching)
                ):
                    return
                self.store.run(
                    "UPDATE archive_jobs SET state='waiting',next_try=0,attempts=0,created=? WHERE video_id=?",
                    now(),
                    video_id,
                )
            else:
                self.store.queue_captions(video_id, now())
        self.wake.set()

    def retry(self, video_id):
        with self.store.transaction():
            self.store.queue_captions(video_id, now())
            self.store.run(
                "UPDATE archive_jobs SET state='waiting',message='',attempts=0,next_try=0 WHERE video_id=? "
                "AND state IN ('failed','cancelled','dismissed','queued','done')",
                video_id,
            )
        self.engine.retry(video_id)
        self.wake.set()

    def cancel(self, video_id, *, dismiss=False):
        # Keep a row so another playback report or recover() cannot requeue it.
        with self._commands:
            with self.store.transaction():
                job = self.store.row("SELECT state FROM archive_jobs WHERE video_id=?", video_id)
                allowed = ("failed", "cancelled") if dismiss else ("waiting", "running")
                if not job or job["state"] not in allowed:
                    raise ValueError("作成状況が変わりました。一覧を更新してください。")
                self.store.run(
                    "UPDATE archive_jobs SET state=?,message='' WHERE video_id=?",
                    "dismissed" if dismiss else "cancelled",
                    video_id,
                )
            if not dismiss:
                self.engine.cancel_backfill(video_id)
        self.wake.set()

    def _finish(self, vid, *, audio=False):
        with self._commands:
            if self.store.row("SELECT 1 FROM archive_jobs WHERE video_id=? AND state='running'", vid):
                self.engine.finish_text(vid, audio=audio)

    def describe(self, job, video):
        if not job or job["state"] != "failed" or not video:
            return job
        if self.engine.is_final(video["id"]):
            return job | {"final": True}  # pressing retry would only fail again
        # Older jobs retained only the generic ASR failure. Offer the same
        # playback route without using a title to suppress future downloads.
        known = tab_restriction(video)
        legacy = video["source"] in ("", "live") and re.search(
            r"(?:\[|【|\()\s*(?:members?[- ]only|メンバー限定|メン限)\s*(?:\]|】|\))", video["title"], re.I
        )
        if not (known or legacy) or self.store.media(video["id"]):
            return job
        info = self.store.row(
            "SELECT count(*) AS n, max(start) AS last FROM units WHERE video_id=?", video["id"]
        )
        notice = f"字幕は{info['n']}区間保存済みです。" if info["n"] else ""
        return job | {
            "tab_only": True,
            "last_caption": info["last"],
            "message": notice + tab_notice(known or "members_only"),
        }

    def active(self):
        waiting = self.store.row("SELECT COUNT(*) AS n FROM archive_jobs WHERE state='queued'")["n"]
        pending = []
        if waiting:
            paused = self.store.settings()["takeout"] == "off"
            pending.append(
                {
                    "mode": "takeout",
                    "state": "paused" if paused else "waiting",
                    "title": "以前の履歴の字幕",
                    "message": f"未着手 {waiting}本。視聴中の動画を優先します。",
                }
            )
        jobs = self.store.rows(
            "SELECT a.video_id, 'captions' AS mode,a.state,a.message,a.created AS at,v.title FROM archive_jobs a "
            "JOIN videos v ON a.video_id=v.id WHERE a.state NOT IN ('queued','done','dismissed') "
            "ORDER BY a.state='cancelled', a.state='running' DESC, a.created DESC LIMIT 100"
        )
        jobs = [job | {"message": stored(job["message"], "字幕の取得")} for job in jobs]
        return pending + [
            self.describe(job, self.store.video(job["video_id"])) if job["state"] == "failed" else job
            for job in jobs
        ]

    def _loop(self):
        while not self.engine.stop.is_set():
            try:
                if self.step():
                    continue
            except Exception as error:
                print(f"ytll captions: {error}", flush=True)
            self.wake.wait(5)
            self.wake.clear()

    def _state(self, job, state, message="", delay=0, failed=False):
        self.store.run(
            "UPDATE archive_jobs SET state=?,message=?,next_try=?,attempts=attempts+? WHERE video_id=? "
            "AND state IN ('waiting','running','queued')",
            state,
            message,
            now() + delay,
            int(failed),
            job["video_id"],
        )

    def step(self):
        job = self.store.row(
            "SELECT * FROM archive_jobs WHERE state='waiting' AND next_try<=? ORDER BY next_try,created LIMIT 1",
            now(),
        )
        if not job and time.monotonic() >= self.next_import:
            # Keep interactive work ahead of imports, and bound downloads even with a huge Takeout file.
            # An upcoming or currently live broadcast must not stall the whole backlog.
            with self.store.transaction():
                if self.store.settings()["takeout"] == "off":
                    return False
                pending = self.store.row(
                    "SELECT COUNT(*) AS n FROM archive_jobs a JOIN videos v ON v.id=a.video_id "
                    "WHERE a.state IN ('waiting','running') AND v.live NOT IN ('is_live','is_upcoming','post_live')"
                )
                if pending["n"] >= 2:
                    return False
                job = self.store.row(
                    "SELECT * FROM archive_jobs WHERE state='queued' ORDER BY created DESC LIMIT 1"
                )
                if job:
                    self.next_import = time.monotonic() + 15
                    self._state(job, "running", "字幕を確認中")
        if not job:
            return False
        vid = job["video_id"]
        video = self.store.video(vid)
        if not video:
            return True
        try:
            self._state(job, "running", "字幕を確認中")
            if not self.store.row("SELECT 1 FROM archive_jobs WHERE video_id=? AND state='running'", vid):
                return True
            if self.engine.needs_fetch(video) and not self.engine.fetching(vid):
                self.engine.fetch(vid, wait=True)
            if self.engine.fetching(vid):
                self._state(job, "waiting", "字幕の取得待ち", 5)
                return True
            video = self.store.video(vid)
            if not video:
                return True
            if (reason := tab_restriction(video)) and not self.store.media(vid):
                self._state(job, "failed", tab_notice(reason))
                return True
            if not video["source"] and not video["tracks"] and (reason := self.engine.reason(video)):
                if self.engine.is_final(vid):
                    self._state(job, "failed", reason, failed=True)
                    return True
                raise RuntimeError(reason)
            if video["live"] in LIVE:
                self._state(job, "waiting", "配信終了後に再確認します", 300)
                return True
            settings = self.store.settings()
            target = self.engine.target(video)
            if not video["source"] and not video["duration"]:
                self.store.set_video(vid, checked_at=0)
                raise RuntimeError("動画情報を取得できませんでした。公開状態を確認してください。")
            if settings["asr"] == "ahead" and (
                not video["source"] or video["source"].startswith(("asr", "live"))
            ):
                slot = self.engine.next_slot(video, Viewing(local_audio=True), settings)
                if slot is not None:
                    if self.engine.asr_failed(vid, slot):
                        self._state(
                            job, "failed", "音声認識を完了できませんでした。字幕の取得を再試行できます。"
                        )
                        return True
                    self._finish(vid, audio=True)
                    self._state(
                        job, "waiting", self.engine.status.get(vid, {}).get("asr", "音声認識を準備中"), 10
                    )
                    return True
            if settings["ai"] == "local" and localmt.supports(video["lang"], target):
                if self.store.pending_units(vid, target, 0, 1 << 60):
                    self._finish(vid)
                    self._state(
                        job,
                        "waiting",
                        self.engine.status.get(vid, {}).get("ai", "英日字幕をこのPCで準備中"),
                        10,
                    )
                    return True
            self._state(job, "done")
        except Exception as error:
            retry = job["attempts"] < 2
            message = user_message(error, "字幕の取得")
            message += (
                "1分ほどで自動的にもう一度試します。" if retry else "この動画を再生すると、もう一度試します。"
            )
            self._state(job, "waiting" if retry else "failed", message, 60 if retry else 0, True)
        return True
