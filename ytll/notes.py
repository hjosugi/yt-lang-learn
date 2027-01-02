"""Keep what was learned as plain files or in a linked Git repository.

One tab separated file per kind, one line per item, always in the same order. So a commit shows
exactly what was added, GitHub draws the file as a table, and Anki or a spreadsheet can open it.
Phrases are shared: what another machine added, changed or deleted is taken over before writing.
"""

from __future__ import annotations

import csv
import hashlib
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
from urllib.parse import urlsplit

from .db import Store, now
from .errors import log, user_message
from .youtube import VIDEO_ID

PHRASES = ("text", "translation", "note", "context", "lang", "video", "start", "end", "learning", "added")
EVERY = 10 * 60  # seconds between two automatic records
MARK = "git_synced"  # settings row: the commit whose phrases are already in the database


class NotesError(ValueError):
    user_facing = True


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
        log(f"git {args[0]}", error)
        raise NotesError(
            "Git の処理に時間がかかりすぎたため中止しました。もう一度試してください。"
        ) from error
    except OSError as error:
        log("git の起動", error)
        raise NotesError("git を起動できません。このPCに Git をインストールしてください。") from error
    if check and done.returncode:
        detail = (done.stderr or done.stdout).strip()
        if "Author identity unknown" in detail:
            raise NotesError("Git のユーザー名とメールアドレスを設定してから、もう一度試してください。")
        if args[0] in ("fetch", "push", "remote"):
            raise NotesError(f"git {args[0]} に失敗しました。リポジトリの URL と接続権限を確認してください。")
        log(f"git {args[0]}", RuntimeError(detail[-2000:]))
        raise NotesError("Git への記録に失敗しました。保存先の Git リポジトリを確認してください。")
    return done.stdout.strip() if done.returncode == 0 else ""


def folder_of(settings: dict) -> Path | None:
    raw = settings["git_dir"]
    if not raw:
        return None
    folder = Path(raw).expanduser()
    if not folder.is_absolute():
        raise NotesError("記録先は ~/ か / から始まるフォルダーで指定してください")
    return folder


def is_repo(folder: Path) -> bool:
    return (folder / ".git").exists() and git(
        folder, "rev-parse", "--is-inside-work-tree", check=False
    ) == "true"


def check_files(folder: Path, history: bool) -> None:
    """Only reuse our own plain files. Do not replace a user's similarly named files."""
    if not folder.exists():
        return
    if not folder.is_dir():
        raise NotesError("保存先がフォルダーではありません。")
    if (folder / place()).is_symlink():
        raise NotesError("端末別の保存先にリンクは使えません。")
    headers = {
        "phrases.tsv": PHRASES,
        f"{place()}/reviews.tsv": ("at", "grade", "text"),
        f"{place()}/translations.tsv": ("video", "start", "language", "text", "translation"),
    }
    if history:
        headers[f"{place()}/history.tsv"] = ("started", "minutes", "title", "channel", "url")
    for name, header in headers.items():
        path = folder / name
        if path.is_symlink() or (path.exists() and not path.is_file()):
            raise NotesError(f"{name} は上書きできません。別のフォルダーを選んでください。")
        if path.is_file():
            with path.open("rb") as stream:
                if stream.readline(1024).rstrip() != "\t".join(header).encode():
                    raise NotesError(f"保存先に別の {name} があります。別のフォルダーを選んでください。")


def prepare(folder: Path) -> None:
    """Use an existing repository, or make one in a new or empty folder. Never adopt other files."""
    if folder.exists() and not folder.is_dir():
        raise NotesError("記録先がフォルダーではありません")
    if is_repo(folder):
        return
    if folder.is_dir() and any(folder.iterdir()) and not plain_notes(folder):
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
            f"リモートの変更と合わせられませんでした。{folder} で git pull を実行してください。"
        ) from error


def plain_notes(folder: Path) -> bool:
    """A plain export can become a repository in place."""
    return (folder / "phrases.tsv").is_file() and all(
        p.name in ("phrases.tsv", place()) for p in folder.iterdir()
    )


