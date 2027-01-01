"""Everything that is kept: one SQLite file on this machine.

Watch history, subtitles, phrases and reviews live together so that one backup has it all.
"""

from __future__ import annotations

import json
import os
import re
import sqlite3
import threading
import time
import zlib
from collections import OrderedDict
from contextlib import contextmanager
from operator import itemgetter
from pathlib import Path

from . import models, quality, textindex, translations, turns
from .env import folder
from .text import Unit, base_lang, join_text

SCHEMA = """
CREATE TABLE IF NOT EXISTS videos(
  id TEXT PRIMARY KEY, title TEXT NOT NULL DEFAULT '', channel TEXT NOT NULL DEFAULT '',
  duration INTEGER NOT NULL DEFAULT 0, lang TEXT NOT NULL DEFAULT '', live TEXT NOT NULL DEFAULT '',
  source TEXT NOT NULL DEFAULT '', checked_at INTEGER NOT NULL DEFAULT 0,
  tracks TEXT NOT NULL DEFAULT '{}', added_at INTEGER NOT NULL, rev INTEGER NOT NULL DEFAULT 0);
CREATE TABLE IF NOT EXISTS recognition(
  video_id TEXT PRIMARY KEY REFERENCES videos(id) ON DELETE CASCADE,
  fixed_lang TEXT NOT NULL, automatic_lang TEXT NOT NULL, speaker_count INTEGER NOT NULL);
CREATE TABLE IF NOT EXISTS caption_versions(
  video_id TEXT NOT NULL REFERENCES videos(id) ON DELETE CASCADE, lang TEXT NOT NULL,
  source TEXT NOT NULL, checked_at INTEGER NOT NULL, captions BLOB NOT NULL,
  PRIMARY KEY(video_id,lang)) WITHOUT ROWID;
CREATE TABLE IF NOT EXISTS speech_usage(
  day TEXT NOT NULL, kind TEXT NOT NULL, samples INTEGER NOT NULL, calls INTEGER NOT NULL,
  PRIMARY KEY(day,kind)) WITHOUT ROWID;
CREATE TABLE IF NOT EXISTS translation_usage(
  video_id TEXT NOT NULL REFERENCES videos(id) ON DELETE CASCADE, job INTEGER NOT NULL,
  provider TEXT NOT NULL, batches INTEGER NOT NULL, windows TEXT NOT NULL, updated INTEGER NOT NULL,
  PRIMARY KEY(video_id,job,provider));
CREATE TABLE IF NOT EXISTS watches(
  id INTEGER PRIMARY KEY, video_id TEXT NOT NULL REFERENCES videos(id) ON DELETE CASCADE,
  started_at INTEGER NOT NULL, last_at INTEGER NOT NULL,
  first_pos INTEGER NOT NULL, last_pos INTEGER NOT NULL, watched_ms INTEGER NOT NULL DEFAULT 0);
CREATE INDEX IF NOT EXISTS watches_video ON watches(video_id, last_at);
CREATE TABLE IF NOT EXISTS units(
  video_id TEXT NOT NULL REFERENCES videos(id) ON DELETE CASCADE,
  start INTEGER NOT NULL, end INTEGER NOT NULL, text TEXT NOT NULL,
  PRIMARY KEY(video_id, start)) WITHOUT ROWID;
CREATE TABLE IF NOT EXISTS word_times(
  video_id TEXT NOT NULL REFERENCES videos(id) ON DELETE CASCADE,
  start INTEGER NOT NULL, end INTEGER NOT NULL, token TEXT NOT NULL, source TEXT NOT NULL,
  PRIMARY KEY(video_id,start,token)) WITHOUT ROWID;
CREATE TABLE IF NOT EXISTS cues(
  video_id TEXT NOT NULL REFERENCES videos(id) ON DELETE CASCADE, target TEXT NOT NULL,
  start INTEGER NOT NULL, end INTEGER NOT NULL, text TEXT NOT NULL, tr TEXT NOT NULL,
  engine TEXT NOT NULL, PRIMARY KEY(video_id, target, start)) WITHOUT ROWID;
CREATE TABLE IF NOT EXISTS translation_edits(
  video_id TEXT NOT NULL REFERENCES videos(id) ON DELETE CASCADE, target TEXT NOT NULL,
  start INTEGER NOT NULL, end INTEGER NOT NULL, text TEXT NOT NULL, tr TEXT NOT NULL,
  prior TEXT NOT NULL, provider TEXT NOT NULL, PRIMARY KEY(video_id,target,start,end,text)) WITHOUT ROWID;
CREATE TABLE IF NOT EXISTS turns(
  video_id TEXT NOT NULL REFERENCES videos(id) ON DELETE CASCADE, start INTEGER NOT NULL,
  PRIMARY KEY(video_id,start)) WITHOUT ROWID;
CREATE TABLE IF NOT EXISTS speakers(
  video_id TEXT NOT NULL REFERENCES videos(id) ON DELETE CASCADE, id INTEGER NOT NULL,
  name TEXT NOT NULL DEFAULT '', print BLOB NOT NULL, heard_ms INTEGER NOT NULL,
  PRIMARY KEY(video_id,id)) WITHOUT ROWID;
CREATE TABLE IF NOT EXISTS voices(
  video_id TEXT NOT NULL REFERENCES videos(id) ON DELETE CASCADE,
  start INTEGER NOT NULL, end INTEGER NOT NULL, speaker INTEGER NOT NULL,
  PRIMARY KEY(video_id,start,speaker)) WITHOUT ROWID;
CREATE TABLE IF NOT EXISTS voiced(
  video_id TEXT NOT NULL REFERENCES videos(id) ON DELETE CASCADE, slot INTEGER NOT NULL,
  PRIMARY KEY(video_id,slot)) WITHOUT ROWID;
CREATE TABLE IF NOT EXISTS coaching(
  video_id TEXT NOT NULL REFERENCES videos(id) ON DELETE CASCADE, start INTEGER NOT NULL,
  target TEXT NOT NULL, phrase TEXT NOT NULL, context TEXT NOT NULL, nuance TEXT NOT NULL,
  hint TEXT NOT NULL, PRIMARY KEY(video_id,start,target,phrase)) WITHOUT ROWID;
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
CREATE TABLE IF NOT EXISTS review_scenes(
  review_id INTEGER PRIMARY KEY REFERENCES reviews(id) ON DELETE CASCADE,
  video_id TEXT REFERENCES videos(id) ON DELETE SET NULL, start INTEGER NOT NULL, alternate INTEGER NOT NULL);
CREATE TABLE IF NOT EXISTS media(
 video_id TEXT PRIMARY KEY REFERENCES videos(id) ON DELETE CASCADE, path TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS archive_jobs(
  video_id TEXT PRIMARY KEY REFERENCES videos(id) ON DELETE CASCADE,
  state TEXT NOT NULL, message TEXT NOT NULL DEFAULT '',
  created INTEGER NOT NULL, next_try INTEGER NOT NULL DEFAULT 0, attempts INTEGER NOT NULL DEFAULT 0);
CREATE INDEX IF NOT EXISTS archive_waiting ON archive_jobs(state,next_try);
CREATE TABLE IF NOT EXISTS library(
  video_id TEXT PRIMARY KEY REFERENCES videos(id) ON DELETE CASCADE, saved_at INTEGER NOT NULL);
CREATE TABLE IF NOT EXISTS sessions(
  key TEXT PRIMARY KEY, watch_id INTEGER UNIQUE NOT NULL REFERENCES watches(id) ON DELETE CASCADE,
  seq INTEGER NOT NULL, spans TEXT NOT NULL DEFAULT '[]');
CREATE TABLE IF NOT EXISTS misses(
  id INTEGER PRIMARY KEY AUTOINCREMENT, video_id TEXT NOT NULL REFERENCES videos(id) ON DELETE CASCADE,
  pos INTEGER NOT NULL, at INTEGER NOT NULL, UNIQUE(video_id,pos));
CREATE TABLE IF NOT EXISTS miss_ranges(
  miss_id INTEGER PRIMARY KEY REFERENCES misses(id) ON DELETE CASCADE, end INTEGER NOT NULL);
CREATE TABLE IF NOT EXISTS resolved_misses(
  miss_id INTEGER PRIMARY KEY REFERENCES misses(id) ON DELETE CASCADE, answered INTEGER NOT NULL);
CREATE TABLE IF NOT EXISTS lesson_cards(
  key TEXT PRIMARY KEY, day INTEGER NOT NULL,
  video_id TEXT REFERENCES videos(id) ON DELETE CASCADE,
  phrase_id INTEGER REFERENCES phrases(id) ON DELETE CASCADE,
  data TEXT NOT NULL, graded INTEGER);
CREATE INDEX IF NOT EXISTS lesson_by_day ON lesson_cards(day);
CREATE INDEX IF NOT EXISTS reviews_at ON reviews(at,phrase_id);
CREATE INDEX IF NOT EXISTS phrase_review ON reviews(phrase_id,at);
CREATE INDEX IF NOT EXISTS phrases_due ON phrases(learning,due_at);
CREATE TABLE IF NOT EXISTS drive_videos(
  id INTEGER PRIMARY KEY, video_id TEXT NOT NULL REFERENCES videos(id) ON DELETE CASCADE,
  path TEXT NOT NULL, remote TEXT NOT NULL UNIQUE, size INTEGER NOT NULL, mtime INTEGER NOT NULL,
  inode INTEGER NOT NULL, digest TEXT NOT NULL DEFAULT '', drive_id TEXT NOT NULL DEFAULT '',
  uploaded INTEGER NOT NULL DEFAULT 0, removed INTEGER NOT NULL DEFAULT 0,
  error TEXT NOT NULL DEFAULT '', retry_at INTEGER NOT NULL DEFAULT 0);
CREATE INDEX IF NOT EXISTS drive_by_video ON drive_videos(video_id,uploaded);
CREATE TABLE IF NOT EXISTS settings(key TEXT PRIMARY KEY, value TEXT NOT NULL);
"""

