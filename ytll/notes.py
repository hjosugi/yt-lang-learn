"""Keep what was learned as text files in a git repository.

One tab separated file per kind, one line per item, always in the same order. So a commit shows
exactly what was added, GitHub draws the file as a table, and Anki or a spreadsheet can open it.
Phrases are shared: what another machine added, changed or deleted is taken over before writing.
"""

from __future__ import annotations

import csv
import io
import json
import os
import platform
import re
import subprocess
import threading
import time
from datetime import datetime
from pathlib import Path

from .db import Store, now
from .youtube import VIDEO_ID

PHRASES = ("text", "translation", "note", "context", "lang", "video", "start", "end", "learning", "added")
EVERY = 10 * 60  # seconds between two automatic records
MARK = "git_synced"  # settings row: the commit whose phrases are already in the database


class NotesError(ValueError):
    pass


def git(folder: Path, *args: str, check: bool = True, timeout: int = 60) -> str:
    """Never waits for a password: there is nobody to type it."""
    env = os.environ | {
        "GIT_TERMINAL_PROMPT": "0",
        "GIT_SSH_COMMAND": os.environ.get("GIT_SSH_COMMAND") or "ssh -o BatchMode=yes",
    }
    try:
        done = subprocess.run(
            ["git", "-C", str(folder), *args],
            capture_output=True,
            text=True,
            timeout=timeout,
            env=env,
            stdin=subprocess.DEVNULL,
        )
    except subprocess.TimeoutExpired as error:
        raise NotesError(f"git {args[0]} が {timeout} 秒以内に終わりませんでした") from error
    except OSError as error:
        raise NotesError(f"git を起動できません: {error}") from error
    if check and done.returncode:
        raise NotesError(f"git {args[0]}: {(done.stderr or done.stdout).strip()[-300:]}")
    return done.stdout.strip() if done.returncode == 0 else ""


def folder_of(settings: dict) -> Path | None:
    raw = settings["git_dir"]
    if not raw:
        return None
    folder = Path(raw).expanduser()
    if not folder.is_absolute():
        raise NotesError("記録先は ~/ か / から始まるフォルダーで指定してください")
    return folder


def prepare(folder: Path) -> None:
    """Use an existing repository, or make one in a new or empty folder. Never adopt other files."""
    if folder.exists() and not folder.is_dir():
        raise NotesError("記録先がフォルダーではありません")
    if folder.is_dir() and git(folder, "rev-parse", "--is-inside-work-tree", check=False) == "true":
        return
    if folder.is_dir() and any(folder.iterdir()):
        raise NotesError("空のフォルダーか、git のリポジトリを指定してください")
    folder.mkdir(parents=True, exist_ok=True)
    git(folder, "init", "-b", "main")


# ---- the files ----------------------------------------------------------------------------------


def _table(head: tuple, rows) -> str:
    out = io.StringIO()
    table = csv.writer(out, delimiter="\t", lineterminator="\n")
    table.writerow(head)
    for row in rows:
        table.writerow([" ".join(str(value).split()) for value in row])
    return out.getvalue()


def _day(seconds: int) -> str:
    return datetime.fromtimestamp(seconds).astimezone().isoformat(timespec="seconds")


def place() -> str:
    """Records of one machine have a folder of their own, so that two machines never undo each other."""
    return re.sub(r"[^a-z0-9-]+", "-", platform.node().split(".")[0].lower()).strip("-")[:40] or "pc"


def phrase_table(store: Store) -> str:
    return _table(
        PHRASES,
        (
            [p["text"], p["tr"], p["note"], p["context"], p["lang"], p["video_id"] or "", p["start"], p["end"],
             p["learning"], _day(p["created_at"])]
            for p in store.rows("SELECT * FROM phrases ORDER BY created_at,text,start")
        ),
    )  # fmt: skip


def files(store: Store, history: bool = False) -> dict[str, str]:
    own = place()
    made = {
        "phrases.tsv": phrase_table(store),
        f"{own}/reviews.tsv": _table(
            ("at", "grade", "text"),
            (
                [_day(r["at"]), r["grade"], r["text"]]
                for r in store.rows(
                    "SELECT r.at,r.grade,p.text FROM reviews r JOIN phrases p ON p.id=r.phrase_id ORDER BY r.at,r.id"
                )
            ),
        ),
        f"{own}/translations.tsv": _table(
            ("video", "start", "language", "text", "translation"),
            (
                [t["video_id"], t["start"], t["target"], t["text"], t["tr"]]
                for t in store.rows("SELECT * FROM translation_edits ORDER BY video_id,target,start")
            ),
        ),
    }
    if history:
        made[f"{own}/history.tsv"] = _table(
            ("started", "minutes", "title", "channel", "url"),
            (
                [_day(w["started_at"]), round(w["watched_ms"] / 60_000), w["title"], w["channel"],
                 f"https://youtu.be/{w['video_id']}"]
                for w in store.rows(
                    "SELECT w.*,v.title,v.channel FROM watches w JOIN videos v ON v.id=w.video_id"
                    " ORDER BY w.started_at,w.id"
                )
            ),
        )  # fmt: skip
    return made


