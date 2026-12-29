import http.client
import json
import os
import threading
import time
from contextlib import closing

import pytest

from ytll.db import Store
from ytll.engine import Engine
from ytll.server import EXTENSION, App, Server

VIDEO = "aaaaaaaaaaa"


@pytest.fixture
def port(tmp_path, monkeypatch):
    monkeypatch.setenv("YTLL_HOME", str(tmp_path))
    store = Store()
    engine = Engine(store)
    monkeypatch.setattr(engine, "fetch", lambda video_id, wait=False: None)
    server = Server(App(store, engine), 0)
    threading.Thread(target=server.serve_forever, args=(0.02,), daemon=True).start()
    yield server.server_address[1]
    server.shutdown()
    server.server_close()
    store.close()


def call(port, method, path, body=None, headers=None):
    connection = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
    data = json.dumps(body).encode() if isinstance(body, dict) else body
    connection.request(method, path, data, {"X-YTLL": "1"} if headers is None else headers)
    response = connection.getresponse()
    raw = response.read()
    return response.status, json.loads(raw) if response.getheader(
        "Content-Type"
    ) == "application/json" else raw


def test_watching_leaves_a_history(port):
    body = {"pos": 1000, "watched": 5000, "title": "T", "channel": "C", "duration": 60}
    status, state = call(port, "POST", f"/api/videos/{VIDEO}/watch", body)
    assert status == 200 and state["cues"] == [] and state["target"] == "ja"
    status, again = call(port, "GET", f"/api/videos/{VIDEO}?rev={state['rev']}")
    assert "cues" not in again
    assert call(port, "GET", "/api/history")[1][0]["title"] == "T"


@pytest.mark.parametrize(
    "headers",
    [
        {},
        {"X-YTLL": "1", "Origin": "https://www.youtube.com"},
        {"X-YTLL": "1", "Origin": "chrome-extension://someoneelse"},
        {"X-YTLL": "1", "Host": "evil.example:4820"},
    ],
)
def test_other_pages_are_refused(port, headers):
    assert call(port, "GET", "/api/history", headers=headers)[0] == 403
    assert call(port, "POST", "/api/settings", {"ai": "off"}, headers=headers)[0] == 403


def test_the_extension_and_the_page_are_let_in(port):
    assert call(port, "GET", "/api/ping", headers={"X-YTLL": "1", "Origin": EXTENSION})[0] == 200
    status, page = call(port, "GET", "/", headers={})
    assert status == 200 and b"<title>yt-lang-learn" in page
    assert call(port, "GET", "/icon.png", headers={})[1].startswith(b"\x89PNG")


def test_preflight_is_never_granted(port):
    assert call(port, "OPTIONS", "/api/history", headers={"Origin": "https://evil.example"})[0] >= 400


@pytest.mark.parametrize(
    ("path", "body"),
    [
        ("/api/settings", {"ai": "rm -rf"}),
        ("/api/settings", {"asr_model": "../../x"}),
        (f"/api/videos/{VIDEO}/export", {"quality": "720"}),
        (f"/api/videos/{VIDEO}/audio?start=-1&rate=1", b""),
        ("/api/phrases", {"text": " "}),
        ("/api/phrases/1", {"learning": True}),
        ("/api/review/1", {"grade": 1}),
        ("/api/phrases", b"not json"),
    ],
)
def test_bad_requests_get_a_message(port, path, body):
    status, answer = call(port, "POST", path, body)
    assert status == 400 and answer["error"]


def test_a_phrase_goes_through_review(port):
    call(port, "POST", f"/api/videos/{VIDEO}/watch", {"pos": 0})
    made = call(
        port,
        "POST",
        "/api/phrases",
        {"video_id": VIDEO, "start": 5, "end": 9, "text": "hold my own", "tr": "訳"},
    )[1]
    due = call(port, "GET", "/api/review")[1]
    assert due["count"] == 1 and due["cards"][0]["id"] == made["id"]
    assert call(port, "POST", f"/api/review/{made['id']}", {"grade": 1})[1]["interval_days"] == 1
    due = call(port, "GET", "/api/review")[1]
    assert due["count"] == 0 and due["next_at"]


