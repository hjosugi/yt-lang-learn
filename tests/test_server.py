import http.client
import json
import threading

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
