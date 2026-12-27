"""Everything that is kept: one SQLite file on this machine.

Watch history, subtitles, phrases and reviews live together so that one backup has it all.
"""

from __future__ import annotations

import json
import os
import sqlite3
import threading
import time
from pathlib import Path

from .env import folder
from .text import Unit

SCHEMA = """
CREATE TABLE IF NOT EXISTS videos(
  id TEXT PRIMARY KEY, title TEXT NOT NULL DEFAULT '', channel TEXT NOT NULL DEFAULT '',
  duration INTEGER NOT NULL DEFAULT 0, lang TEXT NOT NULL DEFAULT '', live TEXT NOT NULL DEFAULT '',
  source TEXT NOT NULL DEFAULT '', checked_at INTEGER NOT NULL DEFAULT 0,
  tracks TEXT NOT NULL DEFAULT '{}', added_at INTEGER NOT NULL, rev INTEGER NOT NULL DEFAULT 0);
CREATE TABLE IF NOT EXISTS watches(
  id INTEGER PRIMARY KEY, video_id TEXT NOT NULL REFERENCES videos(id) ON DELETE CASCADE,
  started_at INTEGER NOT NULL, last_at INTEGER NOT NULL,
  first_pos INTEGER NOT NULL, last_pos INTEGER NOT NULL, watched_ms INTEGER NOT NULL DEFAULT 0);
CREATE INDEX IF NOT EXISTS watches_video ON watches(video_id, last_at);
CREATE TABLE IF NOT EXISTS units(
  video_id TEXT NOT NULL REFERENCES videos(id) ON DELETE CASCADE,
  start INTEGER NOT NULL, end INTEGER NOT NULL, text TEXT NOT NULL,
  PRIMARY KEY(video_id, start)) WITHOUT ROWID;
CREATE TABLE IF NOT EXISTS cues(
  video_id TEXT NOT NULL REFERENCES videos(id) ON DELETE CASCADE, target TEXT NOT NULL,
  start INTEGER NOT NULL, end INTEGER NOT NULL, text TEXT NOT NULL, tr TEXT NOT NULL,
  engine TEXT NOT NULL, PRIMARY KEY(video_id, target, start)) WITHOUT ROWID;
CREATE TABLE IF NOT EXISTS heard(
  video_id TEXT NOT NULL REFERENCES videos(id) ON DELETE CASCADE, slot INTEGER NOT NULL,
  PRIMARY KEY(video_id, slot)) WITHOUT ROWID;
CREATE TABLE IF NOT EXISTS phrases(
  id INTEGER PRIMARY KEY, video_id TEXT REFERENCES videos(id) ON DELETE SET NULL,
  start INTEGER NOT NULL DEFAULT 0, end INTEGER NOT NULL DEFAULT 0, lang TEXT NOT NULL DEFAULT '',
  text TEXT NOT NULL, tr TEXT NOT NULL DEFAULT '', context TEXT NOT NULL DEFAULT '',
  note TEXT NOT NULL DEFAULT '', origin TEXT NOT NULL DEFAULT 'user',
  learning INTEGER NOT NULL DEFAULT 1, created_at INTEGER NOT NULL,
  due_at INTEGER NOT NULL, interval_days REAL NOT NULL DEFAULT 0, ease REAL NOT NULL DEFAULT 2.5,
  reps INTEGER NOT NULL DEFAULT 0, lapses INTEGER NOT NULL DEFAULT 0);
CREATE UNIQUE INDEX IF NOT EXISTS phrases_once ON phrases(video_id, start, text);
CREATE TABLE IF NOT EXISTS reviews(
  id INTEGER PRIMARY KEY, phrase_id INTEGER NOT NULL REFERENCES phrases(id) ON DELETE CASCADE,
  at INTEGER NOT NULL, grade INTEGER NOT NULL, interval_days REAL NOT NULL);
CREATE TABLE IF NOT EXISTS settings(key TEXT PRIMARY KEY, value TEXT NOT NULL);
"""

DEFAULTS = {
    "native": "ja",  # your language
    "learning": "en",  # what a video in your own language is translated into
    "ai": "auto",  # auto | claude | codex | hermes | off
    "ai_ahead_min": 5,  # how far ahead of playback subtitles are corrected and translated
    "asr": "ahead",  # ahead | off: listen to videos that have no subtitles
    "asr_model": "auto",  # auto | tiny | base | small
    "asr_ahead_min": 5,
    "level": "中級",
}
CHOICES = {
    "ai": {"auto", "claude", "codex", "hermes", "off"},
    "asr": {"ahead", "off"},
    "asr_model": {"auto", "tiny", "base", "small"},
}

NEW_WATCH_AFTER = 30 * 60  # seconds without a report before the same video counts as a new viewing


def data_dir() -> Path:
    base = os.environ.get("XDG_DATA_HOME") or Path.home() / ".local" / "share"
    return folder("YTLL_HOME", Path(base) / "yt-lang-learn")