def _read(text: str) -> dict[tuple, dict]:
    rows = csv.DictReader(io.StringIO(text), delimiter="\t")
    if not set(PHRASES) <= set(rows.fieldnames or ()):
        return {}
    return {
        (row["video"], row["start"], row["text"]): row
        for row in rows
        if None not in row.values() and row["text"]
    }


def _number(value: str, most: int = 1 << 48) -> int:
    return min(int(value), most) if value.isascii() and value.isdigit() else 0


def merge(store: Store, theirs_text: str, base_text: str) -> dict[str, int]:
    """Bring in what another machine changed since `base`, the state both had in common.

    A phrase changed in both places keeps the wording of this machine.
    """
    counts = {"added": 0, "changed": 0, "removed": 0}
    theirs, base = _read(theirs_text), _read(base_text)
    if not theirs and base:
        return counts  # an emptied or unreadable file is not a wish to delete everything
    with store.transaction():
        ours = _read(phrase_table(store))
        ids = {
            (row["video_id"] or "", str(row["start"]), " ".join(row["text"].split())): row["id"]
            for row in store.rows("SELECT id,video_id,start,text FROM phrases")
        }
        fields = ("translation", "note", "learning")
        for key, row in theirs.items():
            mine, old = ours.get(key), base.get(key)
            if mine:
                if old and row != old and all(mine[f] == old[f] for f in fields):
                    store.run(
                        "UPDATE phrases SET tr=?,note=?,learning=? WHERE id=?",
                        row["translation"][:500],
                        row["note"][:500],
                        int(row["learning"] != "0"),
                        ids[key],
                    )
                    counts["changed"] += 1
                continue
            if old:
                continue  # it was deleted here
            video = row["video"] if VIDEO_ID.fullmatch(row["video"]) else None
            try:
                at = min(now(), int(datetime.fromisoformat(row["added"]).timestamp()))
            except ValueError:
                at = now()
            if video:
                store.touch_video(video)
            store.run(
                "INSERT OR IGNORE INTO phrases"
                "(video_id,start,end,lang,text,tr,context,note,origin,learning,created_at,due_at)"
                " VALUES(?,?,?,?,?,?,?,?,'git',?,?,?)",
                video,
                _number(row["start"]),
                _number(row["end"]),
                row["lang"][:20],
                row["text"][:500],
                row["translation"][:500],
                row["context"][:1000],
                row["note"][:500],
                int(row["learning"] != "0"),
                at,
                now(),
            )
            counts["added"] += 1
        for key, old in base.items():
            if key not in theirs and ours.get(key) and all(ours[key][f] == old[f] for f in fields):
                store.run("DELETE FROM phrases WHERE id=?", ids[key])
                counts["removed"] += 1
    return counts


# ---- bringing both together ---------------------------------------------------------------------

_busy = threading.Lock()


def _catch_up(folder: Path, there: str) -> None:
    """Put our unpublished commits on top of what others published."""
    if git(folder, "rev-list", "--count", f"HEAD..{there}", check=False) == "0":
        return
    if git(folder, "status", "--porcelain", "--untracked-files=no"):
        raise NotesError(f"{folder} に未コミットの変更があります。コミットしてから、もう一度試してください")
    if not git(folder, "rev-parse", "--verify", "--quiet", "HEAD", check=False):
        git(folder, "merge", "--quiet", "--ff-only", there)  # a new repository without any commit
        return
    touched = git(folder, "diff", "--name-only", "--relative", f"{there}...HEAD").split("\n")
    every = git(folder, "diff", "--name-only", f"{there}...HEAD").split("\n")
    names = {"phrases.tsv", *(f"{place()}/{n}.tsv" for n in ("reviews", "translations", "history"))}
    # Our own files are written again right after this, so either side of a conflict will do there.
    ours = len(touched) == len(every) and set(touched) <= names
    try:
        git(folder, "rebase", "--quiet", *(("-X", "theirs") if ours else ()), there)
    except NotesError as error:
        git(folder, "rebase", "--abort", check=False)
        raise NotesError(
            f"リモートの変更と合わせられませんでした。{folder} で git pull を実行してください ({error})"
        ) from error


