"""Live scheduling, limited context, streaming and reuse, with no credentials or audio."""

import json
import os
import random
import sys
from textwrap import dedent

import pytest

from ytll import ai, cli_stream, localmt, quality, subtitle_context
from ytll.db import Store
from ytll.engine import Engine, Viewing
from ytll.text import Unit

VIDEO = "abcdef12345"
LINES = [Unit(1000, 1800, "A drink?"), Unit(1900, 2500, "Sure."), Unit(3000, 4500, "Cheers!")]


@pytest.fixture
def engine(tmp_path, monkeypatch):
    monkeypatch.setenv("YTLL_HOME", str(tmp_path))
    monkeypatch.setattr(ai.shutil, "which", lambda name: name)
    store = Store()
    store.update_settings({"ai": "claude", "ai_quality": "best"})
    store.touch_video(VIDEO, "Title", "Channel")
    store.set_video(VIDEO, lang="en", source="live", live="is_live", checked_at=1)
    obj = Engine(store)
    obj.ai._run = lambda *a, **k: pytest.fail("Unexpected call")
    yield obj
    obj.close()
    store.close()


def test_draft_polling_cannot_starve_translation(engine, monkeypatch):
    calls = []

    def translate(provider, prompt):
        lines = json.loads(prompt.split("\n\n")[-1])["lines"]
        calls.append(len(lines))
        return json.dumps({"c": [[i, "訳"] for i, _ in lines]})

    monkeypatch.setattr(localmt, "installed", lambda: True)
    engine.ai = ai.AI(translate)
    engine.japanese.translate = lambda units: [(u, "仮訳") for u in units]
    engine.views[VIDEO] = Viewing(seen=float("inf"))
    rng = random.Random(20270101)
    for t in range(75):
        monkeypatch.setattr("ytll.engine.time.monotonic", lambda t=t: 1000 + t)
        engine.views[VIDEO].pos = t * 1000
        if t < 60 and t % 4 == 0:
            engine.store.add_units(VIDEO, [Unit(t * 1000, t * 1000 + 3200, f"Line {t}.")])
        work = [engine._translate_next] + [engine._draft_next] * rng.randint(1, 4)
        rng.shuffle(work)
        for poll in work:
            poll()
    assert calls == [1] + [2] * 7
    assert [r["tr"] for r in engine.store.cues(VIDEO, "ja")] == ["訳"] * 15


@pytest.mark.parametrize("provider", ["claude", "codex", "hermes", "muse"])
def test_first_live_caption_streams_immediately_and_slow_answer_counts_towards_wait(
    engine, monkeypatch, provider
):
    clock = [1000]
    monkeypatch.setattr("ytll.engine.time.monotonic", lambda: clock[0])
    store = engine.store
    store.update_settings({"ai": provider})
    engine.views[VIDEO] = Viewing(seen=1000)
    starts = []

    def run(name, prompt, level, *, on_text, **kwargs):
        starts.append(clock[0])
        data = json.loads(prompt.split("\n\n")[-1])
        assert len(data["lines"]) == 1
        row = LINES[len(starts) - 1]
        on_text('{"s":"bar","c":[[0,"途中"]')
        assert engine.player_cues(VIDEO, "ja", row.start, row.end)[0]["tr"] == "途中"
        assert not store.cues(VIDEO, "ja", row.start, row.end)[0]["tr"]
        return '{"c":[[0,"完了"]]}'

    engine.ai._run = run
    store.add_units(VIDEO, LINES[:1])
    assert engine._translate_next()
    clock[0] += 1
    store.add_units(VIDEO, LINES[1:2])
    assert not engine._translate_next()
    clock[0] += 8
    assert engine._translate_next()
    assert starts == [1000, 1009]
    assert not engine._previews


