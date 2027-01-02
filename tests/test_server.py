import http.client
import json
import os
import socket
import threading
import time
from contextlib import closing

import pytest

from ytll.db import Store, now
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
    status, health = call(port, "GET", "/api/health")
    assert status == 200 and health["app"] == "ytll" and set(health) == {"app", "version"}
    assert call(port, "GET", "/api/health", headers={})[0] == 403
    assert call(port, "GET", "/connection.js", headers={})[0] == 200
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
    assert call(port, "POST", "/api/lesson", {"date": "unknown"})[0] == 400
    assert call(port, "GET", "/api/library?storage=bad")[0] == 400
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
    preview = call(port, "POST", "/api/hermes/preview", {"ids": [made]})[1]
    assert f"https://youtu.be/{VIDEO}?t=60" in preview["message"]
    assert call(port, "POST", "/api/hermes/send", {"ids": [made], "message": "old"})[0] == 400
    assert not (folder / "hermes.args").exists()
    assert call(port, "POST", "/api/hermes/send", {"ids": [made], **preview})[1] == {"sent": 1}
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
    assert "送り先" in call(port, "POST", "/api/hermes/send", {"ids": [made]})[1]["error"]
    ssh.write_text("#!/bin/sh\necho 'No route to host' >&2\nexit 255\n")
    status, answer = call(port, "POST", "/api/hermes/send", {"ids": [made]})
    assert status == 400 and "nixos に SSH" in answer["error"] and "No route" not in answer["error"]

    assert call(port, "GET", "/api/connections")[1]["git"]["ready"] is False
    assert "フォルダー" in call(port, "POST", "/api/git/sync", {})[1]["error"]
    call(port, "POST", "/api/settings", {"git_dir": str(tmp_path / "notes")})
    assert call(port, "POST", "/api/git/sync", {})[1]["committed"] is True
    assert call(port, "GET", "/api/connections")[1]["git"]["ready"] is True


def test_test_translation_applies_only_a_verified_choice(port, monkeypatch):
    from ytll import ai, preflight

    monkeypatch.setattr(preflight, "readiness", lambda name: "signed_in")
    monkeypatch.setattr(preflight.shutil, "which", lambda name: name)
    path = "/api/translation/test"
    choices = {"ai": "codex", "codex_model": "gpt-6.3-astra", "codex_effort": "low"}
    before = call(port, "GET", "/api/ping")[1]["settings"]

    def fake(provider, prompt, level, *, timeout, settings):
        assert provider == "codex" and "umbrella" in prompt
        assert settings["codex_model"] == choices["codex_model"] and settings["codex_effort"] == "low"
        return json.dumps({"c": [[0, 0, "I left my umbrella on the train.", "電車に傘を忘れた。"]]})

    monkeypatch.setattr(ai, "run_cli", lambda *a, **kw: "{}")
    assert call(port, "POST", path, choices)[0] == 400
    assert call(port, "GET", "/api/ping")[1]["settings"] == before
    monkeypatch.setattr(ai, "run_cli", fake)
    assert call(port, "POST", path, choices | {"codex_model": "unknown"})[0] == 400
    assert call(port, "POST", path, choices | {"codex_effort": "invalid"})[0] == 400
    status, done = call(port, "POST", path, choices)
    assert status == 200 and done["settings"]["ai"] == "codex" and "傘" in done["last"]["translation"]
    path = "/api/translation/status"
    assert call(port, "POST", path, choices)[1]["last"] == done["last"]
    assert not call(port, "POST", path, choices | {"codex_effort": "medium"})[1]["last"]
    assert not call(port, "GET", "/api/history")[1]


def test_manual_complete_can_be_cancelled_separately(port):
    video = f"/api/videos/{VIDEO}"
    call(port, "POST", video + "/complete", {})
    assert call(port, "GET", "/api/exports")[1][0]["mode"] == "full"
    assert call(port, "POST", video + "/cancel", {"mode": "full"})[0] == 200
    assert not call(port, "GET", "/api/exports")[1]


