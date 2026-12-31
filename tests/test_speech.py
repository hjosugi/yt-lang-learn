from contextlib import closing
from datetime import date
from types import SimpleNamespace

import httpx
import pytest

from ytll import cli, openai_key, speech, speech_usage
from ytll.db import Store

DUMMY = "sk-" + "x" * 32
PCM = bytes(32000)


@pytest.fixture(autouse=True)
def offline(monkeypatch):
    monkeypatch.setattr(httpx, "post", lambda *a, **kw: pytest.fail("unmocked API request"))


@pytest.fixture
def store(monkeypatch, tmp_path):
    monkeypatch.setenv("YTLL_HOME", str(tmp_path))
    monkeypatch.setattr(speech, "_keyring", lambda _: DUMMY)
    with closing(Store()) as db:
        yield db


def test_confirm_before_storing(monkeypatch, tmp_path, capsys):
    monkeypatch.setenv("YTLL_HOME", str(tmp_path))
    saved = []

    def fake(args, **kwargs):
        assert DUMMY not in str(args) and kwargs["input"] == DUMMY
        saved.append(args)
        return SimpleNamespace(returncode=0, stdout="", stderr="")

    monkeypatch.setattr(speech.subprocess, "run", fake)
    monkeypatch.setattr(openai_key.sys, "stdin", SimpleNamespace(isatty=lambda: True))
    answers = iter(["", "wrong", DUMMY, DUMMY])
    monkeypatch.setattr(openai_key.getpass, "getpass", lambda prompt: next(answers))
    monkeypatch.setattr("builtins.input", lambda _: "n")
    assert cli.main(["openai-key"]) == 0
    assert cli.main(["openai-key"]) == 1
    assert cli.main(["openai-key"]) == 0
    assert not saved and not speech.registered()
    monkeypatch.setattr("builtins.input", lambda _: "y")
    assert cli.main(["openai-key"]) == 0
    assert len(saved) == 1 and speech.registered()
    assert DUMMY not in str(capsys.readouterr())
    assert (tmp_path / "openai-registered").read_bytes() == b""


def test_usage_counts_audio_not_playback_speed_or_other_months(store, monkeypatch):
    def api(url, **opts):
        assert url == "https://api.openai.com/v1/audio/transcriptions" and not opts["follow_redirects"]
        assert opts["data"] == {"model": "gpt-transcribe", "languages[]": "en"}
        assert opts["files"]["file"][1].startswith(b"RIFF")
        return httpx.Response(200, json={"text": "Hello.", "languages": [{"code": "ja"}]})

    monkeypatch.setattr(httpx, "post", api)
    words, lang, _ = speech.transcribe(store, PCM, "en", 1.5)
    assert words[0].end == 1500 and lang == "en"
    speech_usage.local(store, [0] * 64000)
    speech_usage.record(store, "1999-12-31", "api", 16000)
    m = speech_usage.usage(store)["month"]
    assert m["calls"] == 1 and m["api_seconds"] == 1 and m["local_seconds"] == 4 and m["usd"] == 0.000075
    assert not m["unconfirmed"] and not m["failed"]


def test_unknown_billing_and_errors_are_separate(store, monkeypatch):
    monkeypatch.setattr(httpx, "post", lambda *a, **kw: httpx.Response(401, json={"error": DUMMY}))
    with pytest.raises(ValueError, match="401") as err:
        speech.transcribe(store, PCM)
    assert DUMMY not in str(err.value)

    def broken(*args, **kwargs):
        raise TimeoutError(DUMMY)

    monkeypatch.setattr(httpx, "post", broken)
    with pytest.raises(ValueError, match="不明") as err:
        speech.transcribe(store, PCM)
    assert DUMMY not in str(err.value)
    m = speech_usage.usage(store)["today"]
    assert m["failed"] == m["unconfirmed"] == 1 and m["usd"] == m["calls"] == 0
    assert not store.rows("SELECT * FROM units")


def test_date_rollover(monkeypatch, store):
    class January(date):
        @classmethod
        def today(cls):
            return cls(2027, 1, 2)

    monkeypatch.setattr(speech_usage, "date", January)
    for day, secs in [("2026-12-31", 180), ("2027-01-01", 30), ("2027-01-02", 60)]:
        speech_usage.record(store, day, "api", secs * 16000)
    result = speech_usage.usage(store)
    assert result["today"]["api_seconds"] == 60 and result["month"]["api_seconds"] == 90


def test_stopping_while_keyring_unlocked_skips_upload(store, monkeypatch):
    active = True

    def unlock(_):
        nonlocal active
        active = False
        return DUMMY

    monkeypatch.setattr(speech, "_keyring", unlock)
    monkeypatch.setattr(httpx, "post", lambda *a, **kw: pytest.fail("cancelled"))
    with pytest.raises(ValueError, match="中止"):
        speech.transcribe(store, PCM, active=lambda: active)
    assert not store.rows("SELECT * FROM speech_usage")


