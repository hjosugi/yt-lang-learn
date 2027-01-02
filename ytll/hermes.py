"""Hermes Agent: let it read the phrase book, and send phrases to a chat it is connected to."""

from __future__ import annotations

import os
import re
import shlex
import shutil
import subprocess
import sys
from pathlib import Path

from .db import Store
from .errors import log

SKILLS = Path(__file__).resolve().parent.parent / ".agents" / "skills"
TARGET = re.compile(r"""[a-z][a-z_-]{1,20}(?::[^\s:'"\\]{1,60}){0,2}""")
MOST = 20


def installed() -> bool:
    return bool(shutil.which("hermes"))


def _program() -> str:
    found = shutil.which("hermes")
    if not found:
        raise ValueError("Hermes Agent が見つかりません。インストールしてからもう一度試してください")
    return found


def scene_url(phrase: dict) -> str:
    if not phrase["video_id"]:
        return ""
    return f"https://youtu.be/{phrase['video_id']}?t={max(0, phrase['start'] // 1000 - 1)}"


def message(rows: list[dict]) -> str:
    parts = []
    for row in rows:
        parts.append("\n".join(filter(None, (row["text"], row["tr"], row["note"], scene_url(row)))))
    return "\n\n".join(parts)


def pick(store: Store, ids: list) -> list[dict]:
    if not isinstance(ids, list) or not 1 <= len(ids) <= MOST or any(type(i) is not int for i in ids):
        raise ValueError(f"送るフレーズを1～{MOST}件選んでください")
    marks = ",".join("?" * len(ids))
    return store.rows(f"SELECT * FROM phrases WHERE id IN ({marks}) ORDER BY due_at,id", *ids)


def _sender(host: str, to: str) -> list[str]:
    """The chat may be connected to the Hermes of another machine, which SSH reaches."""
    words = ["send", "--to", to, "--file", "-"]  # --quiet would also hide why it failed
    if not host:
        return [_program(), *words]
    options = ["-o", "BatchMode=yes", "-o", "ConnectTimeout=10"]
    return ["ssh", *options, "--", host, shlex.join(["hermes", *words])]


def send(rows: list[dict], to: str, host: str = "") -> int:
    """`hermes send` delivers the text as it is. No model reads it."""
    if not TARGET.fullmatch(to):
        raise ValueError("送り先は telegram や telegram:チャットID の形で指定してください")
    if not rows:
        raise ValueError("送るフレーズがありません")
    try:
        done = subprocess.run(
            _sender(host, to),
            input=message(rows),
            capture_output=True,
            text=True,
            timeout=60,
        )
    except subprocess.TimeoutExpired as error:
        raise ValueError("Hermes が60秒以内に答えませんでした") from error
    if done.returncode:
        detail = (done.stderr.strip() or done.stdout.strip())[-300:]
        log("Hermes への送信", RuntimeError(detail))
        if host and done.returncode == 255:  # ssh itself failed
            raise ValueError(f"{host} に SSH でつなげませんでした。ssh {host} でつながるか確認してください。")
        if re.search(r"unknown platform|no such platform|not configured", detail, re.I):
            raise ValueError("Hermes の送り先を確認してください。設定の「Hermes」で変えられます。")
        raise ValueError("Hermes から送れませんでした。端末で hermes を起動できるか確認してください。")
    return len(rows)


def setup(say=print) -> None:
    """Register the phrase book with Hermes on this machine: tools over MCP, and how to use them."""
    program = _program()
    home = Path(os.environ.get("HERMES_HOME") or Path.home() / ".hermes")
    for skill in ("ytll-listen", "ytll-phrases"):
        folder = home / "skills" / skill
        folder.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(SKILLS / skill / "SKILL.md", folder / "SKILL.md")
        say(f"スキル　{folder}")
    if _registered(program):
        say("MCP　登録済み")
        return
    done = subprocess.run(
        [program, "mcp", "add", "ytll", "--command", sys.executable, "--args", "-m", "ytll", "mcp"],
        input="y\n",
        capture_output=True,
        text=True,
        timeout=90,
    )
    if done.returncode or not _registered(program):
        log("Hermes への登録", RuntimeError((done.stderr or done.stdout).strip()[-2000:]))
        raise ValueError("Hermes に登録できませんでした。端末で hermes を起動できるか確認してください。")
    say("MCP　ytll を登録しました")


def _registered(program: str) -> bool:
    listed = subprocess.run([program, "mcp", "list"], capture_output=True, text=True, timeout=60)
    return bool(re.search(r"^\W*ytll\s", listed.stdout, re.M))
