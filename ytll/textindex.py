"""Finds where a piece of text occurs without reading every subtitle.

Each five minutes of a video is one document, indexed by runs of three characters. That works the
same for languages with and without spaces. The index only narrows the search down: callers still
compare the text itself. Triggers note which part of which video changed, and until `refresh` has
caught up that video is searched in full, so results are always complete.
"""

from __future__ import annotations

import sqlite3
import threading
import unicodedata
from bisect import bisect_left
from collections import defaultdict

SPAN = 300_000  # ms in one document
BITS = 20  # rowid = video number << BITS | which five minutes
TOP = (1 << BITS) - 1
EVERYTHING = (0, 1 << 60)

SCHEMA = """
CREATE TABLE IF NOT EXISTS video_index(
  n INTEGER PRIMARY KEY AUTOINCREMENT,
  video_id TEXT NOT NULL UNIQUE REFERENCES videos(id) ON DELETE CASCADE,
  units INTEGER NOT NULL DEFAULT 0, translated TEXT NOT NULL DEFAULT '{}',
  counted INTEGER NOT NULL DEFAULT 0, lo INTEGER DEFAULT 0, hi INTEGER DEFAULT 4503599627370496);
CREATE INDEX IF NOT EXISTS video_index_stale ON video_index(n) WHERE lo IS NOT NULL;
CREATE INDEX IF NOT EXISTS video_index_uncounted ON video_index(n) WHERE counted=0;
"""
TRIGGER = """
CREATE TRIGGER IF NOT EXISTS {table}_index_{event} AFTER {event} ON {table} BEGIN
  {add}
  UPDATE video_index SET counted=0, lo=min(ifnull(lo,{row}.start),{row}.start),
    hi=max(ifnull(hi,{row}.start),{row}.start) WHERE video_id={row}.video_id;
END;
"""
ADD = (
    "INSERT INTO video_index(video_id) SELECT new.video_id"
    " WHERE NOT EXISTS(SELECT 1 FROM video_index WHERE video_id=new.video_id);"
)
TEXT = """
CREATE VIRTUAL TABLE IF NOT EXISTS text_index USING fts5(
  body, tokenize='trigram case_sensitive 1', content='', contentless_delete=1, detail=none);
CREATE VIRTUAL TABLE IF NOT EXISTS text_terms USING fts5vocab(text_index, row);
CREATE TRIGGER IF NOT EXISTS video_index_gone AFTER DELETE ON video_index BEGIN
  DELETE FROM text_index WHERE rowid>=(old.n<<20) AND rowid<((old.n+1)<<20);
END;
"""


def install(db: sqlite3.Connection) -> bool:
    """Creates what is missing. False when this SQLite cannot index text; everything still works."""
    known = {name for (name,) in db.execute("SELECT name FROM sqlite_master")}
    if "video_index" not in known:
        db.executescript(SCHEMA)
        db.execute(
            "INSERT INTO video_index(video_id) SELECT id FROM videos v WHERE"
            " EXISTS(SELECT 1 FROM units WHERE video_id=v.id) OR EXISTS(SELECT 1 FROM cues WHERE video_id=v.id)"
        )
    for table in ("units", "cues"):
        for event, row in (("INSERT", "new"), ("UPDATE", "new"), ("DELETE", "old")):
            if f"{table}_index_{event}" not in known:
                add = ADD if event == "INSERT" else ""
                db.executescript(TRIGGER.format(table=table, event=event, row=row, add=add))
    if "text_index" not in known:
        try:
            db.executescript(TEXT)
        except sqlite3.OperationalError:  # built without FTS5, or older than 3.43
            return False
    return True


def fold(text: str) -> str:
    return text.casefold().replace("’", "'").replace("‘", "'")


# ---- keeping up -------------------------------------------------------------------------


def recount(store) -> None:
    """Lines and translated lines per video, for those that changed."""
    if store.row("SELECT 1 FROM video_index WHERE counted=0 LIMIT 1"):
        store.run(
            "UPDATE video_index SET counted=1,"
            " units=(SELECT COUNT(*) FROM units u WHERE u.video_id=video_index.video_id),"
            " translated=(SELECT json_group_object(target,n) FROM (SELECT target,SUM(tr<>'') AS n FROM cues c"
            "   WHERE c.video_id=video_index.video_id GROUP BY target))"
            " WHERE counted=0"
        )


