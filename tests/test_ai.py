import json

import pytest

from ytll import ai
from ytll.ai import AI, AIError, read_cues, read_json, read_phrases
from ytll.text import Unit

UNITS = [Unit(i * 1000, i * 1000 + 900, f"line {i}") for i in range(4)]


def test_times_come_from_our_units():
    cues = read_cues({"c": [[0, 1, "Line 0, line 1.", "訳1"], [2, 3, "Line 2, 3.", "訳2"]]}, UNITS)
    assert [(c.start, c.end, tr) for c, tr in cues] == [(0, 1900, "訳1"), (2000, 3900, "訳2")]


@pytest.mark.parametrize(
    "answer",
    [
        [[0, 9, "too far", "x"]],
        [[0, 0, "only one", "x"]],
        [["0", 3, "wrong type", "x"]],
        [[0, 3, "", "x"]],
        [],
    ],
)
def test_unusable_answers_are_refused(answer):
    with pytest.raises(AIError):
        read_cues({"c": answer}, UNITS)


def test_overlapping_and_reordered_results_are_dropped():
    cues = read_cues({"c": [[0, 2, "a", "あ"], [1, 3, "b", "い"], [3, 3, "c", "う"]]}, UNITS)
    assert [c.text for c, _ in cues] == ["a", "c"]


def test_json_is_found_inside_a_code_fence():
    assert read_json('Here:\n```json\n{"c":[]}\n```') == {"c": []}
    with pytest.raises(AIError):
        read_json('{"c":[[0,1,"cut o')


def test_phrases_must_be_in_the_line_they_name():
    lines = [{"text": "I would hold my own."}, {"text": "Sure."}]
    found = read_phrases(
        {"p": [[0, "hold my own", "引けを取らない", "競争で"], [1, "break a leg", "頑張れ", ""]]}, lines
    )
    assert [p["text"] for p in found] == ["hold my own"]


def test_next_cli_takes_over_and_the_broken_one_rests(monkeypatch):
    monkeypatch.setattr(ai.shutil, "which", lambda name: f"/bin/{name}")
    asked = []

    def runner(provider, prompt):
        asked.append(provider)
        if provider == "claude":
            raise AIError("limit reached")
        return json.dumps({"ok": 1})

    service = AI(runner)
    assert service.ask("auto", lambda p: "x", lambda v: v) == ("codex", {"ok": 1})
    assert service.ask("auto", lambda p: "x", lambda v: v)[0] == "codex"
    assert asked == ["claude", "codex", "codex"]
    assert service.candidates("off") == []


def test_every_cli_is_started_without_tools():
    claude, _ = ai.command("claude", "p", "/tmp/x")
    assert claude[claude.index("--tools") + 1] == "" and "--strict-mcp-config" in claude
    codex, _ = ai.command("codex", "p", "/tmp/x")
    assert codex[codex.index("--sandbox") + 1] == "read-only" and "--ignore-user-config" in codex
    hermes, _ = ai.command("hermes", "p", "/tmp/x")
    assert hermes[hermes.index("-t") + 1] == ""


def test_partial_word_and_bad_value_are_ignored():
    lines = [{"text": "This is right."}]
    items = [[0, "his", "partial"], [0, "This", "これ"], [0, None, "null"], [True, "This", "bad"]]
    assert [item["text"] for item in read_phrases({"p": items}, lines)] == ["This"]


def test_non_list_and_bool_agent_output_rejected():
    for response in [{"c": 21}, {"c": [[False, 3, "bad", "bad"]]}]:
        with pytest.raises(AIError):
            read_cues(response, UNITS)


def test_explicit_agent_does_not_inherit_api_key_environment(monkeypatch):
    def fake(args, **kwargs):
        assert "OPENAI_API_KEY" not in kwargs["env"]
        assert "ANTHROPIC_API_KEY" not in kwargs["env"]
        assert "--ignore-rules" not in args
        return ai.subprocess.CompletedProcess(args, 0, "test", "")

    monkeypatch.setenv("OPENAI_API_KEY", "unused-test-value")
    monkeypatch.setenv("ANTHROPIC_API_KEY", "unused-test-value")
    monkeypatch.setattr(ai.subprocess, "run", fake)
    assert ai.run_cli("claude", "sample") == "test"


def test_direct_model_and_effort_are_used_by_cli():
    settings = {
        "codex_model": "gpt-6.3-astra",
        "codex_effort": "low",
        "claude_model": "opus",
        "claude_effort": "high",
    }
    args, _ = ai.command("codex", "sample", "/tmp", "best", settings=settings)
    assert args[args.index("--model") + 1] == settings["codex_model"]
    assert "model_reasoning_effort=low" in args
    args, _ = ai.command("claude", "sample", "/tmp", "fast", settings=settings)
    assert args[args.index("--model") + 1] == "opus" and args[args.index("--effort") + 1] == "high"


def test_hermes_unauthorized_does_not_show_raw_cli_output(monkeypatch):
    cli = ai.subprocess.CompletedProcess(["hermes"], 1, "401 Invalid credentials", "private text")
    monkeypatch.setattr(ai.subprocess, "run", lambda *a, **kw: cli)
    monkeypatch.setattr(ai.shutil, "which", lambda name: name)
    service = AI()
    with pytest.raises(AIError, match="hermes model") as error:
        service.ask("hermes", lambda provider: "test", lambda value: value)
    assert "private text" not in str(error.value)
    assert "認証" in service.issue("hermes")
    assert not service.candidates("hermes")
    service.available_again("hermes")
    assert not service.issue("hermes") and service.candidates("hermes") == ["hermes"]


def test_hermes_opencode_go_rejection_survives_preflight_without_raw_output():
    hint = ai.failure_hint("hermes", "opencode-go 401 Invalid credentials private text")
    assert "private text" not in hint
    assert "hermes auth add opencode-go --type api-key --priority 0" in hint
    assert ai.failure_hint("hermes", hint) == hint
    assert "opencode-go" not in ai.failure_hint("hermes", "other 401 unauthorized")
