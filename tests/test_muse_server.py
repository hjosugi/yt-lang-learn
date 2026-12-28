"""Exercise the public MCP stdio transport in an isolated library."""

import asyncio
import json
import os
import shutil
import subprocess
import sys
from contextlib import closing

from mcp import ClientSession
from mcp.client.stdio import StdioServerParameters, stdio_client

from ytll.db import Store, now
from ytll.text import Unit

VID = "aaaaaaaaaaa"


def test_muse_session(tmp_path, monkeypatch):
    monkeypatch.setenv("YTLL_HOME", str(tmp_path))
    with closing(Store()) as store:
        store.touch_video(VID, "Sample", "Source", 20)
        store.set_video(VID, lang="en", source="manual:en", checked_at=now())
        units = [
            Unit(300 + 2500 * i, 1300 + 2500 * i, t)
            for i, t in enumerate(["You know, it helps.", "Why?", "I'm gonna try."])
        ]
        store.add_units(VID, units)
        store.add_cues(VID, "ja", [(u, "見本") for u in units], "youtube")
        store.save_video(VID)
        store.update_settings({"daily": 2})
        src = tmp_path / "sample.mkv"

        async def run():
            server = StdioServerParameters(
                command=sys.executable,
                args=["-m", "ytll", "mcp"],
                env={"YTLL_HOME": str(tmp_path), "PATH": os.environ["PATH"], "SDL_AUDIODRIVER": "dummy"},
            )
            async with stdio_client(server) as streams, ClientSession(*streams) as client:
                await client.initialize()
                names = {t.name: t.annotations for t in (await client.list_tools()).tools}
                assert set(names) == {
                    "ytll_next",
                    "ytll_play",
                    "ytll_answer",
                    "ytll_grade",
                    "ytll_library",
                    "ytll_phrases",
                    "ytll_save_phrase",
                }
                assert names["ytll_answer"].readOnlyHint and not names["ytll_grade"].readOnlyHint

                async def ok(name, **args):
                    value = await client.call_tool(name, args)
                    assert not value.isError, value.content
                    return value.structuredContent or json.loads(value.content[0].text)

                saved = {"text": "no shot", "translation": "ありえない"}
                assert await ok("ytll_save_phrase", **saved) == {"saved": True}
                assert await ok("ytll_save_phrase", **saved) == {"saved": False}
                found = await ok("ytll_phrases", query="ありえ")
                assert found["total"] == 1 and found["phrases"][0]["text"] == "no shot"
                assert (await client.call_tool("ytll_phrases", {"scope": "secret"})).isError
                store.run("DELETE FROM phrases")  # the lesson below has its own

                assert (await ok("ytll_library", query="Sample"))["videos"] == [
                    {"video_id": VID, "title": "Sample"}
                ]
                front = await ok("ytll_next")
                assert front["remaining"] == 2 and not front["offline"]
                assert set(front) == {"remaining", "key", "offline", "url", "stop_seconds"}
                key = front["key"]
                fallback = await ok("ytll_play", key=key)
                assert not fallback["played"] and VID in fallback["url"]
                answer = await ok("ytll_answer", key=key)
                assert answer["line"] in [u.text for u in units] and answer["translation"] == "見本"
                assert (await ok("ytll_next", video_id=VID))["key"] == "1"
                assert (await ok("ytll_answer", video_id=VID, key="1"))["line"] == answer["line"]
                for query in (
                    {"key": key, "grade": True},
                    {"key": "1", "grade": 1},
                    {"key": key, "grade": 3},
                ):
                    assert (await client.call_tool("ytll_grade", query)).isError
                assert not store.rows("SELECT * FROM reviews")
                assert (await ok("ytll_grade", key=key, grade=2))["recorded"] == 1
                assert (await ok("ytll_grade", key=key, grade=2))["recorded"] == 0
                assert (await client.call_tool("ytll_grade", {"key": key, "grade": 0})).isError
                if shutil.which("ffmpeg") and shutil.which("ffplay"):
                    subprocess.run(
                        [
                            "ffmpeg",
                            "-nostdin",
                            "-loglevel",
                            "error",
                            "-f",
                            "lavfi",
                            "-i",
                            "sine=frequency=440:duration=8",
                            "-c:a",
                            "pcm_s16le",
                            str(src),
                        ],
                        check=True,
                    )
                    store.remember_media(VID, src)
                    assert (await ok("ytll_next"))["offline"]
                    assert (await ok("ytll_play", key=key, slow=True))["speed"] == 0.8
                final = await ok("ytll_next")
                assert final["remaining"] == 1 and final["key"] != key
                assert (await ok("ytll_grade", key=final["key"], grade=0))["recorded"] == 1
                assert (await ok("ytll_next")) == {"remaining": 0, "waiting": 0}
                assert (await ok("ytll_next", video_id=VID))["remaining"] == 2

        asyncio.run(run())
        assert len(store.rows("SELECT * FROM reviews")) == 2
        assert not store.rows("SELECT * FROM watches")


def test_interactive_study_uses_only_fresh_folder_and_video_id(monkeypatch, tmp_path):
    from ytll import cli

    monkeypatch.setenv("YTLL_HOME", str(tmp_path))
    monkeypatch.setenv("META_API_KEY", "unused")
    monkeypatch.setattr("ytll.allowance.check", lambda: {"busy": False})
    monkeypatch.setattr(shutil, "which", lambda name: "/path/to/muse")
    seen = []

    def fake(argv, cwd, env, check):
        seen.append((cwd, argv))
        assert not any(cwd.iterdir())
        assert "META_API_KEY" not in env
        assert "--disable-shell" in argv and "--disable-write" in argv
        assert "--no-session-log" in argv and "--disable-approval" not in argv
        assert VID in argv[-1] and "special" not in argv[-1]
        return subprocess.CompletedProcess(argv, 0)

    monkeypatch.setattr(subprocess, "run", fake)
    assert cli.main(["study"]) == 0
    assert not seen
    with closing(Store()) as store:
        store.touch_video(VID, "special title")
        store.set_video(VID, lang="en", source="manual:en", checked_at=now())
        store.add_units(VID, [Unit(1000, 2000, "You know, special!")])
        store.save_video(VID)
    assert cli.main(["study", "--video", VID]) == 0
    assert len(seen) == 1 and not seen[0][0].exists()
    monkeypatch.setattr("ytll.allowance.check", lambda: {"busy": True, "message": "利用枠"})
    opened = []
    monkeypatch.setattr("ytll.launch.open_browser", opened.append)
    assert cli.main(["study", "--video", VID]) == 0
    assert len(seen) == 1 and opened == ["http://127.0.0.1:4820/#practice/" + VID]