def test_local_model_required_and_only_for_supported_pair(port, monkeypatch):
    from ytll import localmt

    monkeypatch.setattr(localmt, "installed", lambda: False)
    local = {"ai": "local"}
    assert call(port, "POST", "/api/translation/status", local)[1]["state"] == {"local": "missing"}
    assert call(port, "POST", "/api/translation/test", local)[0] == 400
    call(port, "POST", "/api/settings", {"learning": "fr"})
    assert call(port, "POST", "/api/translation/status", local)[0] == 400


def test_clear_history_languages_then_keep_english_only(tmp_path):
    with closing(Store(tmp_path / "db")) as store:
        store.update_settings({"history_skip": "*"})
        assert all(not store.keeps_history({"lang": lang}) for lang in ["en", "und", "", "sv"])
        store.update_settings({"history_skip": "en,*"})
        assert store.keeps_history({"lang": "en-US"})
        assert all(not store.keeps_history({"lang": lang}) for lang in ["ja", "und", "", "sv"])


def test_older_bookmarks_and_status_survive_changing_tabs(port):
    path = f"/api/videos/{VIDEO}"
    call(port, "POST", path + "/watch", {"title": "Long video"})
    with closing(Store()) as db:
        for i in range(260):
            db.run(
                "INSERT INTO phrases(video_id,start,end,text,created_at,due_at) VALUES(?,?,?,?,?,0)",
                VIDEO,
                i,
                i + 1,
                f"phrase {i}",
                i,
            )
    panel = call(port, "GET", "/api/phrases?view=panel&offset=250")[1]
    assert panel["count"] == 260 and len(panel["items"]) == 10
    assert panel["items"][-1]["text"] == "phrase 0"
    marks = call(port, "GET", "/api/phrases?view=marks&video=" + VIDEO)[1]
    assert {row["start"]: row["source"] for row in marks} == {i: f"phrase {i}" for i in range(260)}
    mark = call(port, "POST", path + "/miss", {"pos": 5000, "end": 8000})[1]
    overlay = "/api/phrases?view=marks&include=misses&video=" + VIDEO
    assert call(port, "GET", overlay)[1] == {"phrases": marks, "misses": [5000]}
    with closing(Store()) as db:
        db.run("INSERT INTO resolved_misses VALUES(?,?)", mark["id"], now())
    assert call(port, "GET", overlay)[1]["misses"] == []
    call(port, "POST", path + "/retry", {})
    assert call(port, "GET", path + "/practice?view=read")[1]["caption_job"]["state"] == "waiting"
    call(port, "POST", path + "/cancel", {"mode": "captions"})
    assert call(port, "GET", path + "/practice?view=practice")[1]["caption_job"]["state"] == "cancelled"


def test_preview_in_learning_language_survives_failed_change(port, monkeypatch):
    from ytll import ai, preflight

    monkeypatch.setattr(preflight, "readiness", lambda name: "signed_in")
    monkeypatch.setattr(preflight.shutil, "which", lambda name: name)
    call(port, "POST", "/api/settings", {"learning": "fr"})
    path = "/api/translation/test"
    sample = preflight.SAMPLES["fr"]

    def fake(provider, prompt, level, *, timeout, settings):
        assert sample in prompt
        if provider == "claude":
            raise ai.AIError("login")
        return json.dumps({"c": [[0, 0, sample, "傘を忘れた"]]})

    monkeypatch.setattr(ai, "run_cli", fake)
    assert call(port, "POST", path, {"ai": "codex"})[0] == 200
    assert call(port, "POST", path, {"ai": "claude"})[0] == 400
    result = call(port, "GET", "/api/ping")[1]
    assert result["settings"]["ai"] == "codex" and result["translation_check"]["provider"] == "codex"
    call(port, "POST", "/api/settings", {"learning": "en"})
    assert call(port, "GET", "/api/ping")[1]["translation_check"] is None