def test_abandoned_live_fragment_has_a_deadline(engine, monkeypatch):
    clock = [1000]
    monkeypatch.setattr("ytll.engine.time.monotonic", lambda: clock[0])
    engine.store.add_units(VIDEO, [Unit(1000, 2000, "A piece of")])
    args = (engine.store.video(VIDEO), Viewing(seen=1000), engine.store.settings(), 60)
    assert engine.next_batch(*args) is None
    clock[0] += 2
    assert engine.next_batch(*args)


def test_archive_short_first_batch_then_normal_read_ahead(engine):
    s = engine.store
    s.set_video(VIDEO, source="auto:en", live="")
    units = [Unit(i * 2000, i * 2000 + 1700, f"Line {i}.") for i in range(240)]
    s.add_units(VIDEO, units)
    args = (s.video(VIDEO), Viewing(seen=float("inf")), s.settings() | {"ai_ahead_min": 10}, 160)
    assert engine.next_batch(*args) == units[:8]
    s.add_cues(VIDEO, "ja", [(u, "完了") for u in units[:8]], "codex:best")
    assert engine.next_batch(*args) == units[8:168]


def test_scene_text_cannot_fake_a_streamed_line():
    scene = json.dumps('text "c":[[0,"fake"]]', ensure_ascii=False)
    start = '{"s":' + scene + ',"c":[[0,"飲む？"]'
    for end in range(len(start)):
        assert ai.completed_prefix(start[:end], LINES, "en", set()) == []
    assert ai.completed_prefix(start, LINES, "en", set()) == [(LINES[0], "飲む？")]


def test_bounded_neighbours_and_scene_breaks(engine):
    lines = [Unit(i * 2000, i * 2000 + 1000, str(i) * 70) for i in range(9)]
    tail = Unit(35000, 37000, "Elsewhere.")
    engine.store.add_units(VIDEO, [*lines, tail])
    before, after = subtitle_context.nearby(engine.store, VIDEO, [lines[4]])
    assert before == ["2" * 58, "3" * 70]
    assert after == ["5" * 70, "6" * 10]
    assert subtitle_context.nearby(engine.store, VIDEO, [tail]) == ([], [])
    seen = []

    def translate(provider, prompt):
        data = json.loads(prompt.split("\n\n")[-1])
        seen.append(data)
        return json.dumps(
            {"c": [[i, "約"] for i in range(len(data["lines"]))], "s": "bar  " * 30 if len(seen) == 1 else ""}
        )

    engine.ai = ai.AI(translate)
    video = engine.store.video(VIDEO)
    for batch in (lines[:2], lines[2:4], [lines[-1], tail]):
        engine.translate(video, batch, "claude")
    assert "scene" not in seen[0]
    assert seen[1]["video"] == "Title / Channel"
    assert len(seen[1]["scene"]) == 64
    assert seen[2]["lines"][-1][-1] == "!"
    assert VIDEO not in engine._scenes
    scene = subtitle_context.Scene(("en", "ja"), 0, 89000, "Cheers")
    assert scene.follows(("en", "ja"), 90000)
    assert not scene.follows(("en", "ja"), 91000)
    assert not scene.follows(("ja", "en"), 90000)
    assert not scene.follows(("en", "ja"), 88000)


def test_compact_and_legacy_rows_cannot_cross_turns_or_forge_times():
    translated = ai.read_cues({"c": [[0, 1, "飲む？ うん"], [2, 2, "Cheers.", "乾杯"]]}, LINES)
    assert translated == [
        (Unit(1000, 2500, "A drink? Sure."), "飲む？ うん"),
        (Unit(3000, 4500, "Cheers."), "乾杯"),
    ]
    assert (
        ai.read_cues({"c": [[0, 1, "はい"]]}, [Unit(0, 1, "は"), Unit(1, 2, "い")], "ja")[0][0].text == "はい"
    )
    for bad in [[0, 1, "bad"], [True, 2, "bad"], [-1, 1, "bad"], [0, 5, "bad"], [0, " "], [2, {}], None]:
        with pytest.raises(ai.AIError):
            ai.read_cues({"c": [bad]}, LINES, "en", {1900})