def destination(folder: Path) -> tuple[str, str]:
    remotes = git(folder, "remote").splitlines()
    if not remotes:
        return "", ""
    name = "origin" if "origin" in remotes else remotes[0]
    urls = git(folder, "remote", "get-url", "--push", "--all", name).splitlines()
    if len(urls) != 1:
        raise NotesError("送信先が1つのリポジトリを選んでください。")
    if git(folder, "remote", "get-url", name) != urls[0]:
        raise NotesError("取得先と送信先が同じリポジトリを選んでください。")
    return name, urls[0]


def target_id(folder, branch, address):
    return hashlib.sha256(f"{folder.resolve()}\n{branch}\n{address}".encode()).hexdigest()


def inspect_folder(options: dict) -> dict:
    """Read the proposed destination without creating files, connecting or changing auto-save."""
    raw = options.get("git_dir")
    if not isinstance(raw, str) or not raw.strip() or len(raw) > 400 or "\x00" in raw:
        raise NotesError("保存先のフォルダーを指定してください。")
    mode = options.get("git_mode")
    if mode not in ("git", "local"):
        raise NotesError("保存方法を選んでください。")
    folder = folder_of({"git_dir": raw.strip()}).resolve()
    check_files(folder, options.get("git_history") == "on")
    if mode == "local":
        return {"folder": str(folder), "mode": mode, "target": target_id(folder, "", "")}
    repo = is_repo(folder)
    if not repo and folder.exists() and any(folder.iterdir()) and not plain_notes(folder):
        raise NotesError(
            "空のフォルダー、学習記録のフォルダー、または Git リポジトリの直下を選んでください。"
        )
    branch = git(folder, "symbolic-ref", "--short", "HEAD", check=False) if repo else "main"
    if not branch:
        raise NotesError("保存先で Git ブランチを選んでください。")
    remote, address = destination(folder) if repo else ("", "")
    url = options.get("url", "")
    if url:
        if remote:
            raise NotesError("連携済みのフォルダーです。送信先を確認し直してください。")
        if (
            not isinstance(url, str)
            or len(url) > 500
            or not re.fullmatch(r"(?:https://[a-zA-Z0-9.-]+/|git@[a-zA-Z0-9.-]+:)[\w.-]+(?:/[\w.-]+)+", url)
            or any(part in (".", "..") for part in re.split("[:/]", url))
        ):
            raise NotesError(
                "リポジトリの HTTPS または SSH の URL を入力してください。認証情報は含めないでください。"
            )
        if (
            repo
            and git(folder, "rev-parse", "--verify", "HEAD", check=False)
            and not git(folder, "ls-files", "--", "phrases.tsv")
        ):
            raise NotesError("別の履歴を送らないように、学習記録専用の空のフォルダーを指定してください。")
        address = url
    return {
        "folder": str(folder),
        "mode": mode,
        "repo": repo,
        "branch": branch,
        "linked": bool(remote),
        "url": web_url(address),
        "target": target_id(folder, branch, address),
    }


def write_files(folder: Path, made: dict) -> bool:
    changed = False
    for name, text in made.items():
        path = folder / name
        path.parent.mkdir(parents=True, exist_ok=True)
        if not path.is_file() or path.read_text(encoding="utf-8") != text:
            path.write_text(text, encoding="utf-8")
            changed = True
    return changed