def test_new_history_protocol_and_offline_import(port):
    from ytll.db import now

    t = now()
    sample = dict(
        session="example-text-1",
        seq=2,
        first=1,
        pos=4000,
        total=3200,
        started=t - 5,
        at=t,
        spans=[[800, 4000]],
        title="hello",
    )
    path = f"/api/videos/{VIDEO}"
    assert call(port, "POST", path + "/sync", sample) == (200, {"accepted": True})
    assert call(port, "POST", path + "/sync", sample) == (200, {"accepted": False})
    assert call(port, "POST", path + "/watch", sample | {"playing": True})[0] == 200
    assert call(port, "GET", "/api/history")[1][0]["times"] == 1
    assert call(port, "POST", path + "/miss", {"pos": 3300})[0] == 200
    practice = call(port, "GET", path + "/practice")[1]
    assert practice["sessions"][0]["watched_ms"] == 3200
    assert practice["cards"][0]["at"] == 3300 and not practice["offline"]
    assert call(port, "POST", path + "/clip", {"start": 0, "end": 300})[0] == 400
    assert call(port, "POST", "/api/scenes", {"query": " "})[0] == 400
    assert call(port, "POST", "/api/scenes", {"query": "hello"})[1]["scenes"] == []
    assert call(port, "POST", "/api/lesson", {})[1]["limit"] == 3
    assert call(port, "POST", "/api/lesson/grade", {"answers": [{"key": "x", "grade": True}]})[0] == 400
    assert call(port, "POST", "/api/library", {"url": "https://example.org/?v=" + VIDEO})[0] == 400
    assert (
        call(
            port,
            "POST",
            "/api/history/import",
            {"entries": [{"titleUrl": "https://youtu.be/bbbbbbbbbbb", "time": "2023-01-02T02:00:00Z"}]},
        )[1]["added"]
        == 1
    )
    assert len(call(port, "GET", "/api/history")[1]) == 2
    assert call(port, "POST", path + "/remove", {})[0] == 200
    assert not call(port, "POST", "/api/lesson", {})[1]["cards"]


def test_takeout_queues_captions_on_request_only(port):
    request = {"entries": [{"titleUrl": "https://youtu.be/aaaaaaaaaaa", "time": "2021-10-11T17:00:00Z"}]}
    assert call(port, "POST", "/api/history/import", request)[1]["added"] == 1
    assert not call(port, "GET", "/api/exports")[1]
    queued = call(port, "POST", "/api/history/import", request | {"captions": True})[1]
    assert queued["queued"] == 1 and queued["duplicates"] == 1
    assert call(port, "GET", "/api/exports")[1][0]["mode"] == "takeout"
    call(port, "POST", "/api/settings", {"takeout": "off"})
    assert call(port, "GET", "/api/exports")[1][0]["state"] == "paused"


def test_watch_ack_and_partial_caption_interval(port, monkeypatch):
    from ytll import listening, timing
    from ytll.text import Unit, Word

    path = f"/api/videos/{VIDEO}"
    assert call(port, "POST", path + "/watch?ack=1", {"pos": 500, "watched": 400}) == (200, {"ok": True})
    db = Store()
    try:
        db.set_video(VIDEO, lang="en", source="manual:en")
        db.add_units(
            VIDEO,
            [Unit(t, t + 800, word) for t, word in [(386000, "Hey."), (840000, "Wait."), (1140000, "Bye.")]],
        )
        timing.save(db, VIDEO, [Word(840000, 840600, "Wait")], "youtube")
    finally:
        db.close()
    first = call(port, "GET", path + "?near=0")[1]
    assert first["window"] == [0, 150000] and first["total"] == 3
    assert [c["text"] for c in first["cues"]] == ["Hey."]
    second = call(port, "GET", path + "?near=840000")[1]
    assert second["window"] == [750000, 990000]
    assert second["cues"][0]["words"] == [[840000, 840600, 0, 4]]
    assert "cues" not in call(port, "GET", path + f"?near=840000&rev={second['rev']}")[1]
    assert len(call(port, "GET", path)[1]["cues"]) == 3

    def forbidden(*args):
        pytest.fail("opening a transcript should not generate lesson cards")

    monkeypatch.setattr(listening, "video_lesson", forbidden)
    for mode in ("read", "visits"):
        data = call(port, "GET", path + "/practice?view=" + mode)[1]
        assert data["visits"] == 1 and not data["cards"] and data["muse"] == ""
    assert call(port, "GET", "/api/library")[1]["summary"]["spent"] == 400
    assert call(port, "GET", path + "/reader?at=840500")[1]["index"] == 1
    for script in ("timing", "reader", "player", "phrases", "scenes"):
        assert call(port, "GET", f"/{script}.js", headers={})[0] == 200


