"""Spaced repetition: the SM-2 schedule with three answers."""

from __future__ import annotations

import json
from datetime import datetime, timedelta

from .db import Store, now

AGAIN, GOOD, EASY = 0, 1, 2
DAY = 86400


def schedule(interval: float, ease: float, reps: int, grade: int) -> tuple[float, float, int]:
    """The next (interval in days, ease, successful repetitions in a row)."""
    if grade == AGAIN:
        return 0.0, max(1.3, ease - 0.2), 0
    ease = min(3.0, ease + (0.1 if grade == EASY else 0.0))
    if reps == 0:
        return (4.0 if grade == EASY else 1.0), ease, 1
    if reps == 1:
        return (7.0 if grade == EASY else 3.0), ease, 2
    return min(365.0, interval * ease * (1.3 if grade == EASY else 1.0)), ease, reps + 1


def due_time(interval: float, at: int) -> int:
    """Again: in 10 minutes. Otherwise from 4 a.m. of the day, so a morning review has them all."""
    if interval <= 0:
        return at + 600
    local = datetime.fromtimestamp(at)
    day = local + timedelta(days=round(interval) - int(local.hour < 4))
    return int(day.replace(hour=4, minute=0, second=0, microsecond=0).timestamp())


def answer(store: Store, phrase_id: int, grade: int) -> dict:
    if type(grade) is not int or grade not in (AGAIN, GOOD, EASY):
        raise ValueError("grade は 0, 1, 2 のどれかです")
    phrase = store.row("SELECT * FROM phrases WHERE id=?", phrase_id)
    if not phrase:
        raise ValueError("そのフレーズはありません")
    at = now()
    interval, ease, reps = schedule(phrase["interval_days"], phrase["ease"], phrase["reps"], grade)
    store.many(
        [
            (
                "UPDATE phrases SET interval_days=?, ease=?, reps=?, lapses=lapses+?, due_at=? WHERE id=?",
                interval,
                ease,
                reps,
                1 if grade == AGAIN and phrase["reps"] else 0,
                due_time(interval, at),
                phrase_id,
            ),
            (
                "INSERT INTO reviews(phrase_id,at,grade,interval_days) VALUES(?,?,?,?)",
                phrase_id,
                at,
                grade,
                interval,
            ),
        ]
    )
    return store.row("SELECT * FROM phrases WHERE id=?", phrase_id)


def due(store: Store, limit: int = 50, at: int | None = None) -> list[dict]:
    return store.rows(
        "SELECT p.*, v.title FROM phrases p LEFT JOIN videos v ON v.id=p.video_id"
        " WHERE p.learning=1 AND p.due_at<=? ORDER BY p.due_at LIMIT ?",
        at or now(),
        limit,
    )


def export_cards(store: Store, today: dict | None = None) -> str:
    """What the reminder script on another machine needs, and nothing more."""
    cards = store.rows("SELECT p.due_at FROM phrases p WHERE p.learning=1 ORDER BY p.due_at")
    data = {"made_at": now(), "cards": cards, "daily": store.settings()["daily"]}
    if today is not None:
        until = datetime.fromtimestamp(today["day"]) + timedelta(days=1)
        data.update(
            day=today["day"], until=int(until.timestamp()), today=sum(bool(c["text"]) for c in today["cards"])
        )
    return json.dumps(data, ensure_ascii=False, indent=1)
