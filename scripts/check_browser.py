"""Exercise the unpacked extension and local site against synthetic media in a temporary profile."""

import json
import os
import shutil
import subprocess
import sys
import tempfile
import threading
from contextlib import contextmanager
from pathlib import Path

from ytll import allowance, listening, timing, turns
from ytll.ai import AI
from ytll.db import Store, now
from ytll.engine import Engine
from ytll.server import App, Server
from ytll.text import Unit, Word

ROOT = Path(__file__).resolve().parents[1]
VID = "aa000000000"
OTHER = "bb000000000"


def seed(store, vid, source, path):
    store.touch_video(vid, "テスト用 " + source + " " + "a" * 45, "テスト用チャンネル", 28)
    store.set_video(vid, lang="en", source="manual:en", checked_at=now())
    units = [
        Unit(0, 2900, source),
        Unit(4500, 7100, "I mean, you know, give me a second."),
        Unit(9300, 12000, "I guess that works."),
        Unit(15600, 18000, "Kind of."),
        Unit(21000, 23200, "Thanks."),
        Unit(24000, 26000, "We're almost there."),
    ]
    store.add_units(vid, units)
    store.add_cues(vid, "ja", [(u, f"字幕の見本 {i}") for i, u in enumerate(units)], "youtube")
    if path:
        store.remember_media(vid, path)
        timing.save(
            store,
            vid,
            [
                Word(0, 900, "You"),
                Word(900, 1600, "know"),
                Word(1600, 2300, "let's"),
                Word(2300, 2900, "go"),
                Word(9300, 9700, "I"),
                Word(9700, 10500, "guess"),
                Word(10500, 11100, "that"),
                Word(11100, 12000, "works"),
            ],
            "youtube",
        )


def talk(store, vid):
    """A fast conversation of three people, as in a game: turns, voices and a danmaku-like overlap."""
    store.touch_video(vid, "話者の見本", "テスト用チャンネル", 28)
    store.set_video(vid, lang="en", source="auto:en", checked_at=now())
    lines = [
        (0, 1800, "Wait, did you see that?", "待って、今の見た？", 1),
        (1800, 2400, "No.", "いや。", 2),
        (2400, 3000, "Oh, he lagged.", "あ、ラグったな。", 3),
        (3000, 6500, "I would like to know", "私が知りたいのは、", 1),
        (
            6500,
            9000,
            "what is behind that door or how we can get it open again.",
            "あのドアの向こうに何があるのか、どうすればまた開くのか。",
            1,
        ),
        (9000, 12000, "Then open it, I will be right behind you.", "じゃあ開けて。すぐ後ろにいるから。", 2),
    ]
    units = [Unit(a, b, text) for a, b, text, _, _ in lines]
    store.add_units(vid, units)
    store.add_cues(vid, "ja", [(u, line[3]) for u, line in zip(units, lines, strict=True)], "claude:high")
    turns.save(store, vid, [1800, 2400, 3000, 9000])
    for number in (1, 2, 3):
        store.run(
            "INSERT INTO speakers(video_id,id,print,heard_ms) VALUES(?,?,x'00000000',5000)", vid, number
        )
    for start, end, _, _, number in lines:
        store.run("INSERT INTO voices VALUES(?,?,?,?)", vid, start, end, number)
    store.bump(vid)


def look(work):
    """The appearance of the subtitles, the places of the list, and the themes."""
    os.environ["YTLL_HOME"] = str(work)
    store = Store()
    store.update_settings({"ai": "off", "asr": "off", "speakers": "off"})
    talk(store, VID)
    sample(work)
    with serving(store, Engine(store), work) as port:
        node("browser-look.cjs", port, work)
        assert store.settings()["history_skip"] == ""
        assert store.settings()["theme"] == "dark"
        assert store.settings()["hermes_host"] == "nixos"
        assert store.settings()["ai"] == "off"
        assert [p["text"] for p in store.rows("SELECT text FROM phrases")] == ["No."]
        assert store.row("SELECT pos,end FROM misses m JOIN miss_ranges r ON m.id=r.miss_id") == {
            "pos": 1800,
            "end": 2400,
        }
        assert store.row("SELECT name FROM speakers WHERE id=2")["name"] == "Bob"
    store.close()


@contextmanager
def serving(store, engine, work):
    server = Server(App(store, engine), 0)
    port = server.server_address[1]
    extension = shutil.copytree(ROOT / "extension", work / "extension")
    for item in extension.glob("*"):
        if item.suffix in {".js", ".json", ".html"}:
            item.write_text(item.read_text().replace("127.0.0.1:4820", f"127.0.0.1:{port}"))
    threading.Thread(target=server.serve_forever, args=(0.02,), daemon=True).start()
    try:
        yield port
    finally:
        server.shutdown()
        server.server_close()


def node(script, port, work):
    subprocess.run(["node", str(ROOT / "tests" / script), str(port), str(work)], check=True, timeout=180)


def sample(work):
    media = work / "sample.webm"
    subprocess.run(
        [
            "ffmpeg",
            "-nostdin",
            "-loglevel",
            "error",
            "-f",
            "lavfi",
            "-i",
            "color=c=teal:size=480x270:rate=10:duration=28",
            "-f",
            "lavfi",
            "-i",
            "sine=frequency=330:duration=28",
            "-c:v",
            "libvpx",
            "-deadline",
            "realtime",
            "-c:a",
            "libopus",
            str(media),
        ],
        check=True,
    )
    return media


