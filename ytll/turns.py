"""Where one person stops and another begins.

Captions mark it with '>>'. The mark is not something anybody said, so it is kept apart from the
text: each turn becomes its own subtitle, and is translated on its own.
"""

from __future__ import annotations

from .text import TURN, Unit


def save(store, video_id: str, starts) -> None:
    store.many([("INSERT OR IGNORE INTO turns VALUES(?,?)", video_id, start) for start in sorted(starts)])


def starts(store, video_id: str, start: int = 0, end: int = 1 << 60) -> set[int]:
    return {
        row["start"]
        for row in store.rows(
            "SELECT start FROM turns WHERE video_id=? AND start>=? AND start<?", video_id, start, end
        )
    }


def _letters(text: str) -> int:
    return sum(ch.isalnum() for ch in text)


def split(unit: Unit, words: list[dict]) -> tuple[list[Unit], set[int]]:
    """Cut one stored line at its marks. Word times say where; without them, the share of the text."""
    pieces = TURN.split(unit.text)
    total = sum(map(_letters, pieces)) or 1
    units: list[Unit] = []
    turns: set[int] = set()
    passed = 0
    marked = False
    for index, piece in enumerate(pieces):
        marked = marked or index > 0
        if not _letters(piece):
            continue
        start = unit.start
        if passed:
            start += (unit.end - unit.start) * passed // total
            count = 0
            for word in words:
                if count >= passed:
                    start = word["start"]
                    break
                count += _letters(word["token"])
        passed += _letters(piece)
        if units:
            start = max(units[-1].start + 1, start)
            units[-1] = Unit(units[-1].start, min(units[-1].end, start), units[-1].text)
        if marked:
            turns.add(start)
            marked = False
        units.append(Unit(start, max(unit.end, start + 1), piece.strip()))
    return units, turns


def tidy(store) -> None:
    """Bring subtitles saved with the marks in their text up to date. Runs once per database."""
    with store.transaction():
        for row in store.rows("SELECT * FROM units WHERE text LIKE '%>>%'"):
            video, unit = row["video_id"], Unit(row["start"], row["end"], row["text"])
            covering = "video_id=? AND start<=? AND end>?"
            if store.row(
                f"SELECT 1 FROM cues WHERE engine='edited' AND {covering}", video, unit.start, unit.start
            ):
                continue  # the user corrected this very line
            words = store.rows(
                "SELECT start,token FROM word_times WHERE video_id=? AND start>=? AND start<? ORDER BY start",
                video,
                unit.start,
                unit.end,
            )
            units, found = split(unit, words)
            store.run("DELETE FROM units WHERE video_id=? AND start=?", video, unit.start)
            # The old translation was made from several people's words at once.
            store.run(
                f"DELETE FROM cues WHERE engine LIKE 'local%' AND {covering}", video, unit.start, unit.start
            )
            for piece in units:
                store.run(
                    "INSERT OR IGNORE INTO units VALUES(?,?,?,?)", video, piece.start, piece.end, piece.text
                )
            save(store, video, found)
            store.bump(video)


def annotate(store, video_id: str, cues: list[dict]) -> list[dict]:
    """Add `turn` where another person begins, and `speaker` once the voices were told apart."""
    if not video_id or not cues:
        return cues
    first, last = min(c["start"] for c in cues), max(c["end"] for c in cues)
    begins = starts(store, video_id, first, last)
    for cue in cues:
        if cue["start"] in begins:
            cue["turn"] = True
    if not names(store, video_id):
        return cues
    voices = store.tuples(
        "SELECT start,end,speaker FROM voices WHERE video_id=? AND end>? AND start<? ORDER BY start",
        video_id,
        first,
        last,
    )
    at = 0
    for cue in cues:
        while at < len(voices) and voices[at][1] <= cue["start"] - 20_000:
            at += 1
        shares: dict[int, int] = {}
        for index in range(at, len(voices)):
            start, end, speaker = voices[index]
            if start >= cue["end"]:
                break
            shared = min(end, cue["end"]) - max(start, cue["start"])
            if shared > 0:
                shares[speaker] = shares.get(speaker, 0) + shared
        if shares:
            speaker = max(shares, key=shares.get)
            if shares[speaker] >= min(400, (cue["end"] - cue["start"]) * 0.3):
                cue["speaker"] = speaker
    return cues


def names(store, video_id: str) -> dict[int, str]:
    """Speakers by number. Empty while only one voice is known: a label would say nothing."""
    rows = store.rows("SELECT id,name FROM speakers WHERE video_id=? ORDER BY id", video_id)
    return {row["id"]: row["name"] or f"話者 {row['id']}" for row in rows} if len(rows) > 1 else {}


def rename(store, video_id: str, speaker: int, name: str) -> dict[int, str]:
    name = " ".join(str(name).split())
    if len(name) > 40:
        raise ValueError("話者の名前は40文字以内です")
    if not store.row("SELECT 1 FROM speakers WHERE video_id=? AND id=?", video_id, speaker):
        raise ValueError("その話者は見つかりません")
    store.run("UPDATE speakers SET name=? WHERE video_id=? AND id=?", name, video_id, speaker)
    store.bump(video_id)
    return names(store, video_id)