DEFAULTS = {
    "native": "ja",  # your language
    "learning": "en",  # what a video in your own language is translated into
    "ai": "local",  # local English → Japanese, or an explicitly chosen agent
    "daily": 3,
    "takeout": "on",  # pause or resume only imported caption requests
    "ai_ahead_min": 5,  # how far ahead of playback subtitles are corrected and translated
    "asr": "ahead",  # ahead | off: prioritize the playhead, then finish missing captions
    "asr_model": "auto",  # auto | tiny | base | small
    "asr_ahead_min": 5,
    "capture_provider": "local",  # preselection only, never starts a capture
    "level": "中級",
    "ai_quality": "high",  # fast | high | best: which model an agent uses
    "speakers": "on",  # tell voices apart on this machine
    "theme": "auto",  # auto | light | dark, for the pages and the extension
    "history_skip": "",  # languages of videos that leave no viewing history, such as "ja,und"
    "subtitle_dir": "",
    "video_dir": "",
    "video_drive": "off",
    "video_keep_days": 0,  # zero keeps the local video indefinitely
    "git_dir": "",  # folder of the repository that receives the notes; empty while it is not used
    "git_mode": "git",  # existing folders used Git before plain file export was available
    "git_auto": "on",
    "git_history": "off",  # viewing history is private: only on request
    "hermes_to": "telegram",  # where `hermes send` delivers phrases
    "hermes_host": "",  # SSH name of the machine whose Hermes sends them; empty for this one
}
CHOICES = {
    "ai": {"local", "muse", "auto", "claude", "codex", "hermes", "off"},
    "asr": {"ahead", "off"},
    "capture_provider": {"local", "openai"},
    "takeout": {"on", "off"},
    "asr_model": {"auto", "tiny", "base", "small"},
    "ai_quality": set(quality.LEVELS),
    "speakers": {"on", "off"},
    "theme": {"auto", "light", "dark"},
    "video_drive": {"on", "off"},
    "git_mode": {"git", "local"},
    "git_auto": {"on", "off"},
    "git_history": {"on", "off"},
}
OPTIONAL = {"history_skip": 200, "git_dir": 400, "subtitle_dir": 4096, "video_dir": 4096, "hermes_host": 100}
HOST = re.compile(r"(?:[a-z0-9_][\w.-]*@)?[a-z0-9][\w.-]*", re.ASCII | re.IGNORECASE)  # never an ssh option
UNKNOWN = "und"  # the language of a video nobody could tell