def test_phrase_page_is_bounded_searchable_and_keeps_due_dates(port):
    from urllib.parse import quote

    from ytll.db import now

    base = "/api/phrases"
    path = base + "?view=page"
    call(port, "POST", f"/api/videos/{VIDEO}/watch", {"title": "A Stream"})
    db = Store()
    try:
        for i in range(45):
            db.run(
                "INSERT INTO phrases(video_id,start,end,text,tr,context,note,learning,due_at,created_at) VALUES(?,?,?,?,?,?,?,?,?,?)",
                VIDEO,
                i * 2000,
                i * 2000 + 1000,
                f"word {i}",
                "訳",
                f"Word {i}?",
                "100%" if i == 30 else "記録",
                int(i != 1),
                now() + 86400 if i < 10 else now() - 86400,
                now(),
            )
    finally:
        db.close()
    first = call(port, "GET", path)[1]
    assert first["counts"] == dict(learning=44, total=45, due=35, waiting=1)
    assert first["scope"] == "learning" and len(first["items"]) == 20
    latest = call(port, "GET", path + "&offset=400")[1]
    assert latest["offset"] == 40 and len(latest["items"]) == 4
    due = call(port, "GET", path + "&scope=due")[1]
    assert len(due["items"]) == 20 and all(p["due_at"] <= due["now"] for p in due["items"])
    match = call(port, "GET", path + "&q=" + quote("100%"))[1]["items"]
    assert len(match) == 1 and match[0]["text"] == "word 30"
    assert call(port, "GET", path + "&q=" + quote("sTReaM"))[1]["counts"]["total"] == 45
    assert call(port, "GET", path + "&scope=waiting")[1]["items"][0]["text"] == "word 1"
    assert call(port, "GET", path + "&scope=invalid")[0] == 400
    assert call(port, "GET", path + "&q=" + "q" * 161)[0] == 400
    assert call(port, "POST", base + f"/{match[0]['id']}", {"note": "試し", "tr": "新しい訳"})[0] == 200
    saved = call(port, "GET", path + "&q=" + quote("試し"))[1]["items"][0]
    assert saved["tr"] == "新しい訳" and saved["due_at"] == match[0]["due_at"]
    assert len(call(port, "GET", base)[1]) == 45


def test_browser_closing_between_requests_is_normal():
    from unittest.mock import Mock

    from ytll.server import Handler

    handler = Handler.__new__(Handler)
    handler.close_connection = False
    handler.rfile = Mock()
    handler.rfile.readline.side_effect = ConnectionResetError("closed while idle")
    handler.handle_one_request()
    assert handler.close_connection
    handler.rfile.readline.side_effect = OSError("unexpected")
    with pytest.raises(OSError, match="unexpected"):
        handler.handle_one_request()


def test_a_language_left_out_gets_subtitles_but_no_history(port):
    body = {"pos": 1000, "watched": 5000, "playing": True, "title": "T", "channel": "C", "duration": 60}
    with closing(Store()) as store:
        store.touch_video(VIDEO, "T")
        store.set_video(VIDEO, lang="ja", source="auto:ja", checked_at=1)
    call(port, "POST", "/api/settings", {"history_skip": "ja"})
    at = int(time.time())
    view = {"session": "view-0001", "seq": 1, "started": at, "at": at, "first": 0, "total": 5000, "spans": []}
    status, state = call(port, "POST", f"/api/videos/{VIDEO}/watch", body | view)
    assert status == 200 and "cues" in state
    assert call(port, "POST", f"/api/videos/{VIDEO}/sync", body | view)[1] == {"accepted": False}
    assert call(port, "GET", "/api/history")[1] == []
    call(port, "POST", "/api/settings", {"history_skip": ""})
    call(port, "POST", f"/api/videos/{VIDEO}/watch", body | view)
    assert [v["id"] for v in call(port, "GET", "/api/history")[1]] == [VIDEO]