def sync(store: Store, options: dict | None = None, *, automatic=False) -> dict:
    """Apply a changed destination only after a successful, explicitly requested save."""
    if not _busy.acquire(blocking=False):
        raise NotesError("記録しているところです。少し待ってください")
    added_remote = ""
    try:
        settings = store.settings()
        if automatic and (not settings["git_dir"] or settings["git_auto"] != "on"):
            return {}
        changes = {}
        if options:
            changes = {key: options.get(key) for key in ("git_dir", "git_mode", "git_history", "git_auto")}
            if any(changes[key] not in ("on", "off") for key in ("git_history", "git_auto")):
                raise NotesError("自動保存と視聴履歴の設定を確認してください。")
            plan = inspect_folder(options)
            if plan["target"] != options.get("target"):
                raise NotesError("保存先が変わりました。もう一度確認してください。")
            settings.update(changes)
        folder = folder_of(settings)
        if folder is None:
            raise NotesError("設定で保存先のフォルダーを指定してください。")
        history = settings["git_history"] == "on"
        check_files(folder, history)
        if settings["git_mode"] == "local":
            with store.transaction():
                cutoff = now()
                made = files(store, history)
            changed = write_files(folder, made)
            previous = last_snapshot(store, folder)
            recent = previous.get("recent", []) if previous.get("mode") == "local" else []
            if changed:
                recent = [
                    {"at": now(), "title": f"フレーズ {made['phrases.tsv'].count(chr(10)) - 1}件"}
                ] + recent[:4]
            snapshot = {
                "mode": "local",
                "folder": str(folder),
                "through": cutoff,
                "synced": now(),
                "history": history,
                "recent": recent,
            }
            save_snapshot(store, changes, snapshot)
            return state(store) | {"committed": False, "changed": changed, "taken": {}}
        prepare(folder)
        remote, address = destination(folder)
        if options and options.get("url") and not remote:
            git(folder, "remote", "add", "origin", options["url"])
            added_remote = options["url"]
            remote, address = destination(folder)
        branch = git(folder, "symbolic-ref", "--short", "HEAD", check=False)
        if not branch:
            raise NotesError("リポジトリでブランチを選んでから、もう一度試してください")
        target = target_id(folder, branch, address)
        previous = last_snapshot(store, folder)
        expected = options["target"] if options else previous.get("bound")
        if expected and target != expected:
            raise NotesError("Git の送信先が変わりました。設定で確認してください。")
        path = folder / "phrases.tsv"
        theirs = path.read_text(encoding="utf-8") if path.is_file() else ""
        there = f"{remote}/{branch}"
        shared = False
        if remote:
            git(folder, "fetch", "--quiet", remote)
            shared = bool(git(folder, "rev-parse", "--verify", "--quiet", there, check=False))
            if options or automatic:
                # Git push would send every unpublished commit, not just the named files.
                allowed = {
                    "phrases.tsv",
                    *(f"{place()}/{key}.tsv" for key in ("reviews", "translations", "history")),
                }
                if not history:
                    allowed.discard(f"{place()}/history.tsv")
                if git(folder, "rev-parse", "--verify", "HEAD", check=False):
                    changeset = f"{there}..HEAD" if shared else "HEAD"
                    pending_names = git(folder, "log", "--format=", "--name-only", changeset).splitlines()
                    if set(filter(None, pending_names)) - allowed:
                        raise NotesError(
                            "未送信の別の変更があるため同期しません。学習記録専用のフォルダーを選んでください。"
                        )
                elif shared and path.exists() and git(folder, "ls-tree", there, "--", "phrases.tsv"):
                    raise NotesError(
                        "両方に学習記録があります。空のフォルダーを選ぶと、リモートから取り込んでこのPCの記録と合わせます。"
                    )
            if shared:
                theirs = git(folder, "show", f"{there}:./phrases.tsv", check=False) or theirs
                _catch_up(folder, there)
        seen = store.row("SELECT value FROM settings WHERE key=?", MARK)
        known = json.loads(seen["value"]) if seen and (not changes or previous.get("head")) else ""
        if known and shared:
            # Commits that never left this machine are not something the other one has seen.
            known = git(folder, "merge-base", known, there, check=False)
        base = git(folder, "show", f"{known}:./phrases.tsv", check=False) if known else ""
        taken = merge(store, theirs, base)
        with store.transaction():
            cutoff = now()
            made = files(store, settings["git_history"] == "on")
        check_files(folder, history)
        write_files(folder, made)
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
        snapshot = {
            "through": cutoff,
            "folder": str(folder),
            "branch": branch,
            "mode": "git",
            "target": target,
            "bound": target if options or previous.get("bound") else "",
            "remote": web_url(address),
            "history": settings["git_history"] == "on",
            "synced": now(),
            "head": head,
        }
        added_remote = ""
        save_snapshot(store, changes, snapshot)
        return state(store) | {"committed": committed, "taken": taken}
    finally:
        try:
            if (
                added_remote
                and git(folder, "config", "--get", "remote.origin.url", check=False) == added_remote
            ):
                # Roll back only the connection just created here, never an existing remote.
                git(folder, "remote", "remove", "origin", check=False)
        finally:
            _busy.release()


