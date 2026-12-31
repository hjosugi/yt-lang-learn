"""Plan changes observed while the subtitle worker was translating a video."""

from __future__ import annotations

import json
import time
from concurrent.futures import ThreadPoolExecutor

from . import usage
from .db import now

CHECKPOINT = 60  # consecutive batches share readings, including during a long full-video job


def changes(before, after):
    """A different plan, reset or counter decrease breaks that comparison."""
    if before.get("plan") != after.get("plan"):
        return {}
    start = {w["label"]: w for w in before.get("windows", [])}
    result = {}
    for end in after.get("windows", []):
        label = end["label"]
        first = start.get(label)
        if not first or first["reset"] != end["reset"] or end["used"] < first["used"]:
            continue
        if first["reset"] and first["reset"] <= after["checked_at"]:
            continue
        result[label] = end["used"] - first["used"]
    return result


def record(store, video, job, provider, batches, points):
    # No prompts, raw balances, plan names or account details go to disk.
    with store.transaction():
        found = store.video(video)
        if not found or not store.keeps_history(found):
            return
        old = store.row(
            "SELECT batches,windows FROM translation_usage WHERE video_id=? AND job=? AND provider=?",
            video,
            job,
            provider,
        )
        windows = json.loads(old["windows"]) if old else {}
        for label, change in points.items():
            item = windows.setdefault(label, {"points": 0, "measured": 0})
            item["points"] += change
            item["measured"] += batches
        store.run(
            "INSERT OR REPLACE INTO translation_usage(video_id, job, provider, batches, windows, updated) "
            "VALUES(?,?,?,?,?,?)",
            video,
            job,
            provider,
            batches + (old["batches"] if old else 0),
            json.dumps(windows, ensure_ascii=False),
            now(),
        )


def totals(rows):
    groups = {}
    for row in rows:
        provider = row["provider"]
        group = groups.setdefault(provider, {"provider": provider, "batches": 0, "windows": {}})
        group["batches"] += row["batches"]
        for label, entry in json.loads(row["windows"]).items():
            window = group["windows"].setdefault(label, {"points": 0, "measured": 0})
            window["points"] += entry["points"]
            window["measured"] += entry["measured"]
    return list(groups.values())


def report(store, video, job=None):
    rows = store.rows("SELECT * FROM translation_usage WHERE video_id=? ORDER BY job DESC,provider", video)
    if job is not None:
        return totals(row for row in rows if row["job"] == job)
    latest = rows[0]["job"] if rows else 0
    return {
        "total": totals(rows),
        "latest": totals(row for row in rows if row["job"] == latest) if latest else [],
        "started": latest // 1000,
    }


def recent(store):
    rows = store.rows(
        "SELECT v.id, v.title, MAX(u.updated) AS updated FROM translation_usage u "
        "JOIN videos v ON v.id=u.video_id GROUP BY v.id ORDER BY updated DESC, v.id LIMIT 5"
    )
    return [row | {"total": report(store, row["id"])["total"]} for row in rows]


class Meter:
    """One serial translation worker. Quota queries never hold up subtitles."""

    def __init__(self, store):
        self.store = store
        self.pool = ThreadPoolExecutor(max_workers=1, thread_name_prefix="ytll-plan")
        self.active = None
        self.saving = None
        self.retry = {}

    def _read(self, provider):
        if time.monotonic() < self.retry.get(provider, 0):
            return {}
        try:
            result = usage.read(provider)
            if result.get("windows"):
                return result
        except Exception:
            pass  # A quota service error must not abort or retry a translation.
        self.retry[provider] = time.monotonic() + 300
        return {}

    def start(self, video, job, provider):
        key = (video, job, provider)
        if self.active == key and time.monotonic() - self.started < CHECKPOINT:
            self.batches += 1
            return
        # For adjacent work on the same service the boundary is a single reading.
        same = self.active and self.active[2] == provider
        last = self.finish()
        self.active = key
        self.batches = 1
        self.started = time.monotonic()
        self.before = last if same and last else self.pool.submit(self._read, provider)

    def finish(self):
        if not self.active:
            return None
        video, job, provider = self.active
        self.active = None
        # A late initial read could already include the entire translation.
        before = self.before.result() if self.before.done() else {}
        batches = self.batches

        def save():
            after = self._read(provider) if before else {}
            try:
                record(self.store, video, job, provider, batches, changes(before, after))
            except Exception as error:
                print(f"ytll: could not save plan change ({type(error).__name__})", flush=True)
            return after

        self.saving = self.pool.submit(save)
        return self.saving

    def pending(self):
        return self.active is not None or (self.saving is not None and not self.saving.done())

    def close(self):
        self.finish()
        self.pool.shutdown()
