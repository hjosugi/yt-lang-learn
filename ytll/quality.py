"""How good a stored translation is, so that a better one replaces it and never the reverse."""

from __future__ import annotations

LEVELS = ("fast", "high", "best")
LOCAL = "local:sentence"  # whole sentences; plain "local" is the older line by line result
_RANK = {"": 0, "local": 1, LOCAL: 2, "fast": 3, "high": 4, "best": 5}
FINAL = 9  # written by a person: the uploader's subtitles, and corrections made here


def rank(engine: str) -> int:
    """Engines are stored as 'local', 'local:sentence', 'claude:high', 'youtube' or 'edited'."""
    if engine in ("youtube", "edited"):
        return FINAL
    if engine in _RANK:
        return _RANK[engine]
    # Results saved before levels existed carry only the agent's name. They stay.
    return _RANK.get(engine.partition(":")[2] or "high", _RANK["high"])


def wanted(settings: dict) -> int:
    """Anything stored below this rank is worth translating again."""
    if settings["ai"] == "off":
        return 0
    return _RANK[LOCAL] if settings["ai"] == "local" else _RANK[settings["ai_quality"]]


def name(provider: str, level: str) -> str:
    return f"{provider}:{level}"


def mark_drafts(rows, settings):
    """Keep polling and grouping information separate from the words the viewer reads."""
    if settings["ai"] not in ("local", "off"):
        for row in rows:
            if row["tr"] and row["engine"] in ("local", LOCAL, "preview"):
                row["updating"] = True
    return rows