def test_preflight_checks_login_without_running_a_model(monkeypatch):
    from subprocess import CompletedProcess

    from ytll import preflight

    monkeypatch.setattr(preflight.shutil, "which", lambda name: name)
    seen = []

    def run(args, **options):
        seen.append(args)
        if args[0] == "claude":
            return CompletedProcess(args, 0, '{"loggedIn":false}')
        assert "OPENAI_API_KEY" not in options["env"]
        return CompletedProcess(args, 0, "")

    monkeypatch.setenv("OPENAI_API_KEY", "not-used")
    monkeypatch.setattr(preflight.subprocess, "run", run)
    assert preflight.readiness("claude") == "login"
    assert preflight.readiness("codex") == "signed_in"
    assert seen == [["claude", "auth", "status", "--json"], ["codex", "login", "status"]]


def test_preflight_auto_reports_the_actual_translator(port, monkeypatch):
    from ytll import ai, preflight

    tried = []

    def answer(provider, *args, **kwargs):
        tried.append(provider)
        if provider == "claude":
            raise ai.AIError("limit")
        return json.dumps({"c": [[0, 0, preflight.SAMPLES["en"], "電車に傘を忘れました。"]]})

    monkeypatch.setattr(preflight.shutil, "which", lambda name: name)
    monkeypatch.setattr(ai, "run_cli", answer)
    status, result = call(port, "POST", "/api/translation/test", {"ai": "auto"})
    assert status == 200 and tried == ["claude", "codex"]
    assert result["last"]["provider"] == "codex"
    assert call(port, "GET", "/api/ping")[1]["translation_check"]["provider"] == "codex"


def test_usage_only_queries_requested_provider(port, monkeypatch):
    from ytll import usage

    calls = []

    def limits(name):
        calls.append(name)
        return {"rateLimits": {"primary": {"usedPercent": 22, "windowDurationMins": 10080}}}

    monkeypatch.setattr(usage, "_rpc", limits)
    monkeypatch.setattr(usage, "installed", lambda: ["codex"])
    assert call(port, "GET", "/api/usage")[1]["installed"] == ["codex"]
    assert call(port, "GET", "/usage.js")[0] == 200
    call(port, "POST", "/api/settings", {"ai": "off"})
    translation = call(port, "GET", "/api/usage")[1]["translation"]
    assert translation["ai"] == "off" and "git_dir" not in translation
    for provider in ("local", "off", "other", None, ["codex"]):
        assert call(port, "POST", "/api/usage", {"provider": provider})[0] == 400
    assert calls == []
    status, result = call(port, "POST", "/api/usage", {"provider": "codex"})
    assert status == 200 and result["windows"] == [{"label": "週間", "used": 22, "reset": None}]
    assert calls == ["codex"]


def test_subtitle_destinations(port, tmp_path, monkeypatch):
    from pathlib import Path

    from ytll.text import Unit

    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("YTLL_VIDEOS", str(tmp_path / "既定"))
    with closing(Store()) as store:
        store.touch_video(VIDEO, "Test/../", "Example", 60)
        store.set_video(VIDEO, lang="en")
        store.add_units(VIDEO, [Unit(0, 1000, "Good morning.")])
    endpoint = f"/api/videos/{VIDEO}/text"
    assert call(port, "GET", endpoint)[1]["text"].endswith("Good morning.\n\n")
    assert not (tmp_path / "既定").exists()
    output = tmp_path / "字幕 1"
    values = {"subtitle_dir": "~/字幕 1", "video_dir": "~/movies", "video_drive": "on", "video_keep_days": 14}
    status, settings = call(port, "POST", "/api/settings", values)
    assert status == 200 and settings["subtitle_dir"] == str(output)
    assert not settings["git_dir"] and settings["video_dir"] == str(tmp_path / "movies")
    assert call(port, "POST", endpoint, {"folder": "/old/path"})[0] == 400
    for kind in ("vtt", "txt", "srt"):
        status, data = call(port, "POST", endpoint + "?format=" + kind, {})
        assert status == 200
        path = Path(data["path"])
        assert path.parent == output and path.suffix == "." + kind and "Good morning." in path.read_text()
    repeat = call(port, "POST", endpoint, {})[1]
    assert repeat["name"].endswith(" (1).srt") and path.exists()
    assert call(port, "POST", endpoint + "?format=vtt&lines=target", {})[0] == 400
    assert call(port, "POST", endpoint + "?format=json", {})[0] == 400
    for change in (
        {"subtitle_dir": "relative"},
        {"video_dir": str(path)},
        {"video_keep_days": -1},
        {"video_keep_days": True},
        {"video_drive": "yes"},
    ):
        assert call(port, "POST", "/api/settings", change)[0] == 400
    assert call(port, "GET", "/api/ping")[1]["settings"]["subtitle_dir"] == str(output)
    call(port, "POST", "/api/settings", {"subtitle_dir": ""})
    assert Path(call(port, "POST", endpoint, {})[1]["path"]).parent == tmp_path / "既定"


