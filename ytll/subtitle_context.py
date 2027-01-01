"""Short-lived, video-local context. No separate summarization request or persistent transcript copy."""

from __future__ import annotations

from dataclasses import dataclass

from . import quality

GAP = 12_000  # a long silence or seek breaks conversational continuity


def nearby(store, video_id, batch):
    """Take only adjacent dialogue. A short reply often needs the preceding question."""
    start, end = batch[0].start, batch[-1].end
    before, after = [], []
    edge = start
    remaining = 128
    for u in reversed(store.units(video_id, max(0, start - 20_000), start)[-3:]):
        if edge - u.end > GAP or remaining <= 0:
            break
        before.append(u.text[-remaining:])
        remaining -= len(u.text)
        edge = u.start
    edge = end
    remaining = 80
    for u in store.units(video_id, batch[-1].start + 1, end + GAP)[:2]:
        if u.start - edge > GAP or remaining <= 0:
            break
        after.append(u.text[:remaining])
        remaining -= len(u.text)
        edge = u.end
    return before[::-1], after


@dataclass(frozen=True)
class Scene:
    languages: tuple[str, str]
    start: int
    end: int
    hint: str

    def follows(self, languages, start):
        return self.languages == languages and 0 <= start - self.end <= GAP and start - self.start <= 90_000


def overlay(rows, preview):
    """Only the player sees provisional rows. Never cover an edit or a completed translation."""
    if not preview:
        return rows
    start, end = preview[0][0].start, preview[-1][0].end
    touched = [r for r in rows if r["start"] < end and r["end"] > start]
    if not touched or touched[0]["start"] != start or touched[-1]["end"] != end:
        return rows
    if any(quality.rank(r["engine"]) > quality.rank(quality.LOCAL) for r in touched):
        return rows
    return (
        [r for r in rows if r["end"] <= start]
        + [dict(start=u.start, end=u.end, text=u.text, tr=tr, engine="preview") for u, tr in preview]
        + [r for r in rows if r["start"] >= end]
    )