def flow(work):
    os.environ["YTLL_HOME"] = str(work)
    media = sample(work)
    store = Store()
    store.update_settings({"ai": "off", "asr": "off"})
    seed(store, VID, "You know, let's go.", media)
    seed(store, OTHER, "I dunno, it was fun.", None)
    today = listening.day_start(now())
    prior = listening.day_start(today - 1)
    for day in (prior, listening.day_start(prior - 1)):
        scene = listening.video_lesson(store, VID)[0]
        store.run(
            "INSERT INTO lesson_cards(key,day,video_id,data,graded) VALUES(?,?,?,?,?)",
            f"past-{day}",
            day,
            VID,
            json.dumps(scene),
            1,
        )
    engine = Engine(store)
    explanations = []

    def mock_agent(name, prompt):
        assert name == "muse" and "I guess that works." in prompt
        explanations.append(name)
        return json.dumps({"hints": [[0, "見本の訳", "見本の解説", "見本の聞き取りポイント"]]})

    engine.ai = AI(mock_agent)
    # The explanation is a fixture even on machines without the optional CLI.
    engine.ai.candidates = lambda choice: ["muse"] if choice == "muse" else []
    allowance.check = lambda: {"busy": True, "message": "見本　再開予定 10:00"}
    with serving(store, engine, work) as port:
        node("browser.cjs", port, work)
        assert explanations == ["muse"]
        assert len(store.history()) == 3
        assert store.history()[-1]["id"] == "abcde123456"
        assert store.history()[-1]["watched_ms"] == 0
        assert store.settings()["takeout"] == "off"
        assert store.history()[0]["id"] == OTHER
        assert len(store.rows("SELECT * FROM watches WHERE video_id=?", VID)) == 1
        assert len(store.rows("SELECT * FROM watches WHERE video_id=?", OTHER)) == 1
        assert len(store.rows("SELECT * FROM misses")) == 3
        assert store.row("SELECT pos FROM misses WHERE video_id=?", "abcde123456")["pos"] == 12700
        assert len(store.rows("SELECT * FROM reviews")) >= 1
        assert store.row("SELECT MAX(watched_ms) AS spent FROM watches")["spent"] < 60000
    store.close()


def capture(work):
    """Check the actual multipart upload and fallback, with no external requests."""
    import io
    import wave
    from contextlib import closing
    from email.parser import BytesParser
    from unittest.mock import patch

    import httpx

    from ytll import speech, usage

    os.environ["YTLL_HOME"] = str(work)
    (work / "openai-registered").touch()
    calls = []

    def reply(_transport, request):
        assert str(request.url) == "https://api.openai.com/v1/audio/transcriptions"
        body = b"Content-Type: " + request.headers["Content-Type"].encode() + b"\r\n\r\n" + request.read()
        parts = BytesParser().parsebytes(body).get_payload()
        fields = {
            p.get_param("name", header="content-disposition"): p.get_payload(decode=True) for p in parts
        }
        assert fields["model"] == b"gpt-transcribe" and fields["languages[]"] == b"en"
        with wave.open(io.BytesIO(fields["file"])) as stream:
            assert stream.getparams()[:4] == (1, 2, 16000, 64000)
            assert stream.readframes(64000) == b"\xff\x0f" * 64000
        calls.append(request.method)
        if len(calls) == 1:
            return httpx.Response(200, json={"text": "Remote caption."})
        return httpx.Response(429)

    class Local:
        def words(self, samples, model, lang, rate, *, fixed, live):
            assert fixed and live and lang == "en" and len(samples) == 64000
            return [Word(0, 4000, "Local caption.")], "en", 1

    with (
        closing(Store()) as store,
        patch.object(speech, "_keyring", return_value="sk-" + "x" * 32),
        patch.object(usage, "installed", return_value=[]),
        patch.object(httpx.HTTPTransport, "handle_request", reply),
    ):
        store.update_settings({"ai": "off", "asr": "off", "speakers": "off"})
        store.touch_video(VID)
        store.set_video(VID, live="is_live")
        engine = Engine(store, listener=Local())
        engine.configure_recognition(VID, {"fixed_lang": "en"})
        worker = threading.Thread(target=engine._live_loop, daemon=True)
        worker.start()
        try:
            with serving(store, engine, work) as port:
                node("browser-capture.cjs", port, work)
        finally:
            engine.stop.set()
            engine.wake()
            worker.join(5)
            engine.close()
        assert not worker.is_alive()
        assert calls == ["POST", "POST"]
        assert [(u.start, u.text) for u in store.units(VID)] == [
            (0, "Remote caption."),
            (4000, "Local caption."),
            (8000, "Local caption."),
        ]
        assert store.tuples("SELECT start FROM word_times ORDER BY start") == [(4000,), (8000,)]


PARTS = {"flow": flow, "look": look, "capture": capture}

if __name__ == "__main__":
    # Each part has its own database, server and browser profile, so they run side by side.
    if len(sys.argv) > 1:
        with tempfile.TemporaryDirectory() as scratch:
            PARTS[sys.argv[1]](Path(scratch))
        print(f"Browser and database checks OK: {sys.argv[1]}")
    else:
        started = [subprocess.Popen([sys.executable, __file__, part]) for part in PARTS]
        statuses = [process.wait() for process in started]
        sys.exit(int(any(statuses)))