ELLIPSIS = re.compile(r"…+|\.{3,}|。{3,}")


def _complete_text(cue, raw, lang):
    """Restore words lost to an automatic abbreviation, never change human punctuation."""
    start, end, text, tr, engine = cue
    if not raw or raw[0][0] != start or engine in ("youtube", "edited"):
        return cue
    original = [row[2] for row in raw]
    if any(ELLIPSIS.search(line) for line in original):
        return cue
    # A trailing mark at the end of a live chunk is not part of the audio.
    # Keep corrections unless they shorten or omit the actual transcript.
    complete = join_text(original, lang)
    plain = ELLIPSIS.sub("", text).strip()
    if (
        not plain
        or ELLIPSIS.search(text.rstrip("….。"))
        or len(plain) < len(complete)
        and complete.casefold().startswith(plain.casefold())
    ):
        plain = complete
    return start, end, plain, re.sub(r"(?:…+|\.{3,}|。{3,})$", "", tr).strip() or tr, engine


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
        self._db.create_function("ytll_lang", 1, base_lang, deterministic=True)
        self._db.create_function("ytll_fold", 1, textindex.fold, deterministic=True)
        self._db.create_function("ytll_rank", 1, quality.rank, deterministic=True)
        self._db.create_function("ytll_file", 1, lambda path: bool(path and Path(path).is_file()))
        self._db.execute("PRAGMA busy_timeout=10000")
        self._db.execute("PRAGMA journal_mode=WAL")
        # Keep committed watch and review records durable even during a power loss.
        self._db.execute("PRAGMA synchronous=FULL")
        self._db.execute("PRAGMA temp_store=MEMORY")
        self._db.execute("PRAGMA cache_size=-32000")
        self._db.execute("PRAGMA foreign_keys=ON")
        self._db.executescript(SCHEMA)
        self.indexed = textindex.install(self._db)
        self._memo: OrderedDict = OrderedDict()
        if self.row("PRAGMA user_version")["user_version"] < 1:
            turns.tidy(self)
            self._db.execute("PRAGMA user_version=1")
        # An early installation required a mode without a default. Keep its queued work intact.
        self._legacy_job_mode = any(
            col["name"] == "mode" for col in self.rows("PRAGMA table_info(archive_jobs)")
        )

    def queue_captions(self, video_id: str, when: int, *, imported: bool = False) -> bool:
        """Schedule one video. A Takeout re-import must not start already saved transcripts again."""
        with self.transaction():
            if imported and self.row("SELECT 1 FROM units WHERE video_id=? LIMIT 1", video_id):
                return False
            state = "queued" if imported else "waiting"
            if self._legacy_job_mode:
                self.run(
                    "INSERT INTO archive_jobs(video_id,state,created,mode) VALUES(?,?,?,'captions') "
                    "ON CONFLICT(video_id) DO NOTHING",
                    video_id,
                    state,
                    when,
                )
            else:
                self.run(
                    "INSERT INTO archive_jobs(video_id,state,created) VALUES(?,?,?) "
                    "ON CONFLICT(video_id) DO NOTHING",
                    video_id,
                    state,
                    when,
                )
            return bool(self.row("SELECT changes() AS n")["n"])

    def close(self) -> None:
        with self._lock:
            self._db.close()

    def rows(self, sql: str, *args) -> list[dict]:
        with self._lock:
            return [dict(row) for row in self._db.execute(sql, args)]

    def tuples(self, sql: str, *args) -> list[tuple]:
        """Like rows, for long results where building dicts would take most of the time."""
        with self._lock:
            cursor = self._db.cursor()
            cursor.row_factory = None
            return cursor.execute(sql, args).fetchall()

    def memo(self, key: tuple, make):
        """What `make` returned for this key last time. Put the video's `rev` in the key.

        Everyone gets the same object: do not change it. Eight long transcripts fit in about 40 MB.
        """
        with self._lock:
            if key in self._memo:
                self._memo.move_to_end(key)
                return self._memo[key]
        value = make()
        with self._lock:
            self._memo[key] = value
            while len(self._memo) > 8:
                self._memo.popitem(last=False)
        return value

    def remove_video(self, video_id: str) -> None:
        with self._lock:
            self.run("DELETE FROM videos WHERE id=?", video_id)
            for key in list(self._memo):
                if key[1] == video_id:
                    del self._memo[key]

    def row(self, sql: str, *args) -> dict | None:
        found = self.rows(sql, *args)
        return found[0] if found else None

    def run(self, sql: str, *args) -> int:
        with self._lock:
            return self._db.execute(sql, args).lastrowid or 0

    @contextmanager
    def transaction(self):
        """Serialize related reads and writes with other threads and CLI processes."""
        with self._lock:
            if self._db.in_transaction:
                yield
                return
            self._db.execute("BEGIN IMMEDIATE")
            try:
                yield
                self._db.execute("COMMIT")
            except BaseException:
                self._db.execute("ROLLBACK")
                raise

    def many(self, statements: list[tuple]) -> None:
        with self.transaction():
            for sql, *args in statements:
                self._db.execute(sql, args)

    def backup_to(self, target: Path) -> None:
        with self._lock, sqlite3.connect(target) as copy:
            self._db.backup(copy)
        copy.close()

    # ---- settings --------------------------------------------------------------------

    def settings(self) -> dict:
        saved = {r["key"]: json.loads(r["value"]) for r in self.rows("SELECT * FROM settings")}
        current = DEFAULTS | {k: v for k, v in saved.items() if k in DEFAULTS}
        return current | models.defaults(current | saved)

    def update_settings(self, values: dict) -> dict:
        with self.transaction():
            before = self.settings()
            values = dict(values)
            models.validate(values, before)
            self._update(values)
            saved = self.settings()
            if any(saved[k] != before[k] for k in ("native", "learning", "ai")):
                self.run("UPDATE videos SET rev=rev+1")
            return saved

    def _update(self, values: dict) -> None:
        for key, value in values.items():
            if key in models.FIELDS:
                pass  # The model and effort are checked together before any writes.
            elif key not in DEFAULTS:
                continue
            elif key == "video_keep_days":
                if type(value) is not int or not 0 <= value <= 3650:
                    raise ValueError("動画を残す日数は0〜3650の整数で指定してください。")
            elif isinstance(DEFAULTS[key], int):
                try:
                    value = max(1, min(10 if key == "daily" else 60, int(value)))
                except (TypeError, ValueError, OverflowError) as error:
                    raise ValueError(f"{key} は整数で指定してください") from error
            elif key in OPTIONAL:
                if not isinstance(value, str) or len(value) > OPTIONAL[key]:
                    raise ValueError(f"{key} の値が正しくありません")
                value = value.strip()
                if key in ("subtitle_dir", "video_dir") and value:
                    label = "字幕" if key == "subtitle_dir" else "動画"
                    if not value.startswith(("/", "~/")) or any(ord(c) < 32 for c in value):
                        raise ValueError(
                            f"{label}の保存先は ~/ か / から始まるフォルダーで指定してください。"
                        )
                    path = Path(value).expanduser()
                    try:
                        path.mkdir(parents=True, exist_ok=True)
                        if not os.access(path, os.W_OK | os.X_OK):
                            raise PermissionError
                    except OSError as error:
                        raise ValueError(
                            f"{label}の保存先に書き込めません。場所と権限を確認してください。"
                        ) from error
                    value = str(path)
                if key == "history_skip":
                    codes = sorted({base_lang(code.strip()) for code in value.split(",") if code.strip()})
                    if any(code != "*" and not re.fullmatch("[a-z]{2,3}", code) for code in codes):
                        raise ValueError("言語の指定を確認してください")
                    value = ",".join(codes)
                if key == "hermes_host" and value and not HOST.fullmatch(value):
                    raise ValueError("Hermes が動く PC は nixos や user@nixos の形で指定してください")
            elif not isinstance(value, str) or not value.strip() or len(value) > 40:
                raise ValueError(f"{key} の値が正しくありません")
            if key in CHOICES and value not in CHOICES[key]:
                raise ValueError(f"{key} に {value} は選べません")
            self.run("INSERT OR REPLACE INTO settings VALUES(?,?)", key, json.dumps(value))

    # ---- videos and history ----------------------------------------------------------

    def keeps_history(self, video: dict | None) -> bool:
        """Viewings are not recorded for languages the user left out. An unknown one is, for now."""
        skipped = self.settings()["history_skip"]
        # A leading * means only the selected languages are allowed, including after
        # "clear all" followed by a single check. Unidentified videos wait for detection.
        if skipped.startswith("*"):
            return bool(video and base_lang(video["lang"]) in skipped.split(","))
        if not skipped or not video:
            return True
        lang = base_lang(video["lang"]) or (UNKNOWN if video["checked_at"] else "")
        return lang not in skipped.split(",")

    def drop_unwanted_views(self, video_id: str) -> None:
        """The language is usually known a few seconds after playback began, so clear those seconds.

        Older viewings and imported ones stay: leaving a language out only concerns what comes next.
        """
        if not self.keeps_history(self.video(video_id)):
            self.run(
                "DELETE FROM watches WHERE video_id=? AND started_at>? AND id NOT IN"
                " (SELECT watch_id FROM sessions WHERE key LIKE 'takeout:%')",
                video_id,
                now() - 600,
            )
            self.run("DELETE FROM archive_jobs WHERE video_id=?", video_id)

    def video(self, video_id: str) -> dict | None:
        found = self.row(
            "SELECT v.*, coalesce(r.fixed_lang,'') AS fixed_lang, coalesce(r.speaker_count,0) AS speaker_count,"
            " CASE WHEN r.fixed_lang<>'' THEN r.automatic_lang ELSE v.lang END AS automatic_lang"
            " FROM videos v LEFT JOIN recognition r ON r.video_id=v.id WHERE v.id=?",
            video_id,
        )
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

    def remember_media(self, video_id: str, path: Path) -> None:
        self.run("INSERT OR REPLACE INTO media VALUES(?,?)", video_id, str(path.resolve()))
        self.save_video(video_id)

    def media(self, video_id: str) -> Path | None:
        row = self.row("SELECT path FROM media WHERE video_id=?", video_id)
        if row:
            path = Path(row["path"])
            if path.is_file() and path.suffix.lower() in (".mkv", ".mp4", ".m4a", ".webm", ".opus", ".ogg"):
                return path
        return None

    def save_video(self, video_id: str) -> None:
        """A prepared video belongs to the library without inventing a viewing."""
        self.run("INSERT OR IGNORE INTO library VALUES(?,?)", video_id, now())

    def session(
        self,
        video_id: str,
        key: str,
        seq: int,
        started: int,
        at: int,
        first_pos: int,
        pos: int,
        watched: int,
        spans: list,
    ) -> bool:
        """An extension tab sends cumulative snapshots, so a lost response is safe to retry."""
        with self.transaction():
            old = self.row(
                "SELECT s.*, w.video_id FROM sessions s JOIN watches w ON s.watch_id=w.id WHERE s.key=?", key
            )
            if old:
                if old["video_id"] != video_id:
                    raise ValueError("動画と視聴記録が一致しません")
                if old["seq"] >= seq:
                    return False
                self.run(
                    "UPDATE watches SET last_at=?, last_pos=?, watched_ms=MAX(watched_ms,?) WHERE id=?",
                    at,
                    pos,
                    watched,
                    old["watch_id"],
                )
                self.run("UPDATE sessions SET seq=?,spans=? WHERE key=?", seq, json.dumps(spans), key)
            else:
                watch_id = self.run(
                    "INSERT INTO watches(video_id,started_at,last_at,first_pos,last_pos,watched_ms) VALUES(?,?,?,?,?,?)",
                    video_id,
                    started,
                    at,
                    first_pos,
                    pos,
                    watched,
                )
                self.run("INSERT INTO sessions VALUES(?,?,?,?)", key, watch_id, seq, json.dumps(spans))
            return True

    def library_summary(self):
        stats = self.row("""
            WITH selected AS (
                SELECT video_id FROM watches UNION SELECT video_id FROM library
            )
            SELECT COUNT(*) AS videos,
                   (SELECT COUNT(DISTINCT video_id) FROM watches) AS watched,
                   (SELECT COALESCE(SUM(watched_ms),0) FROM watches) AS spent,
                   (SELECT COUNT(*) FROM misses m WHERE NOT EXISTS
                       (SELECT 1 FROM resolved_misses r WHERE r.miss_id=m.id)) AS pending,
                   (SELECT COUNT(*) FROM phrases WHERE learning=1) AS learning
            FROM selected
        """)
        return stats

    def history(
        self,
        query: str = "",
        limit: int = 200,
        offset: int = 0,
        *,
        scope="all",
        order="recent",
        storage="all",
        missed=False,
    ) -> list[dict]:
        settings = self.settings()
        pc = "(media.path IS NOT NULL AND ytll_file(media.path))"
        drive = "EXISTS(SELECT 1 FROM drive_videos d WHERE d.video_id=v.id AND d.uploaded>0)"
        saved = f"({pc} OR {drive})"
        files = {"all": "1", "pc": pc, "drive": drive, "saved": saved, "none": f"NOT {saved}"}
        misses = """EXISTS(SELECT 1 FROM misses m WHERE m.video_id=v.id
                       AND NOT EXISTS (SELECT 1 FROM resolved_misses x WHERE x.miss_id=m.id))"""
        # As for the resume button, the closing 3% counts as the end.
        state = """CASE WHEN w.video_id IS NULL THEN 'new'
                    WHEN v.duration>0 AND w.furthest>=v.duration*970 THEN 'finished'
                    ELSE 'halfway' END"""
        filters = {
            "all": "1",
            "halfway": f"({state})='halfway'",
            "finished": f"({state})='finished'",
            "new": "w.video_id IS NULL",
            # Accept the previous API's combined scopes as well.
            "watched": "w.video_id IS NOT NULL",
            "saved": saved,
            "missed": misses,
        }
        ordering = {
            "recent": "last_at DESC, id",
            "long": "watched_ms DESC,last_at DESC,id",
            "title": "title COLLATE NOCASE, id",
            "frequent": "times DESC,last_at DESC,id",
        }
        if scope not in filters or order not in ordering or storage not in files:
            raise ValueError("履歴の表示条件を確認してください")
        folded = textindex.fold(query)
        if "'" in folded:
            query = folded
        like = "%" + folded.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_") + "%"
        with self._lock:  # the table of hits belongs to this one search
            textindex.recount(self)
            said = textindex.condition(self, query)
            result = self.rows(
                f"""
                WITH watched AS (
                    SELECT video_id, COUNT(*) AS times, SUM(watched_ms) AS watched_ms,
                           MAX(last_at) AS last_at, MIN(started_at) AS first_at, MAX(last_pos) AS furthest
                    FROM watches GROUP BY video_id
                ), selected AS (
                    SELECT v.id,v.title,v.channel,v.duration,v.lang,v.source,v.live,
                           CASE WHEN ytll_lang(v.lang)=ytll_lang(?5) THEN ?6 ELSE ?5 END AS target,
                           v.rev, media.path AS media_path, COALESCE(w.times,0) AS times,
                           COALESCE(w.watched_ms,0) AS watched_ms,COALESCE(w.last_at,l.saved_at) AS last_at,
                           w.first_at,{state} AS viewing,COUNT(*) OVER() AS matches
                    FROM videos v LEFT JOIN watched w ON w.video_id=v.id
                    LEFT JOIN library l ON l.video_id=v.id LEFT JOIN media ON media.video_id=v.id
                    WHERE (w.video_id IS NOT NULL OR l.video_id IS NOT NULL) AND ({filters[scope]})
                      AND ({files[storage]}) AND ({misses if missed else "1"})
                      AND (?2='' OR ytll_fold(v.title) LIKE ?1 ESCAPE '\\' OR ytll_fold(v.channel) LIKE ?1 ESCAPE '\\'
                        OR {said}
                        OR EXISTS(SELECT 1 FROM phrases p WHERE p.video_id=v.id AND (ytll_fold(p.text) LIKE ?1 ESCAPE '\\' OR ytll_fold(p.tr) LIKE ?1 ESCAPE '\\')))
                    ORDER BY {ordering[order]} LIMIT ?3 OFFSET ?4
                )
                SELECT s.*,
                     COALESCE((SELECT fixed_lang FROM recognition WHERE video_id=s.id),'') AS fixed_lang,
                     COALESCE((SELECT speaker_count FROM recognition WHERE video_id=s.id),0) AS speaker_count,
                     (SELECT drive_id FROM drive_videos d WHERE d.video_id=s.id AND d.uploaded>0
                       ORDER BY d.uploaded DESC,d.id DESC LIMIT 1) AS drive_id,
                     COALESCE((SELECT last_pos FROM watches WHERE video_id=s.id ORDER BY last_at DESC,id DESC LIMIT 1),0) AS last_pos,
                     COALESCE(i.units,0) AS units,
                     COALESCE(json_extract(i.translated,'$."'||s.target||'"'),0) AS translated,
                     (SELECT COUNT(*) FROM misses m WHERE m.video_id=s.id AND NOT EXISTS
                             (SELECT 1 FROM resolved_misses r WHERE r.miss_id=m.id)) AS pending,
                     (SELECT COUNT(*) FROM phrases WHERE video_id=s.id AND learning=1) AS phrases,
                     EXISTS(SELECT 1 FROM translation_usage WHERE video_id=s.id) AS has_usage,
                     (SELECT state FROM archive_jobs WHERE video_id=s.id) AS job
                FROM selected s LEFT JOIN video_index i ON i.video_id=s.id ORDER BY {ordering[order]}
            """,
                like,
                query,
                limit,
                offset,
                settings["native"],
                settings["learning"],
            )
        for video in result:
            path = video.pop("media_path")
            video["downloaded"] = bool(path and Path(path).is_file())
            video["audio_only"] = video["downloaded"] and Path(path).suffix.lower() not in (".mkv", ".mp4")
        return result

    # ---- subtitles -------------------------------------------------------------------

    def save_phrase(
        self, video_id: str | None, start: int, end: int, text: str, tr: str,
        context: str = "", note: str = "", origin: str = "user", learning: bool = True, lang: str = "",
    ) -> int | None:  # fmt: skip
        """Returns None when it was already there."""
        text = " ".join(text.split())[:500]
        if not text:
            raise ValueError("保存する文がありません")
        with self.transaction():
            lang = (self.video(video_id) or {}).get("lang", "") if video_id else lang
            found = self.row(
                "SELECT id, learning FROM phrases WHERE video_id IS ? AND start=? AND text=?",
                video_id,
                start,
                text,
            )
            if found:
                if learning and not found["learning"]:
                    self.run("UPDATE phrases SET learning=1, due_at=? WHERE id=?", now(), found["id"])
                    return found["id"]
                return None
            return self.run(
                "INSERT INTO phrases(video_id,start,end,lang,text,tr,context,note,origin,learning,created_at,due_at)"
                " VALUES(?,?,?,?,?,?,?,?,?,?,?,?)",
                video_id, start, end, lang, text, tr.strip()[:500], context[:1000], note[:500], origin,
                int(learning), now(), now(),
            )  # fmt: skip

    def phrase_page(self, scope: str, query: str, offset: int) -> dict:
        """Return one screen plus filter counts. A user's notes and original context are searchable."""
        limit = 20
        query = query.strip()
        if len(query) > 160:
            raise ValueError("検索は160文字以内です")
        at = now()
        source = " FROM phrases p LEFT JOIN videos v ON p.video_id=v.id"
        args = []
        if query:
            source += (
                " WHERE instr(ytll_fold(p.text||char(10)||p.tr||char(10)||p.note||char(10)||p.context"
                "||char(10)||ifnull(v.title,'')),?)>0"
            )
            args.append(textindex.fold(query))
        counts = self.row(
            "SELECT COUNT(*) AS total, COUNT(*) FILTER (WHERE learning) AS learning,"
            " COUNT(*) FILTER (WHERE learning AND due_at<=?) AS due,"
            " COUNT(*) FILTER (WHERE NOT learning) AS waiting" + source,
            at,
            *args,
        )
        if not scope:
            scope = "learning" if counts["learning"] or not counts["waiting"] else "waiting"
        filters = {
            "learning": "p.learning=1",
            "waiting": "p.learning=0",
            "due": "p.learning=1 AND p.due_at<=?",
            "total": "1=1",
        }
        if scope not in filters:
            raise ValueError("フレーズの分類を選んでください")
        if scope == "due":
            args.append(at)
        offset = max(0, min(offset, (counts[scope] - 1) // limit * limit))
        order = "p.due_at,p.id" if scope == "due" else "p.created_at DESC,p.id DESC"
        items = self.rows(
            "SELECT p.id,p.video_id,p.start,p.end,p.lang,p.text,p.tr,p.context,p.note,p.learning,p.due_at,"
            "p.reps,p.lapses,v.title,ytll_file((SELECT path FROM media WHERE video_id=p.video_id)) AS offline"
            + source
            + (" AND " if query else " WHERE ")
            + filters[scope]
            + " ORDER BY "
            + order
            + " LIMIT ? OFFSET ?",
            *args,
            limit,
            offset,
        )
        return {"counts": counts, "scope": scope, "items": items, "offset": offset, "size": limit, "now": at}

    def add_units(self, video_id: str, units: list[Unit]) -> None:
        with self.transaction():
            self._db.executemany(
                "INSERT OR REPLACE INTO units VALUES(?,?,?,?)",
                [(video_id, u.start, u.end, u.text) for u in units],
            )
            translations.reapply(self, video_id, [u.start for u in units])
            self.bump(video_id)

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

    def add_cues(self, video_id: str, target: str, cues: list[tuple[Unit, str]], engine: str) -> None:
        with self.transaction():
            # Replacing several short units with one longer subtitle retires the covered
            # cues. Otherwise search, review and the overlay would show both versions.
            self._db.executemany(
                "DELETE FROM cues WHERE video_id=? AND target=? AND start>? AND start<?",
                [(video_id, target, cue.start, cue.end) for cue, _ in cues],
            )
            self._db.executemany(
                "INSERT OR REPLACE INTO cues VALUES(?,?,?,?,?,?,?)",
                [(video_id, target, cue.start, cue.end, cue.text, tr, engine) for cue, tr in cues],
            )
            translations.reapply(self, video_id, [cue.start for cue, _ in cues], target)
            self.bump(video_id)

    def cues(self, video_id: str, target: str, start: int = 0, end: int = 1 << 60) -> list[dict]:
        """The whole transcript: finished cues, and plain units where none has been made yet."""
        names = ("start", "end", "text", "tr", "engine")
        done = self.tuples(
            "SELECT start,end,text,tr,engine FROM cues WHERE video_id=? AND target=? AND start>=? AND start<? ORDER BY start",
            video_id,
            target,
            start,
            end,
        )
        units = self.tuples(
            "SELECT start,end,text FROM units WHERE video_id=? AND start>=? AND start<? ORDER BY start",
            video_id,
            start,
            end,
        )
        merged: list[tuple] = []
        index, count = 0, len(done)
        lang = None
        for pos, unit in enumerate(units):
            while index < count and done[index][1] <= unit[0]:
                merged.append(done[index])
                index += 1
            if index < count and done[index][0] <= unit[0]:
                if done[index][0] == unit[0] and ELLIPSIS.search(done[index][2]):
                    after = pos + 1
                    while after < len(units) and units[after][0] < done[index][1]:
                        after += 1
                    if lang is None:
                        lang = (self.video(video_id) or {}).get("lang", "")
                    done[index] = _complete_text(done[index], units[pos:after], lang)
                continue
            merged.append((*unit, "", ""))
        merged.extend(done[index:])
        merged.sort(key=itemgetter(0))
        return [dict(zip(names, line, strict=True)) for line in merged]

    def pending_units(self, video_id: str, target: str, start: int, end: int, below: int = 0) -> list[Unit]:
        """Units in a time range that no finished cue covers, or only one ranked `below` this quality."""
        return [
            Unit(r["start"], r["end"], r["text"])
            for r in self.rows(
                "SELECT start,end,text FROM units u WHERE video_id=?1 AND start>=?3 AND start<?4"
                " AND COALESCE((SELECT CASE WHEN ytll_rank(c.engine)<?5 THEN 0 ELSE c.end END FROM cues c"
                "   WHERE c.video_id=?1 AND c.target=?2"
                "   AND c.start<=u.start ORDER BY c.start DESC LIMIT 1),0)<=u.start ORDER BY start",
                video_id,
                target,
                start,
                end,
                below,
            )
        ]

    # Exactly the data replaced by drop_subtitles. A failed download or a
    # change of mind must not cost the user the transcript they had before.
    _caption_columns = {
        "units": "start,end,text",
        "word_times": "start,end,token,source",
        "cues": "target,start,end,text,tr,engine",
        "heard": "slot",
        "coaching": "start,target,phrase,context,nuance,hint",
        "turns": "start",
    }

    def switch_captions(self, video: dict, lang: str) -> bool:
        """Swap archive transcripts atomically. Return True if one needs to be fetched."""
        vid = video["id"]
        with self.transaction():
            if video["source"] or self.row("SELECT 1 FROM units WHERE video_id=? LIMIT 1", vid):
                data = {
                    table: self.tuples(f"SELECT {columns} FROM {table} WHERE video_id=?", vid)
                    for table, columns in self._caption_columns.items()
                }
                self.run(
                    "INSERT OR REPLACE INTO caption_versions VALUES(?,?,?,?,?)",
                    vid,
                    video["lang"],
                    video["source"],
                    video["checked_at"],
                    zlib.compress(json.dumps(data, ensure_ascii=False).encode(), 1),
                )
            self.drop_subtitles(vid)
            self.set_video(vid, lang=lang)
            previous = self.row("SELECT * FROM caption_versions WHERE video_id=? AND lang=?", vid, lang)
            if not previous:
                return True
            data = json.loads(zlib.decompress(previous["captions"]))
            for table, columns in self._caption_columns.items():
                marks = ",?" * len(columns.split(","))
                self._db.executemany(
                    f"INSERT INTO {table}(video_id,{columns}) VALUES(?{marks})",
                    ((vid, *row) for row in data[table]),
                )
            self.set_video(vid, source=previous["source"], checked_at=previous["checked_at"])
            self.run("DELETE FROM caption_versions WHERE video_id=? AND lang=?", vid, lang)
            return False

    def drop_subtitles(self, video_id: str) -> None:
        self.many(
            [
                *((f"DELETE FROM {table} WHERE video_id=?", video_id) for table in self._caption_columns),
                ("UPDATE videos SET source='', checked_at=0, rev=rev+1 WHERE id=?", video_id),
            ]
        )

    def heard(self, video_id: str) -> set[int]:
        return {r["slot"] for r in self.rows("SELECT slot FROM heard WHERE video_id=?", video_id)}

    def mark_heard(self, video_id: str, slot: int) -> None:
        self.run("INSERT OR IGNORE INTO heard VALUES(?,?)", video_id, slot)