def test_cli_status_and_paid_test_require_separate_consent(store, monkeypatch, capsys):
    uploads = []
    monkeypatch.setattr(openai_key.sys, "stdin", SimpleNamespace(isatty=lambda: True))
    monkeypatch.setattr("builtins.input", lambda _: "n")
    monkeypatch.setattr(speech.subprocess, "run", lambda *a, **kw: SimpleNamespace(stdout=PCM))

    def send(url, **kw):
        uploads.append(kw["files"]["file"][1])
        return httpx.Response(200, json={"text": "Sample"})

    monkeypatch.setattr(httpx, "post", send)
    assert cli.main(["openai-key", "--test"]) == 1
    (speech.data_dir() / "openai-registered").touch()
    assert cli.main(["openai-key", "--test"]) == 0
    assert cli.main(["openai-key", "--status"]) == 0
    assert not uploads
    monkeypatch.setattr("builtins.input", lambda _: "y")
    assert cli.main(["openai-key", "--test"]) == 0
    assert len(uploads) == 1 and speech_usage.usage(store)["today"]["calls"] == 1
    output = capsys.readouterr()
    assert "今回 1.0秒" in output.out and "成功 1回" in output.out and DUMMY not in str(output)


@pytest.mark.parametrize(
    "payload", [b"invalid", b'{"text":null}', b'{"text":"ok","languages":[{"code":42}]}']
)
def test_invalid_transcript_is_not_reported_as_success(store, monkeypatch, payload):
    monkeypatch.setattr(httpx, "post", lambda *a, **kw: httpx.Response(200, content=payload))
    with pytest.raises(ValueError, match="結果"):
        speech.transcribe(store, PCM)
    summary = speech_usage.usage(store)["today"]
    assert summary["calls"] == summary["usd"] == 0
    assert summary["unconfirmed"] == summary["pending_seconds"] == 1


def test_silence_is_billable_but_delivery_retry_is_not(store, monkeypatch):
    from ytll.engine import Engine

    sent = []

    def silence(*args, **kwargs):
        sent.append(1)
        return httpx.Response(200, json={"text": ""})

    monkeypatch.setattr(httpx, "post", silence)
    engine = Engine(store)
    video = "aaaaaaaaaaa"
    engine.api_capture(video, "one", True)
    for _ in range(2):
        engine.listen_live(video, 0, 1.0, PCM, "one")
    assert len(sent) == speech_usage.usage(store)["month"]["calls"] == 1


def test_late_packet_does_not_change_another_session_status(store):
    from ytll.engine import Engine

    engine = Engine(store)
    video = "aaaaaaaaaaa"
    engine.api_capture(video, "one", True)
    engine.api_capture(video, "two", True)
    engine.api_capture(video, "one", False)
    engine.hear(video, 0, 1.0, PCM, "one")
    engine.hear(video, 1000, 1.0, PCM, "two")
    assert not engine.status[video].get("speech_api")


def test_cli_rejects_pipes_and_cancelled_prompts(store, monkeypatch, capsys):
    marker = speech.data_dir() / "openai-registered"
    marker.touch()
    monkeypatch.setattr(speech, "_keyring", lambda *a: pytest.fail("unconfirmed keyring access"))
    monkeypatch.setattr(openai_key.sys, "stdin", SimpleNamespace(isatty=lambda: False))
    assert cli.main(["openai-key"]) == 1
    assert cli.main(["openai-key", "--test"]) == 1
    assert cli.main(["openai-key", "--status"]) == 0

    def interrupted(prompt):
        raise EOFError

    monkeypatch.setattr(openai_key.sys, "stdin", SimpleNamespace(isatty=lambda: True))
    monkeypatch.setattr(openai_key.getpass, "getpass", interrupted)
    assert cli.main(["openai-key"]) == 1
    monkeypatch.setattr("builtins.input", interrupted)
    assert cli.main(["openai-key", "--test"]) == 0
    assert "中止" in capsys.readouterr().out
    assert not store.rows("SELECT * FROM speech_usage")


@pytest.mark.parametrize("missing", [True, False])
def test_keyring_failure_never_creates_marker_or_echoes_input(tmp_path, monkeypatch, missing):
    monkeypatch.setenv("YTLL_HOME", str(tmp_path))

    def unavailable(*args, **kwargs):
        if missing:
            raise FileNotFoundError(DUMMY)
        return SimpleNamespace(returncode=1, stderr=DUMMY)

    monkeypatch.setattr(speech.subprocess, "run", unavailable)
    with pytest.raises(ValueError, match="キーリング") as error:
        speech.save_key(DUMMY)
    assert DUMMY not in str(error.value)
    assert not speech.registered()


def test_reject_incomplete_pcm_before_lookup_and_invalid_key_before_upload(store, monkeypatch):
    monkeypatch.setattr(speech, "_keyring", lambda _: pytest.fail("unnecessary lookup"))
    for audio in [b"", b"x", PCM + b"x"]:
        with pytest.raises(ValueError, match="音声"):
            speech.transcribe(store, audio)
    monkeypatch.setattr(speech, "_keyring", lambda _: "")
    with pytest.raises(ValueError, match="キー"):
        speech.transcribe(store, PCM)
    assert not store.rows("SELECT * FROM speech_usage")


def test_shortest_billable_sample_is_not_shown_as_zero(store, capsys):
    with speech_usage.upload(store, 1):
        pass
    assert cli.main(["openai-key", "--status"]) == 0
    text = capsys.readouterr().out
    assert "1秒未満" in text and "0.0001米ドル未満" in text
