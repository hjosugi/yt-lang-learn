"""Daily audio totals shared by live, archive and test runs. No transcripts or audio."""

from contextlib import contextmanager
from datetime import date

from .asr import RATE

MODEL = "gpt-transcribe"
USD_PER_MINUTE = 0.0045


def cost(seconds):
    return round(seconds * USD_PER_MINUTE / 60, 13)  # preserve the cost of one 16 kHz sample


class Rejected(ValueError):
    """The service replied with an explicit error."""

    user_facing = True


@contextmanager
def upload(store, samples, *, active=None):
    """An interrupted or unreadable reply stays pending on the day the request started."""
    with store.transaction():
        day = date.today().isoformat()
        # Keyring access and waiting for another writer can both take time.
        if active is not None and not active():
            raise ValueError("送信を中止しました。")
        record(store, day, "pending", samples)

    # No transaction spans the network call. Settle only definitive responses.
    def settle(kind):
        with store.transaction():
            record(store, day, "pending", -samples, -1)
            record(store, day, kind, samples)

    try:
        yield
    except Rejected:
        settle("failed")
        raise
    else:
        settle("api")


def record(store, day, kind, samples, count=1):
    # Use sample counts, independent of playback speed and timestamp overlap.
    store.run(
        "INSERT INTO speech_usage VALUES(?,?,?,?) ON CONFLICT(day,kind) DO UPDATE SET "
        "samples=samples+excluded.samples, calls=calls+excluded.calls",
        day,
        kind,
        samples,
        count,
    )


def local(store, samples):
    if samples is not None and len(samples):
        record(store, date.today().isoformat(), "local", len(samples))


def usage(store, *, on=None):
    today = (on or date.today()).isoformat()
    rows = store.rows(
        "SELECT * FROM speech_usage WHERE day BETWEEN ? AND ? AND calls>0", today[:8] + "01", today
    )

    def period(start):
        def total(kind, field):
            return sum(r[field] for r in rows if r["day"] >= start and r["kind"] == kind)

        remote = total("api", "samples") / RATE
        return {
            "local_seconds": total("local", "samples") / RATE,
            "api_seconds": remote,
            "calls": total("api", "calls"),
            "usd": cost(remote),
            "unconfirmed": total("pending", "calls"),
            "pending_seconds": total("pending", "samples") / RATE,
            "failed": total("failed", "calls"),
        }

    return {
        "today": period(today),
        "month": period(today[:8] + "01"),
        "date": today,
        "model": MODEL,
        "usd_per_minute": USD_PER_MINUTE,
    }
