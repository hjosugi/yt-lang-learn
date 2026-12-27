"""Copy the database and the review list to Google Drive with rclone."""

from __future__ import annotations

import csv
import os
import subprocess
import tempfile
from pathlib import Path

from .db import Store
from .listening import lesson
from .muse import packet
from .review import export_cards


def default_remote() -> str:
    return os.environ.get("YTLL_REMOTE") or "gdrive:yt-lang-learn"


def write_phrases(store: Store, path: Path) -> None:
    """A table any spreadsheet or Anki can read."""
    with path.open("w", encoding="utf-8", newline="") as handle:
        table = csv.writer(handle, delimiter="\t")
        table.writerow(["text", "translation", "context", "note", "url"])
        for p in store.rows("SELECT * FROM phrases WHERE learning=1 ORDER BY created_at"):
            url = (
                f"https://www.youtube.com/watch?v={p['video_id']}&t={p['start'] // 1000}s"
                if p["video_id"]
                else ""
            )
            table.writerow([p["text"], p["tr"], p["context"], p["note"], url])


def backup(store: Store, remote: str | None = None) -> str:
    remote = remote or default_remote()
    with tempfile.TemporaryDirectory(prefix="ytll-backup-") as work:
        folder = Path(work)
        today = lesson(store)
        store.backup_to(folder / "ytll.db")
        (folder / "muse.txt").write_text(packet(today) or "今日の問題はありません", encoding="utf-8")
        (folder / "review.json").write_text(export_cards(store, today), encoding="utf-8")
        write_phrases(store, folder / "phrases.tsv")
        done = subprocess.run(["rclone", "copy", work, remote], capture_output=True, text=True, timeout=600)
    if done.returncode != 0:
        detail = done.stderr.strip()[-300:]
        hint = (
            "\n`rclone config reconnect gdrive:` でログインし直してください"
            if "invalid_grant" in detail
            else ""
        )
        raise RuntimeError(f"rclone: {detail}{hint}")
    return remote
