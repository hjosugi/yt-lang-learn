"""Exercise the unpacked extension and local site against synthetic media in a temporary profile."""

import json
import os
import shutil
import subprocess
import tempfile
import threading
from pathlib import Path

from ytll import allowance, timing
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


def run(work):
    os.environ["YTLL_HOME"] = str(work)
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
    store = Store()
    store.update_settings({"ai": "off", "asr": "off"})
    seed(store, VID, "You know, let's go.", media)
    seed(store, OTHER, "I dunno, it was fun.", None)
    engine = Engine(store)
    explanations = []

    def mock_agent(name, prompt):
        assert name == "muse" and "I guess that works." in prompt
        explanations.append(name)
        return json.dumps({"hints": [[0, "見本の訳", "見本の解説", "見本の聞き取りポイント"]]})

    engine.ai = AI(mock_agent)
    allowance.check = lambda: {"busy": True, "message": "見本　再開予定 10:00"}
    server = Server(App(store, engine), 0)
    port = server.server_address[1]
    extension = shutil.copytree(ROOT / "extension", work / "extension")
    for item in extension.glob("*"):
        if item.suffix in {".js", ".json", ".html"}:
            item.write_text(item.read_text().replace("127.0.0.1:4820", f"127.0.0.1:{port}"))
    threading.Thread(target=server.serve_forever, args=(0.02,), daemon=True).start()
    try:
        subprocess.run(
            ["node", str(ROOT / "tests" / "browser.cjs"), str(port), str(work)], check=True, timeout=180
        )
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
    finally:
        server.shutdown()
        server.server_close()
        store.close()


if __name__ == "__main__":
    with tempfile.TemporaryDirectory() as scratch:
        run(Path(scratch))
    print("Browser database checks OK")