def test_video_export_uses_selected_destination_and_queues_only_when_enabled(port, tmp_path, monkeypatch):
    from ytll import server

    with closing(Store()) as store:
        store.touch_video(VIDEO, "Test", "Example", 60)
    folder = tmp_path / "動画"
    values = {"video_dir": str(folder), "video_drive": "on", "video_keep_days": 7}
    assert call(port, "POST", "/api/settings", values)[0] == 200
    endpoint = f"/api/videos/{VIDEO}/export"
    for stale in ({"folder": "/old/path"}, {"drive": "off"}, {"days": 0}):
        assert call(port, "POST", endpoint, stale)[0] == 400

    def make(video, cues, dest, **kwargs):
        assert dest == folder
        path = dest / ("section.mp4" if kwargs["section"] else "full.mkv")
        kwargs["check"](saving=True)
        path.write_bytes(b"sample")
        return path

    monkeypatch.setattr(server, "make_video", make)
    for fragment in (True, False):
        if not fragment:
            assert call(port, "POST", "/api/settings", {"video_drive": "off"})[0] == 200
        params = {"folder": str(folder), "end": 5000 if fragment else 0}
        assert call(port, "POST", endpoint, params)[0] == 200
        for _ in range(100):
            if call(port, "GET", "/api/exports")[1][0]["state"] == "done":
                break
            time.sleep(0.01)
        else:
            pytest.fail("export did not finish")
    files = call(port, "GET", "/api/exports/drive")[1]
    assert len(files) == 1 and files[0]["path"] == str(folder / "section.mp4")
    assert not files[0]["enabled"] and not files[0]["expires"]
    assert (folder / "full.mkv").exists()


def test_recognition_per_video_survives_restart_and_rejects_invalid_input(port, tmp_path):
    path = f"/api/videos/{VIDEO}/recognition"
    assert call(port, "POST", path, {"speaker_count": 3})[0] == 400
    for vid in [VIDEO, "bbbbbbbbbbb"]:
        call(port, "POST", f"/api/videos/{vid}/watch", {"pos": 0, "duration": 600})
    for bad in [None, -1, 25, 2.5, "2", True]:
        assert call(port, "POST", path, {"fixed_lang": "ja", "speaker_count": bad})[0] == 400
    for bad in [None, "zz", [], 1]:
        assert call(port, "POST", path, {"fixed_lang": bad})[0] == 400
    before = call(port, "GET", path)[1]
    assert before["fixed_lang"] == ""
    saved = call(port, "POST", path, {"fixed_lang": "en", "speaker_count": 2})[1]
    assert saved["rebuilding"] and saved["rev"] > before["rev"]
    assert not call(port, "POST", path, {"fixed_lang": "en"})[1]["rebuilding"]
    with closing(Store(tmp_path / "ytll.db")) as reopened:
        assert reopened.video(VIDEO)["fixed_lang"] == "en" and reopened.video(VIDEO)["speaker_count"] == 2
        assert (
            not reopened.video("bbbbbbbbbbb")["fixed_lang"]
            and not reopened.video("bbbbbbbbbbb")["speaker_count"]
        )
    assert call(port, "POST", path, {"speaker_count": 0})[1]["fixed_lang"] == "en"