def now() -> int:
    return int(time.time())


class Store:
    """One connection shared by all threads; every call holds the lock for its whole duration."""

    def __init__(self, path: Path | str | None = None) -> None:
        if path is None:
            data_dir().mkdir(parents=True, exist_ok=True)
            path = data_dir() / "ytll.db"
        self.path = path
        self._lock = threading.RLock()
        self._db = sqlite3.connect(path, check_same_thread=False, isolation_level=None)
        self._db.row_factory = sqlite3.Row
        self._db.execute("PRAGMA journal_mode=WAL")
        self._db.execute("PRAGMA foreign_keys=ON")
        self._db.executescript(SCHEMA)

    def close(self) -> None:
        with self._lock:
            self._db.close()

    def rows(self, sql: str, *args) -> list[dict]:
        with self._lock:
            return [dict(row) for row in self._db.execute(sql, args)]

    def row(self, sql: str, *args) -> dict | None:
        found = self.rows(sql, *args)
        return found[0] if found else None

    def run(self, sql: str, *args) -> int:
        with self._lock:
            return self._db.execute(sql, args).lastrowid or 0

    def many(self, statements: list[tuple]) -> None:
        """Several statements that must all happen or none."""
        with self._lock:
            self._db.execute("BEGIN IMMEDIATE")
            try:
                for sql, *args in statements:
                    self._db.execute(sql, args)
            except BaseException:
                self._db.execute("ROLLBACK")
                raise
            self._db.execute("COMMIT")

    def backup_to(self, target: Path) -> None:
        with self._lock, sqlite3.connect(target) as copy:
            self._db.backup(copy)
        copy.close()

    # ---- settings --------------------------------------------------------------------

    def settings(self) -> dict:
        saved = {r["key"]: json.loads(r["value"]) for r in self.rows("SELECT * FROM settings")}
        return DEFAULTS | {k: v for k, v in saved.items() if k in DEFAULTS}

    def update_settings(self, values: dict) -> dict:
        for key, value in values.items():
            if key not in DEFAULTS:
                continue
            if isinstance(DEFAULTS[key], int):
                value = max(1, min(60, int(value)))
            elif not isinstance(value, str) or not value.strip() or len(value) > 40:
                raise ValueError(f"{key} の値が正しくありません")
            if key in CHOICES and value not in CHOICES[key]:
                raise ValueError(f"{key} に {value} は選べません")
            self.run("INSERT OR REPLACE INTO settings VALUES(?,?)", key, json.dumps(value))
        return self.settings()

    # ---- videos and history ----------------------------------------------------------

    def video(self, video_id: str) -> dict | None:
        found = self.row("SELECT * FROM videos WHERE id=?", video_id)
        if found:
            found["tracks"] = json.loads(found["tracks"])
        return found

    def touch_video(self, video_id: str, title: str = "", channel: str = "", duration: int = 0) -> dict:
        self.run("INSERT OR IGNORE INTO videos(id, added_at) VALUES(?,?)", video_id, now())
        self.run(
            "UPDATE videos SET title=CASE WHEN ?1<>'' THEN ?1 ELSE title END,"
            " channel=CASE WHEN ?2<>'' THEN ?2 ELSE channel END,"
            " duration=CASE WHEN ?3>0 THEN ?3 ELSE duration END WHERE id=?4",
            title,
            channel,
            duration,
            video_id,
        )
        return self.video(video_id)

    def set_video(self, video_id: str, **values) -> None:
        allowed = {"title", "channel", "duration", "lang", "live", "source", "checked_at", "tracks"}
        assert set(values) <= allowed
        if "tracks" in values:
            values["tracks"] = json.dumps(values["tracks"])
        names = ", ".join(f"{name}=?" for name in values)
        self.run(f"UPDATE videos SET {names}, rev=rev+1 WHERE id=?", *values.values(), video_id)

    def bump(self, video_id: str) -> None:
        self.run("UPDATE videos SET rev=rev+1 WHERE id=?", video_id)

    def record_watch(self, video_id: str, pos: int, watched: int) -> None:
        """Extend the current viewing, or start a new one after a long break."""
        last = self.row(
            "SELECT id, last_at FROM watches WHERE video_id=? ORDER BY last_at DESC LIMIT 1", video_id
        )
        if last and now() - last["last_at"] < NEW_WATCH_AFTER:
            self.run(
                "UPDATE watches SET last_at=?, last_pos=?, watched_ms=watched_ms+? WHERE id=?",
                now(),
                pos,
                watched,
                last["id"],
            )
        else:
            self.run(
                "INSERT INTO watches(video_id,started_at,last_at,first_pos,last_pos,watched_ms)"
                " VALUES(?,?,?,?,?,?)",
                video_id,
                now(),
                now(),
                pos,
                pos,
                watched,
            )

    def history(self, query: str = "", limit: int = 200, offset: int = 0) -> list[dict]:
        like = "%" + query.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_") + "%"
        return self.rows(
            "SELECT v.id, v.title, v.channel, v.duration, v.lang, v.source, v.live,"
            " COUNT(w.id) AS times, COALESCE(SUM(w.watched_ms),0) AS watched_ms,"
            " MAX(w.last_at) AS last_at, MIN(w.started_at) AS first_at,"
            " (SELECT last_pos FROM watches x WHERE x.video_id=v.id ORDER BY last_at DESC LIMIT 1) AS last_pos,"
            " (SELECT COUNT(*) FROM units u WHERE u.video_id=v.id) AS units,"
            " (SELECT COUNT(*) FROM phrases p WHERE p.video_id=v.id AND p.learning=1) AS phrases"
            " FROM videos v JOIN watches w ON w.video_id=v.id"
            " WHERE v.title LIKE ?1 ESCAPE '\\' OR v.channel LIKE ?1 ESCAPE '\\'"
            "   OR EXISTS(SELECT 1 FROM units u WHERE u.video_id=v.id AND ?2<>'' AND u.text LIKE ?1 ESCAPE '\\')"
            " GROUP BY v.id ORDER BY last_at DESC LIMIT ?3 OFFSET ?4",
            like,
            query,
            limit,
            offset,
        )

    # ---- subtitles -------------------------------------------------------------------

    def add_units(self, video_id: str, units: list[Unit]) -> None:
        self.many(
            [
                ("INSERT OR REPLACE INTO units VALUES(?,?,?,?)", video_id, u.start, u.end, u.text)
                for u in units
            ]
            + [("UPDATE videos SET rev=rev+1 WHERE id=?", video_id)]
        )

    def units(self, video_id: str, start: int = 0, end: int = 1 << 60) -> list[Unit]:
        return [
            Unit(r["start"], r["end"], r["text"])
            for r in self.rows(
                "SELECT start,end,text FROM units WHERE video_id=? AND start>=? AND start<? ORDER BY start",
                video_id,
                start,
                end,
            )
        ]

    def has_units(self, video_id: str, start: int, end: int) -> bool:
        """Whether anything is already written down for a stretch of the video."""
        found = self.row(
            "SELECT 1 FROM units WHERE video_id=? AND start<? AND end>? LIMIT 1", video_id, end, start
        )
        return found is not None

    def add_cues(self, video_id: str, target: str, cues: list[tuple[Unit, str]], engine: str) -> None:
        self.many(
            [
                (
                    "INSERT OR REPLACE INTO cues VALUES(?,?,?,?,?,?,?)",
                    video_id,
                    target,
                    cue.start,
                    cue.end,
                    cue.text,
                    tr,
                    engine,
                )
                for cue, tr in cues
            ]
            + [("UPDATE videos SET rev=rev+1 WHERE id=?", video_id)]
        )

    def cues(self, video_id: str, target: str) -> list[dict]:
        """The whole transcript: finished cues, and plain units where none has been made yet."""
        done = self.rows(
            "SELECT start,end,text,tr,engine FROM cues WHERE video_id=? AND target=? ORDER BY start",
            video_id,
            target,
        )
        merged: list[dict] = []
        index = 0
        for unit in self.units(video_id):
            while index < len(done) and done[index]["end"] <= unit.start:
                merged.append(done[index])
                index += 1
            if index < len(done) and done[index]["start"] <= unit.start:
                continue
            merged.append({"start": unit.start, "end": unit.end, "text": unit.text, "tr": "", "engine": ""})
        merged.extend(done[index:])
        return sorted(merged, key=lambda cue: cue["start"])

    def pending_units(self, video_id: str, target: str, start: int, end: int) -> list[Unit]:
        """Units in a time range that no finished cue covers."""
        return [
            Unit(r["start"], r["end"], r["text"])
            for r in self.rows(
                "SELECT start,end,text FROM units u WHERE video_id=?1 AND start>=?3 AND start<?4"
                " AND NOT EXISTS(SELECT 1 FROM cues c WHERE c.video_id=?1 AND c.target=?2"
                "   AND c.start<=u.start AND c.end>u.start) ORDER BY start",
                video_id,
                target,
                start,
                end,
            )
        ]

    def drop_subtitles(self, video_id: str) -> None:
        self.many(
            [
                ("DELETE FROM units WHERE video_id=?", video_id),
                ("DELETE FROM cues WHERE video_id=?", video_id),
                ("DELETE FROM heard WHERE video_id=?", video_id),
                ("UPDATE videos SET source='', checked_at=0, rev=rev+1 WHERE id=?", video_id),
            ]
        )

    def heard(self, video_id: str) -> set[int]:
        return {r["slot"] for r in self.rows("SELECT slot FROM heard WHERE video_id=?", video_id)}

    def mark_heard(self, video_id: str, slot: int) -> None:
        self.run("INSERT OR IGNORE INTO heard VALUES(?,?)", video_id, slot)