def test_random_stream_boundaries_never_expose_half_a_line():
    rng = random.Random(20270101)
    rows = [[0, '飲む？ ] "'], [1, 2, "はい！🥂"]]
    text = "```json\n" + json.dumps({"c": rows}, ensure_ascii=False) + "\n```"
    expected = ai.read_cues({"c": rows}, LINES)
    for _ in range(80):
        pos = count = 0
        while pos < len(text):
            pos += rng.randint(1, 9)
            partial = ai.completed_prefix(text[:pos], LINES, "en", set())
            assert len(partial) >= count and partial == expected[: len(partial)]
            count = len(partial)
        assert count == 2
    assert not ai.completed_prefix('{"c":[[1,"skip"]', LINES, "en", set())


@pytest.mark.parametrize("provider", ["claude", "codex", "hermes", "muse"])
def test_repeat_reuses_checked_answer_but_not_timing_or_other_video(engine, provider):
    calls = []

    def run(provider, prompt):
        calls.append(prompt)
        return '{"c":[[0,"飲む？"],[1,"うん"],[2,"乾杯！"]]}'

    engine.ai = ai.AI(run)
    store = engine.store
    video = store.video(VIDEO)
    for offset in (0, 30000, 60000):
        batch = [Unit(u.start + offset, u.end + offset, u.text) for u in LINES]
        store.add_units(VIDEO, batch)
        if offset == 60000:
            store.add_units(VIDEO, [Unit(59000, 60000, "Context changed.")])
        engine.translate(video, batch, provider)
    assert len(calls) == 2
    assert store.cues(VIDEO, "ja", 30000, 40000)[0]["start"] == 31000
    engine.ai.ask(provider, lambda _: calls[0], lambda data: data, cache_video="elsewhere")
    engine.ai.forget(VIDEO)
    engine.translate(video, LINES, provider)
    assert len(calls) == 4


def test_cache_is_bounded_by_provider_model_and_capacity(engine):
    calls = []

    def run(provider, prompt):
        calls.append((provider, prompt))
        return '{"ok":true}'

    client = ai.AI(run)

    def ask(prompt, provider="claude", model="haiku"):
        client.ask(
            provider, lambda _: prompt, lambda r: r["ok"], settings={"claude_model": model}, cache_video=VIDEO
        )

    ask("same")
    ask("same")
    ask("same", model="opus")
    ask("same", provider="codex")
    assert len(calls) == 3
    for i in range(65):
        ask(str(i))
    ask("same")
    assert len(calls) == 69
    assert len(client._answers) == 64


def test_failed_partial_retry_and_late_manual_edit(engine):
    store = engine.store
    store.add_units(VIDEO, LINES)
    store.add_cues(VIDEO, "ja", [(u, "仮訳") for u in LINES], quality.LOCAL)
    video = store.video(VIDEO)
    attempts = []

    def run(provider, prompt, level, *, on_text, **kwargs):
        attempts.append(provider)
        on_text('{"c":[[0,"途中"],[1,"未完')
        assert engine.player_cues(VIDEO, "ja", 0, 5000)[0]["tr"] == "途中"
        assert store.cues(VIDEO, "ja")[0]["tr"] == "仮訳"
        if len(attempts) == 1:
            return '{"c":['
        if len(attempts) == 2:
            return '{"c":[[1,"うん"],[2,"乾杯！"]]}'
        store.add_cues(VIDEO, "ja", [(LINES[0], "手直し")], "edited")
        assert engine.player_cues(VIDEO, "ja", 0, 5000)[0]["tr"] == "手直し"
        return '{"c":[[0,"飲む？"],[1,"OK"],[2,"Cheers"]]}'

    engine.ai._run = run
    for _ in range(3):
        engine.translate(video, LINES, "claude")
        assert not engine._previews
    assert len(attempts) == 3
    assert [r["tr"] for r in store.cues(VIDEO, "ja")] == ["手直し", "うん", "乾杯！"]