def sync(store: Store) -> dict:
    """Take in, write, commit, and push when the repository has a remote."""
    settings = store.settings()
    folder = folder_of(settings)
    if folder is None:
        raise NotesError("設定の「Git」で、記録先のフォルダーを指定してください")
    if not _busy.acquire(blocking=False):
        raise NotesError("記録しているところです。少し待ってください")
    try:
        prepare(folder)
        remote = git(folder, "remote", check=False).split("\n")[0]
        branch = git(folder, "symbolic-ref", "--short", "HEAD", check=False)
        if not branch:
            raise NotesError("リポジトリでブランチを選んでから、もう一度試してください")
        path = folder / "phrases.tsv"
        theirs = path.read_text(encoding="utf-8") if path.is_file() else ""
        there = f"{remote}/{branch}"
        shared = False
        if remote:
            git(folder, "fetch", "--quiet", remote)
            shared = bool(git(folder, "rev-parse", "--verify", "--quiet", there, check=False))
            if shared:
                theirs = git(folder, "show", f"{there}:./phrases.tsv", check=False) or theirs
                _catch_up(folder, there)
        seen = store.row("SELECT value FROM settings WHERE key=?", MARK)
        known = json.loads(seen["value"]) if seen else ""
        if known and shared:
            # Commits that never left this machine are not something the other one has seen.
            known = git(folder, "merge-base", known, there, check=False)
        base = git(folder, "show", f"{known}:./phrases.tsv", check=False) if known else ""
        taken = merge(store, theirs, base)
        made = files(store, settings["git_history"] == "on")
        for name, text in made.items():
            path = folder / name
            path.parent.mkdir(exist_ok=True)
            if not path.is_file() or path.read_text(encoding="utf-8") != text:
                path.write_text(text, encoding="utf-8")
        names = list(made)
        git(folder, "add", "--", *names)
        committed = bool(git(folder, "diff", "--cached", "--name-only", "--", *names))
        if committed:
            count = made["phrases.tsv"].count("\n") - 1
            # Only our own files, whatever else is staged in a repository shared with other notes.
            git(folder, "commit", "--quiet", "-m", f"学習記録を更新 (フレーズ {count}件)", "--", *names)
        if remote:
            ahead = git(folder, "rev-list", "--count", f"{there}..HEAD") if shared else "1"
            if ahead != "0":
                git(folder, "push", "--quiet", "--set-upstream", remote, branch, timeout=120)
        head = git(folder, "rev-parse", "HEAD", check=False)
        store.run("INSERT OR REPLACE INTO settings VALUES(?,?)", MARK, json.dumps(head))
        return state(store) | {"committed": committed, "taken": taken}
    finally:
        _busy.release()


def state(store: Store) -> dict:
    """What the settings page shows."""
    folder = folder_of(store.settings())
    if folder is None or git(folder, "rev-parse", "--is-inside-work-tree", check=False) != "true":
        return {"ready": False, "folder": str(folder or "")}
    remote = git(folder, "remote", check=False).split("\n")[0]
    last = git(folder, "log", "-1", "--format=%h%x09%ct", "--", ".", check=False).split("\t")
    return {
        "ready": True,
        "folder": str(folder),
        "remote": bool(remote),
        "commit": last[0],
        "at": int(last[1]) if len(last) == 2 else 0,
    }


class Recorder:
    """Records on its own while the server runs. A failure is kept for the settings page."""

    def __init__(self, store: Store, every: int = EVERY) -> None:
        self.store, self.every = store, every
        self.error = ""
        self._stop = threading.Event()
        self._thread = threading.Thread(target=self._loop, daemon=True, name="ytll-notes")

    def start(self) -> None:
        self._thread.start()

    def _loop(self) -> None:
        while not self._stop.wait(self.every):
            settings = self.store.settings()
            if settings["git_dir"] and settings["git_auto"] == "on":
                try:
                    sync(self.store)
                    self.error = ""
                except Exception as error:
                    self.error = str(error)
                    print(f"{time.strftime('%F %T')} ytll notes: {error}", flush=True)

    def close(self) -> None:
        self._stop.set()
        if self._thread.is_alive():
            self._thread.join(timeout=10)
