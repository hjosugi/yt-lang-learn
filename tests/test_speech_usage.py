"""Meter the same database from a CLI and a live worker, including month rollover."""

import random
import sqlite3
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from datetime import date

import pytest

from ytll import speech_usage as meter
from ytll.db import Store


def test_midnight_during_upload_and_crash_after_send(tmp_path, monkeypatch):
    class Clock(date):
        @classmethod
        def today(cls):
            return day

    monkeypatch.setattr(meter, "date", Clock)
    day = december = date(2026, 12, 31)
    path = tmp_path / "history.db"
    with closing(Store(path)) as db, closing(Store(path)) as reader:
        with meter.upload(db, 16000):
            # The second connection can read and write while the first awaits a response.
            assert meter.usage(reader)["today"]["pending_seconds"] == 1
            day = date(2027, 1, 1)
            meter.local(reader, bytes(32000))
        assert meter.usage(reader)["month"]["calls"] == 0
        assert meter.usage(reader, on=december)["month"]["calls"] == 1
        with pytest.raises(KeyboardInterrupt), meter.upload(db, 48000):
            raise KeyboardInterrupt()
    with closing(Store(path)) as restored:
        m = meter.usage(restored)["month"]
        assert m["calls"] == m["usd"] == m["failed"] == 0
        assert m["local_seconds"] == 2 and m["unconfirmed"] == 1 and m["pending_seconds"] == 3
        assert meter.usage(restored, on=december)["month"]["unconfirmed"] == 0


def test_usage_settlement_is_atomic_when_writing_the_final_total_fails(tmp_path):
    with closing(Store(tmp_path / "history.db")) as db:
        db.run("""CREATE TRIGGER cannot_save BEFORE INSERT ON speech_usage
                  WHEN NEW.kind='api' BEGIN SELECT RAISE(ABORT,'full'); END""")

        with pytest.raises(sqlite3.IntegrityError, match="full"), meter.upload(db, 64000):
            pass
        totals = meter.usage(db)["today"]
        assert totals["pending_seconds"] == 4 and totals["calls"] == 0 and totals["unconfirmed"] == 1


def test_concurrent_randomized_accounting_matches_sample_totals_after_restart(tmp_path, monkeypatch):
    class Clock(date):
        @classmethod
        def today(cls):
            return cls(2026, 12, 31)

    monkeypatch.setattr(meter, "date", Clock)
    seed = 20261231
    rng = random.Random(seed)
    path = tmp_path / "history.db"
    jobs = [
        (
            rng.choice(["local", "api", "failed", "pending"]),
            rng.choice([1, 16000, 64000, 63999, rng.randrange(1, 160000)]),
        )
        for _ in range(300)
    ]

    def run(part):
        with closing(Store(path)) as db:
            for kind, samples in part:
                if kind == "local":
                    meter.local(db, bytes(samples))
                    continue
                try:
                    with meter.upload(db, samples):
                        if kind == "failed":
                            raise meter.Rejected()
                        if kind == "pending":
                            raise TimeoutError()
                except (meter.Rejected, TimeoutError):
                    pass

    with closing(Store(path)) as db:
        meter.local(db, [])
        meter.local(db, None)
        assert not db.rows("SELECT * FROM speech_usage")
    with ThreadPoolExecutor(4) as pool:
        list(pool.map(run, [jobs[i::4] for i in range(4)]))
    with closing(Store(path)) as db:
        summary = meter.usage(db)
        assert summary["today"] == summary["month"]
        for name in ("local", "api", "pending", "failed"):
            values = [n for k, n in jobs if k == name]
            result = db.row("SELECT samples,calls FROM speech_usage WHERE kind=?", name)
            assert result == {"calls": len(values), "samples": sum(values)}, (seed, name)
            if name != "failed":
                assert summary["today"][name + "_seconds"] == sum(values) / 16000
        assert summary["month"]["usd"] == pytest.approx(
            sum(n for k, n in jobs if k == "api") * 0.0045 / 960000
        )
        assert db.tuples("PRAGMA quick_check") == [("ok",)]