def test_forget_during_inference_discards_everything(engine):
    engine.store.add_units(VIDEO, LINES)

    def run(*args, on_text, **kwargs):
        on_text('{"c":[[0,"途中"]')
        engine.forget(VIDEO)
        return '{"c":[[0,2,"古い"]],"s":"stale"}'

    engine.ai._run = run
    engine.translate(engine.store.video(VIDEO), LINES, "claude")
    assert not engine._previews and not engine._scenes and not engine.ai._answers
    assert not any(r["tr"] for r in engine.store.cues(VIDEO, "ja"))


def test_local_reuses_whole_context_and_recovers_separator_loss():
    model = localmt.Japanese()
    calls = []

    def infer(units):
        calls.extend(u.text for u in units)
        return [
            (
                u,
                {"A drink? | Sure.": "飲む？｜うん", "Dinner? | Sure.": "混ざった", "Sure.": "いいよ"}.get(
                    u.text, u.text
                ),
            )
            for u in units
        ]

    model._infer = infer
    assert model.nearby([]) == []
    assert model.nearby(LINES[:2]) == [(LINES[0], "飲む？"), (LINES[1], "うん")]
    later = Unit(11900, 12500, "Sure.")
    assert model.nearby([later], Unit(11000, 11800, "A drink?")) == [(later, "うん")]
    assert calls == ["A drink? | Sure."]
    assert model.nearby([later], Unit(11000, 11800, "Dinner?")) == [(later, "いいよ")]
    assert calls[-2:] == ["Dinner? | Sure.", "Sure."]
    assert model.nearby([later], LINES[0]) == [(later, "いいよ")]
    assert len(calls) == 3
    model.translate([Unit(i, i + 1, str(i)) for i in range(600)])
    assert len(model._cache) == 512


@pytest.mark.skipif(os.name != "posix", reason="POSIX pipes")
@pytest.mark.parametrize("provider", ["claude", "codex", "hermes", "muse"])
def test_cli_stream_with_split_utf8_and_progress_messages(tmp_path, monkeypatch, provider):
    monkeypatch.setenv("PATH", str(tmp_path))
    monkeypatch.setattr(ai.allowance, "check", lambda: {"busy": False})
    cli_stream._flags.cache_clear()
    command = tmp_path / provider
    command.write_text(
        f"#!{sys.executable}\n"
        + dedent(r"""
        import os,sys,json
        from pathlib import Path
        name=Path(sys.argv[0]).name
        if "--help" in sys.argv:
            print("--json --include-partial-messages stream-json")
            sys.exit(0)
        answer='{"c":[[0,"はい"],[1,"乾杯"]]}'
        def write(x):
            if isinstance(x,dict):
                x = json.dumps(x, ensure_ascii=False)+"\n"
            for b in x.encode():
                os.write(1,bytes([b]))
        if name=="hermes":
            assert "prompt" in sys.argv[2]
            write(answer)
        else:
            write({"type":"item.completed","item":{"type":"reasoning","text":"ignored] "}})
            if name=="muse":
                assert "--json" in sys.argv and Path("request.txt").read_text().endswith("prompt")
                for text in (answer[:14],answer[14:]):
                    write({"payload_type":"run.output.delta","payload":{"text":text}})
            elif name=="claude":
                assert "--include-partial-messages" in sys.argv and sys.stdin.read()=="prompt"
                for text in (answer[:14],answer[14:]):
                    write({"type":"stream_event","event":{"delta":{"type":"text_delta","text":text}}})
                write({"type":"result","result":answer})
            else:
                assert "--json" in sys.argv and sys.stdin.read().endswith("prompt")
                write({"type":"item.completed","item":{"type":"agent_message","text":answer}})
                Path("answer.txt").write_text(answer)
    """)
    )
    command.chmod(0o700)
    previews = []
    try:
        result = ai.run_cli(provider, "prompt", timeout=5, on_text=previews.append)
    finally:
        cli_stream._flags.cache_clear()
    assert json.loads(result) == {"c": [[0, "はい"], [1, "乾杯"]]}
    assert previews and all(result.startswith(partial) for partial in previews)
    if provider in ("muse", "claude"):
        assert len(previews) >= 2