def refresh(store, limit: int | None = None) -> int:
    """Index what changed, an hour of video at a time so that playback is never kept waiting."""
    done = 0
    while store.indexed and (limit is None or done < limit):
        with store.transaction():
            row = store.row(
                "SELECT n,video_id,lo,hi FROM video_index WHERE lo IS NOT NULL ORDER BY n DESC LIMIT 1"
            )
            if not row:
                break
            end = min(_last(store, row["video_id"]), row["hi"]) // SPAN
            first = row["lo"] // SPAN
            last = min(first + 11, end)
            texts = defaultdict(list)
            for table, columns in (("units", "text"), ("cues", "text||char(10)||tr")):
                for start, text in store.tuples(
                    f"SELECT start,{columns} FROM {table} WHERE video_id=? AND start>=? AND start<?",
                    row["video_id"],
                    first * SPAN,
                    (last + 1) * SPAN,
                ):
                    texts[start // SPAN].append(text)
            base = row["n"] << BITS
            finished = last >= end
            store.run(
                "DELETE FROM text_index WHERE rowid BETWEEN ? AND ?",
                base | min(first, TOP),
                base | min(row["hi"] // SPAN if finished else last, TOP),
            )
            for part, found in texts.items():
                # Two line ends close the text, so that its last two characters also begin a run of three.
                store.run(
                    "INSERT INTO text_index(rowid,body) VALUES(?,?)",
                    base | part,
                    fold("\n".join(found)) + "\n\n",
                )
            if finished:
                store.run("UPDATE video_index SET lo=NULL,hi=NULL WHERE n=?", row["n"])
            else:
                store.run("UPDATE video_index SET lo=? WHERE n=?", (last + 1) * SPAN, row["n"])
        done += 1
    return done


class Keeper:
    """Brings the index up to date in the background, a little after subtitles stop arriving."""

    def __init__(self, store) -> None:
        self.store = store
        self._stop = threading.Event()
        self.thread = threading.Thread(target=self._work, name="text-index", daemon=True)

    def start(self) -> None:
        self.thread.start()

    def close(self) -> None:
        self._stop.set()
        if self.thread.is_alive():
            self.thread.join(timeout=8)

    def _work(self) -> None:
        ready = False
        wait = 0.0
        while not self._stop.wait(wait):
            if refresh(self.store, 1):
                ready, wait = False, 0.01  # everyone else gets their turn between two videos
                continue
            if not ready:
                self._warm()
            ready, wait = True, 5

    def _warm(self) -> None:
        """Look through the transcripts most likely to be opened next, so that they open at once."""
        from .listening import prepare

        for row in self.store.rows(
            "SELECT video_id FROM watches GROUP BY video_id ORDER BY MAX(last_at) DESC LIMIT 3"
        ):
            if video := self.store.video(row["video_id"]):
                prepare(self.store, video)


# ---- looking up -------------------------------------------------------------------------


def _quote(gram: str) -> str:
    return '"' + gram.replace('"', '""') + '"'


def expression(store, terms: list[str]) -> str | None:
    """What to ask the index for documents that may contain any of the terms; "" when none can.

    None means that the index cannot tell, and everything has to be read.
    """
    if not store.indexed:
        return None
    asked = []
    for term in map(fold, terms):
        if "\0" in term or len(term) < 2:
            return None
        if len(term) >= 3:
            grams = dict.fromkeys(term[i : i + 3] for i in range(len(term) - 2))
            asked.append("(" + " AND ".join(map(_quote, list(grams)[:24])) + ")")
            continue
        # Two characters are a whole word in Japanese or Chinese: take every run that begins with them.
        runs = store.tuples(
            "SELECT term FROM text_terms WHERE term>=? AND term<? LIMIT 101", term, term + chr(0x10FFFF)
        )
        if len(runs) > 100:
            return None
        asked += [_quote(run) for (run,) in runs]
    return " OR ".join(asked)


def certain(term: str) -> bool:
    """Whether a hit proves that the text is there: one run of characters that have no other form."""
    return 2 <= len(term) <= 3 and all(unicodedata.category(c) == "Lo" for c in term)


def _last(store, video_id: str) -> int:
    """When the last line starts. Anything after nine years is treated as the ninth."""
    at = store.row(
        "SELECT max(ifnull((SELECT max(start) FROM units WHERE video_id=?1),0),"
        " ifnull((SELECT max(start) FROM cues WHERE video_id=?1),0)) AS at",
        video_id,
    )["at"]
    return min(at, TOP * SPAN)


class Places:
    """Where the terms may be. Asked per video, because a full first page rarely needs them all."""

    def __init__(self, store, terms: list[str]) -> None:
        self.store = store
        self.asked = expression(store, terms)
        self.numbers: dict[str, int] = {}
        self.hits: list[int] = []
        if self.asked is None:
            return
        self.numbers = dict(store.tuples("SELECT video_id,n FROM video_index WHERE lo IS NULL"))
        if self.asked:
            found = store.tuples("SELECT rowid FROM text_index WHERE text_index MATCH ?", self.asked)
            self.hits = sorted(n for (n,) in found)

    def within(self, video_id: str) -> list[tuple[int, int]]:
        """The parts of a video worth reading, in order. All of it while it is not indexed."""
        number = self.numbers.get(video_id)
        if number is None:
            cuts = range(0, _last(self.store, video_id) + 1, 2 * SPAN)
            return [(a, a + 2 * SPAN) for a in cuts[:-1]] + [(cuts[-1], EVERYTHING[1])]
        at = bisect_left(self.hits, number << BITS)
        parts = []
        while at < len(self.hits) and self.hits[at] >> BITS == number:
            part = self.hits[at] & TOP
            parts.append((part * SPAN, (part + 1) * SPAN if part < TOP else EVERYTHING[1]))
            at += 1
        return parts


def condition(store, query: str) -> str:
    """SQL that is true when a line of the video v contains ?2, which ?1 has as a LIKE pattern.

    The caller holds the store's lock until the statement is done: the hits are in a shared table.
    """
    if "'" in query:
        line = "instr(ytll_fold(u.text),?2)"
        cue = "(instr(ytll_fold(c.text),?2) OR instr(ytll_fold(c.tr),?2))"
    elif query and any(c.isascii() and c.isalpha() for c in query):
        line = "u.text LIKE ?1 ESCAPE '\\'"
        cue = "(c.text LIKE ?1 ESCAPE '\\' OR c.tr LIKE ?1 ESCAPE '\\')"
    else:  # nothing to fold, and this is several times faster
        line, cue = "instr(u.text,?2)", "(instr(c.text,?2) OR instr(c.tr,?2))"
    everywhere = (
        f"(EXISTS(SELECT 1 FROM units u WHERE u.video_id=v.id AND {line})"
        f" OR EXISTS(SELECT 1 FROM cues c WHERE c.video_id=v.id AND {cue}))"
    )
    asked = expression(store, [query]) if query else None
    if asked is None:
        return everywhere
    store.run("CREATE TEMP TABLE IF NOT EXISTS hits(id INTEGER PRIMARY KEY)")
    with store.transaction():
        store.run("DELETE FROM hits")
        if asked:
            store.run(
                "INSERT INTO hits SELECT rowid FROM text_index WHERE text_index MATCH ? ORDER BY rowid", asked
            )
    part = f"start>=(h.id&{TOP})*{SPAN} AND {{0}}.start<((h.id&{TOP})+1)*{SPAN}"
    there = (
        "1"
        if certain(query)
        else f"EXISTS(SELECT 1 FROM units u WHERE u.video_id=v.id AND u.{part.format('u')} AND {line})"
        " OR EXISTS(SELECT 1 FROM json_each(x.translated) t, cues c WHERE c.video_id=v.id"
        f" AND c.target=t.key AND c.{part.format('c')} AND {cue})"
    )
    return (
        "EXISTS(SELECT 1 FROM video_index x WHERE x.video_id=v.id AND CASE WHEN x.lo IS NOT NULL THEN "
        f"{everywhere} ELSE EXISTS(SELECT 1 FROM hits h WHERE h.id>=(x.n<<{BITS}) AND h.id<=((x.n<<{BITS})|{TOP})"
        f" AND ({there})) END)"
    )