def test_the_page_knows_the_theme_before_it_is_painted(port):
    assert b'data-theme="auto"' in call(port, "GET", "/")[1]
    assert call(port, "POST", "/api/settings", {"theme": "blue"})[0] == 400
    call(port, "POST", "/api/settings", {"theme": "dark"})
    assert b'data-theme="dark"' in call(port, "GET", "/")[1]


def test_phrases_go_to_hermes_and_git(port, tmp_path, monkeypatch):
    folder = tmp_path / "bin"
    folder.mkdir()
    program = folder / "hermes"
    program.write_text('#!/bin/sh\necho "$@" > "$0.args"\ncat > "$0.text"\n')
    program.chmod(0o755)
    monkeypatch.setenv("PATH", f"{folder}:{os.environ['PATH']}")
    for key in ("AUTHOR", "COMMITTER"):
        monkeypatch.setenv(f"GIT_{key}_NAME", "見本")
        monkeypatch.setenv(f"GIT_{key}_EMAIL", "sample@example.com")
    call(port, "POST", f"/api/videos/{VIDEO}/watch", {"pos": 0, "title": "T"})
    phrase = {"video_id": VIDEO, "start": 61000, "end": 63000, "text": "no shot", "tr": "ありえない"}
    made = call(port, "POST", "/api/phrases", phrase)[1]["id"]
    assert call(port, "POST", "/api/hermes/send", {"ids": []})[0] == 400
    assert call(port, "POST", "/api/hermes/send", {"ids": [made]})[1] == {"sent": 1}
    assert (folder / "hermes.args").read_text().strip() == "send --to telegram --file -"
    assert (folder / "hermes.text").read_text() == f"no shot\nありえない\nhttps://youtu.be/{VIDEO}?t=60"
    call(port, "POST", "/api/settings", {"hermes_to": "telegram; rm"})
    assert call(port, "POST", "/api/hermes/send", {"ids": [made]})[0] == 400

    ssh = folder / "ssh"  # what the other machine runs is the last word, read by its shell
    ssh.write_text('#!/bin/sh\necho "$@" > "$0.args"\nfor last; do :; done\nexec sh -c "$last"\n')
    ssh.chmod(0o755)
    for host in ("-oProxyCommand=x", "a b", "a;b", "-x@nixos"):
        assert call(port, "POST", "/api/settings", {"hermes_host": host})[0] == 400
    call(port, "POST", "/api/settings", {"hermes_host": "nixos", "hermes_to": "discord:$(id)"})
    assert call(port, "POST", "/api/hermes/send", {"ids": [made]})[1] == {"sent": 1}
    assert "-- nixos hermes send" in (folder / "ssh.args").read_text()
    assert (folder / "hermes.args").read_text().strip() == "send --to discord:$(id) --file -"
    assert (folder / "hermes.text").read_text().startswith("no shot\n")
    program.write_text("#!/bin/sh\necho 'hermes send: Unknown platform' >&2\nexit 1\n")
    assert "Unknown platform" in call(port, "POST", "/api/hermes/send", {"ids": [made]})[1]["error"]
    ssh.write_text("#!/bin/sh\necho 'No route to host' >&2\nexit 255\n")
    status, answer = call(port, "POST", "/api/hermes/send", {"ids": [made]})
    assert status == 400 and "nixos に SSH" in answer["error"] and "No route" in answer["error"]

    assert call(port, "GET", "/api/connections")[1]["git"]["ready"] is False
    assert "フォルダー" in call(port, "POST", "/api/git/sync", {})[1]["error"]
    call(port, "POST", "/api/settings", {"git_dir": str(tmp_path / "notes")})
    assert call(port, "POST", "/api/git/sync", {})[1]["committed"] is True
    assert call(port, "GET", "/api/connections")[1]["git"]["ready"] is True