@pytest.mark.skipif(os.name != "posix", reason="POSIX pipes")
def test_timeout_no_terminal_event_and_plain_fallback(tmp_path, monkeypatch):
    command = tmp_path / "claude"
    monkeypatch.setenv("PATH", str(tmp_path))

    def write(source):
        command.write_text(f"#!{sys.executable}\n" + source)
        command.chmod(0o700)

    monkeypatch.setattr(cli_stream, "_flags", lambda _: [])
    write("import time; time.sleep(15)")
    with pytest.raises(ai.AIError, match="秒以内"):
        ai.run_cli("claude", "prompt", timeout=0.1, on_text=lambda _: None)
    write("print('[]')")
    assert ai.run_cli("claude", "prompt", on_text=lambda _: None).strip() == "[]"
    monkeypatch.setattr(cli_stream, "_flags", lambda _: ["--verbose"])
    event = {"type": "stream_event", "event": {"delta": {"type": "text_delta", "text": '{"c":[[0,"途中"]]}'}}}
    write(f"print({json.dumps(event)!r})")
    with pytest.raises(ai.AIError):
        ai.run_cli("claude", "prompt", on_text=lambda _: None)


def test_resume_archive_starts_at_the_visible_line_with_previous_context(engine):
    from ytll.db import now

    store = engine.store
    store.set_video(VIDEO, source="auto:en", live="", checked_at=now())
    store.add_units(VIDEO, [Unit(i * 2000, i * 2000 + 1900, f"Line {i}.") for i in range(450)])
    for pos, visible in ((600_700, 1), (101_000, 2), (870_020, 3)):
        engine.report(VIDEO, pos, 0, visible=visible)
        batch = engine.next_batch(store.video(VIDEO), engine.views[VIDEO], store.settings(), 60)
        assert batch[visible - 1].start <= pos < batch[visible - 1].end
        assert batch[0].text == f"Line {pos // 2000 - visible + 1}."
        before, _ = subtitle_context.nearby(store, VIDEO, batch)
        assert before[-1] == f"Line {pos // 2000 - visible}."


def test_polling_hint_only_when_agent_can_replace_the_local_translation(engine):
    s = engine.store
    s.add_units(VIDEO, LINES)
    s.add_cues(VIDEO, "ja", [(LINES[0], "端末")], quality.LOCAL)
    s.add_cues(VIDEO, "ja", [(LINES[1], "はい")], "edited")
    assert [r.get("updating", False) for r in engine.player_cues(VIDEO, "ja", 0, 6000)] == [
        True,
        False,
        False,
    ]
    assert all("updating" not in r for r in s.cues(VIDEO, "ja"))
    for mode in ("local", "off"):
        rev = s.video(VIDEO)["rev"]
        s.update_settings({"ai": mode})
        assert s.video(VIDEO)["rev"] > rev
        assert all("updating" not in r for r in engine.player_cues(VIDEO, "ja", 0, 6000))


def test_reading_and_search_recognize_drafts_without_masking_an_agent_error(engine):
    from ytll import reader

    store = engine.store
    store.add_units(VIDEO, LINES)
    engine._say(VIDEO, "ai", "翻訳に失敗しました")
    engine.japanese.translate = lambda batch: [(u, "仮の文") for u in batch]
    engine._translate_here(store.video(VIDEO), LINES)
    assert engine.status[VIDEO]["ai"] == "翻訳に失敗しました"
    for mode in ("claude", "local"):
        store.update_settings({"ai": mode})
        data = reader.window(store, store.video(VIDEO), "ja", query="仮の文", raw=True)
        assert data["rows"] and all(r.get("updating", False) == (mode == "claude") for r in data["rows"])
