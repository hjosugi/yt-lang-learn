"""Replay delivery and scheduling races with fixed sample patterns, never a microphone."""

import random
import threading
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing

import httpx
import pytest

from ytll import speech, speech_usage
from ytll.asr import PCM_BYTES_PER_SECOND
from ytll.db import Store
from ytll.engine import Engine
from ytll.live_audio import LiveQueue, Packet
from ytll.text import Word

VIDEO = "aaaaaaaaaaa"
OTHER = "bbbbbbbbbbb"
PCM = bytes(PCM_BYTES_PER_SECOND)


@pytest.mark.parametrize(
    ("gap", "joined"), [(-151, False), (-150, True), (0, True), (150, True), (151, False)]
)
def test_merge_respects_gap_on_video_clock(gap, joined):
    queue = LiveQueue()
    queue.append(Packet(VIDEO, 0, 1.5, PCM, 0))
    queue.append(Packet(VIDEO, 1500 + gap, 1.5, PCM, 0))
    assert queue.take().pcm == (PCM * 2 if joined else PCM)
    assert len(queue) == int(not joined)


def test_random_retransmits_seeks_and_reordering_preserve_each_block_exactly_once():
    seed = 516831
    rng = random.Random(seed)
    queue = LiveQueue()
    expected = Counter()
    actual = Counter()

    def identify(p, index):
        return p.video_id, p.epoch, p.rate, p.session, index

    def drain_one():
        packet = queue.take()
        assert len(packet.pcm) <= 16 * len(PCM)
        if packet.session:
            assert len(packet.pcm) == len(PCM)
        for offset in range(0, len(packet.pcm), len(PCM)):
            index = int.from_bytes(packet.pcm[offset : offset + 2], "little")
            actual[identify(packet, index)] += 1
            assert starts[index] == packet.start + offset // len(PCM) * packet.rate * 1000, (seed, index)

    starts = {}
    video, epoch, rate, session, start = VIDEO, 0, 1.0, "", 0
    for i in range(500):
        if rng.random() < 0.18:
            video = rng.choice([VIDEO, OTHER])
            rate = rng.choice([0.25, 1, 1.5, 4])
            session = rng.choice(["", "", "test"])
            epoch += 1
            start = rng.randrange(500000)
        starts[i] = start
        p = Packet(video, start, rate, i.to_bytes(2, "little") * 16000, epoch, session)
        expected[identify(p, i)] += 1
        for _ in range(rng.randint(1, 4)):
            assert queue.append(p, str(i)) is None
        if len(queue) >= 80 or rng.random() < 0.4:
            drain_one()
        start += int(1000 * rate)
    while queue:
        drain_one()
    assert actual == expected, seed


def test_queued_retries_do_not_evict_or_rebill_other_audio():
    q = LiveQueue()
    first = Packet(VIDEO, 0, 1, PCM, 0)
    q.append(first, "first")
    for i in range(89):
        q.append(Packet(OTHER, i * 1000, 1, PCM, 0))
    for _ in range(1000):
        assert q.append(first, "first") is None
    assert q.pending_seconds(first) == 1
    assert q.append(Packet(OTHER, 89000, 1, PCM, 0)) == VIDEO
    q.discard(OTHER)
    assert q.take() is None


class Local:
    def words(self, *args, **kwargs):
        return [Word(0, 1000, "Local.")], "en", 1


@pytest.fixture
def live(tmp_path, monkeypatch):
    monkeypatch.setenv("YTLL_HOME", str(tmp_path))
    monkeypatch.setattr(speech, "_keyring", lambda _: "sk-" + "x" * 32)
    with closing(Store()) as store:
        store.touch_video(VIDEO)
        store.set_video(VIDEO, live="is_live")
        engine = Engine(store, listener=Local())
        engine.api_capture(VIDEO, "old", True)
        yield engine
        engine.close()


def test_concurrent_duplicate_delivery_and_server_restart_are_local(live, monkeypatch):
    def no_upload(*args, **kwargs):
        pytest.fail("unexpected upload after restart")

    monkeypatch.setattr(httpx, "post", no_upload)
    with ThreadPoolExecutor(8) as pool:
        list(pool.map(lambda _: live.hear(VIDEO, 0, 1, PCM, "old", "same"), range(100)))
    assert len(live._audio) == 1
    live.api_capture(VIDEO, "old", False)
    live._process_live(live._next_live())
    with closing(Store()) as db:
        new = Engine(db, listener=Local())
        new.hear(VIDEO, 1000, 1, PCM, "old", "second")
        new._process_live(new._next_live())
        new.close()
        assert [u.start for u in db.units(VIDEO)] == [0, 1000]
        assert speech_usage.usage(db)["month"]["local_seconds"] == 2


@pytest.mark.parametrize("change", ["stop", "forget", "language", "replace"])
def test_do_not_start_an_upload_after_the_user_changed_the_capture(live, monkeypatch, change):
    waiting, resume = threading.Event(), threading.Event()

    def unlock(_):
        waiting.set()
        assert resume.wait(5)
        return "sk-" + "x" * 32

    monkeypatch.setattr(speech, "_keyring", unlock)
    monkeypatch.setattr(httpx, "post", lambda *a, **k: pytest.fail("stale upload"))
    live.hear(VIDEO, 0, 1, PCM, "old")
    with ThreadPoolExecutor(1) as pool:
        job = pool.submit(live._process_live, live._next_live())
        try:
            assert waiting.wait(5)
            if change == "stop":
                live.api_capture(VIDEO, "old", False)
            elif change == "forget":
                live.forget(VIDEO)
            elif change == "language":
                live.configure_recognition(VIDEO, {"fixed_lang": "ja"})
            else:
                live.api_capture(VIDEO, "new", True)
        finally:
            resume.set()
        job.result(timeout=5)
    totals = speech_usage.usage(live.store)["today"]
    assert totals["calls"] == totals["unconfirmed"] == totals["failed"] == 0
    if change in {"forget", "language"}:
        assert not live.store.units(VIDEO)
    else:
        assert live.store.units(VIDEO)[0].text == "Local."
    if change == "forget":
        assert not live.store.video(VIDEO)


def test_forgetting_a_popped_packet_never_recreates_history(live, monkeypatch):
    monkeypatch.setattr(httpx, "post", lambda *a, **k: pytest.fail("deleted video"))
    live.hear(VIDEO, 0, 1, PCM, "old")
    packet = live._next_live()
    live.forget(VIDEO)
    live._process_live(packet)
    assert not live.store.video(VIDEO) and not live.store.rows("SELECT * FROM speech_usage")


def test_forget_after_upload_keeps_the_charge_but_never_restores_the_video(live, monkeypatch):
    def response(*args, **kwargs):
        live.forget(VIDEO)
        return httpx.Response(200, json={"text": "Too late."})

    monkeypatch.setattr(httpx, "post", response)
    live.hear(VIDEO, 0, 1, PCM, "old")
    live._process_live(live._next_live())
    usage = speech_usage.usage(live.store)["today"]
    assert usage["calls"] == 1 and not usage["unconfirmed"]
    assert not live.store.video(VIDEO) and not live.store.units(VIDEO)
    assert VIDEO not in live.status