def test_speech_consent_is_extension_only_and_not_a_saved_setting(port, monkeypatch):
    path = f"/api/videos/{VIDEO}/speech"
    body = {"session": "7" * 36, "start": True}
    headers = {"X-YTLL": "1", "Origin": EXTENSION}
    assert call(port, "POST", path, body, headers)[0] == 400
    monkeypatch.setattr("ytll.speech.registered", lambda: True)
    assert call(port, "POST", path, body)[0] == 400
    assert call(port, "POST", path, body, headers) == (200, {"ok": True})
    assert call(port, "POST", path, {**body, "start": False}, headers)[0] == 200
    assert call(port, "GET", "/api/usage/speech")[1]["month"]["calls"] == 0
    assert call(port, "GET", "/api/ping")[1]["speech_api"] is True


@pytest.mark.parametrize("bad_audio", [b"", b"x", b"\x01\x00\x02"])
def test_incomplete_pcm_is_not_queued(port, bad_audio):
    status, _ = call(port, "POST", f"/api/videos/{VIDEO}/audio?start=0", bad_audio)
    assert status == 400


def test_truncated_body_on_client_disconnect_does_not_queue_partial_audio(port, monkeypatch):
    received = []
    monkeypatch.setattr(Engine, "hear", lambda *args: received.append(args))
    with closing(http.client.HTTPConnection("127.0.0.1", port, timeout=5)) as client:
        client.request(
            "POST",
            f"/api/videos/{VIDEO}/audio?start=0",
            bytes(32000),
            {"X-YTLL": "1", "Content-Length": "64000"},
        )
        client.sock.shutdown(socket.SHUT_WR)
        with pytest.raises(http.client.RemoteDisconnected):
            client.getresponse()
    assert not received


def test_legacy_audio_and_delivery_id_limits(port):
    path = f"/api/videos/{VIDEO}/audio?start=0"
    assert call(port, "POST", path, bytes(2))[0] == 200
    assert call(port, "POST", path + "&delivery=" + "a" * 36, bytes(32000 * 40))[0] == 200
    assert call(port, "POST", path + "&delivery=" + "b" * 37, bytes(2))[0] == 400


def test_default_for_tab_audio_is_not_permission_to_upload(port, monkeypatch, tmp_path):
    path = "/api/settings"
    key = "capture_provider"
    monkeypatch.setattr("ytll.speech.registered", lambda: False)
    assert call(port, "GET", "/api/ping")[1]["settings"][key] == "local"
    assert call(port, "POST", path, {key: "openai"})[0] == 400
    monkeypatch.setattr("ytll.speech.registered", lambda: True)
    for invalid in [None, True, "auto", "yes", ""]:
        assert call(port, "POST", path, {key: invalid})[0] == 400
    assert call(port, "POST", path, {key: "openai"})[1][key] == "openai"
    with closing(Store(tmp_path / "ytll.db")) as reopened:
        assert reopened.settings()[key] == "openai"
        engine = Engine(reopened)
        assert engine._api_capture is None
        engine.hear(VIDEO, 0, 1, bytes(32000), "old")
        assert not engine._next_live().session
        engine.close()
    monkeypatch.setattr("ytll.speech.registered", lambda: False)
    assert call(port, "POST", path, {key: "local"})[1][key] == "local"
    assert call(port, "GET", "/api/usage/speech")[1]["month"]["calls"] == 0


def test_actions_that_cannot_work_for_a_restricted_video_say_why(port):
    vid = "abcdefghijk"
    call(port, "POST", f"/api/videos/{vid}/watch", {"pos": 0, "watched": 5, "title": "t", "duration": 60})
    store = Store()
    store.set_video(vid, tracks={"age": True})
    store.close()
    for path in ("complete", "export"):
        status, answer = call(port, "POST", f"/api/videos/{vid}/{path}", {})
        assert status == 400 and "年齢確認が必要な動画" in answer["error"]


def test_a_full_transcription_of_a_video_youtube_refused_says_so(port, monkeypatch):
    vid = "abcdefghijk"
    call(port, "POST", f"/api/videos/{vid}/watch", {"pos": 0, "watched": 5, "title": "t", "duration": 60})
    monkeypatch.setattr(Engine, "reason", lambda self, video: "字幕を取得できません。")
    status, answer = call(port, "POST", f"/api/videos/{vid}/complete", {})
    assert status == 400 and answer["error"] == "字幕を取得できません。"