def last_snapshot(store: Store, folder: Path) -> dict:
    row = store.row("SELECT value FROM settings WHERE key='git_snapshot'")
    saved = json.loads(row["value"]) if row else {}
    return saved if saved.get("folder") == str(folder) else {}


def save_snapshot(store: Store, changes: dict, snapshot: dict):
    with store.transaction():
        store.update_settings(changes)
        for key, value in ((MARK, snapshot.get("head", "")), ("git_snapshot", snapshot)):
            store.run("INSERT OR REPLACE INTO settings VALUES(?,?)", key, json.dumps(value))


def web_url(address: str) -> str:
    """Only send a web link to the page. Never expose credentials, query strings or local paths."""
    scp = re.fullmatch(r"(?:[\w.-]+@)?([\w.-]+):([\w./-]+)", address)
    if scp:
        host, path = scp.groups()
    else:
        try:
            url = urlsplit(address)
            if url.scheme not in ("https", "http", "ssh", "git"):
                return ""
            host, path = url.hostname or "", url.path.lstrip("/")
        except ValueError:
            return ""
    path = path.removesuffix(".git")
    if not re.fullmatch(r"[a-zA-Z0-9.-]+", host) or not re.fullmatch(r"[\w.-]+(?:/[\w.-]+)+", path):
        return ""
    return f"https://{host}/{path}"


def state(store: Store) -> dict:
    """Show only commits touching the learning files, even in a shared repository."""
    settings = store.settings()
    folder = folder_of(settings)
    if folder is None:
        return {"ready": False, "folder": ""}
    saved = last_snapshot(store, folder)
    if settings["git_mode"] == "local":
        if saved.get("mode") != "local":
            saved = {}
        return {
            "mode": "local",
            "ready": folder.is_dir(),
            "folder": str(folder),
            "snapshot": saved,
            "remote": False,
            "recent": saved.get("recent", []),
        }
    if not is_repo(folder):
        return {"ready": False, "folder": str(folder)}
    remote, address = destination(folder)
    url = web_url(address)
    branch = git(folder, "symbolic-ref", "--short", "HEAD", check=False)
    paths = ["phrases.tsv", *(f"{place()}/{name}.tsv" for name in ("reviews", "translations", "history"))]
    log = git(folder, "log", "-5", "--format=%h%x09%ct%x09%s", "--", *paths, check=False)
    recent = []
    for line in log.splitlines():
        sha, at, *title = line.split("\t", 2)
        recent.append({"commit": sha, "at": int(at), "title": title[0] if title else ""})
    if (
        saved.get("target") != target_id(folder, branch, address)
        or git(folder, "merge-base", saved["head"], "HEAD", check=False) != saved["head"]
    ):
        saved = {}
    return {
        "mode": "git",
        "ready": True,
        "folder": str(folder),
        "remote": bool(remote),
        "url": url,
        "branch": branch,
        "recent": recent,
        "snapshot": saved,
        "commit": recent[0]["commit"] if recent else "",
        "at": recent[0]["at"] if recent else 0,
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
                    sync(self.store, automatic=True)
                    self.error = ""
                except Exception as error:
                    self.error = user_message(error, "Git への記録")
                    print(f"{time.strftime('%F %T')} ytll notes: {error}", flush=True)

    def close(self) -> None:
        self._stop.set()
        if self._thread.is_alive():
            self._thread.join(timeout=10)
