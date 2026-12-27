import json

import pytest

from ytll import coach, listening, muse, polish, translations
from ytll.ai import AI, AIError
from ytll.db import Store, now
from ytll.engine import Engine
from ytll.text import Unit

VID = "aaaaaaaaaaa"


@pytest.fixture
def library(monkeypatch, tmp_path):
    monkeypatch.setenv("YTLL_HOME", str(tmp_path))
    monkeypatch.setattr("ytll.ai.shutil.which", lambda tool: tool)
    store = Store()
    store.touch_video(VID, "Do not send this title", "Or the channel", 30)
    store.set_video(VID, lang="en", source="manual:en", checked_at=now())
    store.save_video(VID)
    lines = ["We did play.", "I know, it's kinda hard.", "Oh my gosh!", "Actually, no."]
    units = [Unit(i * 5000, i * 5000 + 2000, t) for i, t in enumerate(lines)]
    store.add_units(VID, units)
    store.add_cues(VID, "ja", [(units[1], "保持")], "youtube")
    store.add_cues(VID, "ja", [(units[2], "旧")], "local")
    yield store
    store.close()


def test_coach_opt_in_is_one_request_no_repeat_no_spoilers(library):
    calls = []

    def run(name, prompt):
        assert name == "muse" and "Do not send" not in prompt and VID not in prompt and "旧" not in prompt
        rows = json.loads(prompt.split("\n\n")[-1])
        assert len(rows) == 3 and rows[0]["before"] == "We did play."
        calls.append(rows)
        return json.dumps(
            {"hints": [[i, "自然な訳", "この場面の意味", "聞くポイント"] for i in range(len(rows))]}
        )

    agent = AI(run)
    assert coach.run(library, agent) == 3
    assert coach.run(library, agent) == 0
    assert len(calls) == 1 and not library.rows("SELECT * FROM reviews")
    rows = library.cues(VID, "ja")
    assert rows[1]["tr"] == "保持" and rows[1]["engine"] == "youtube"
    assert rows[2]["tr"] == "自然な訳" and rows[2]["engine"] == "muse"
    data = listening.lesson(library)
    assert "nuance" not in muse.front(library, data)
    assert muse.reveal(library, data["cards"][0])["nuance"] == "この場面の意味"
    assert listening.video_lesson(library, VID)[0]["listening_hint"] == "聞くポイント"
    library.drop_subtitles(VID)
    assert not library.rows("SELECT * FROM coaching")


def test_coach_refuses_stale_transcript_atomically(library):
    def run(name, prompt):
        library.add_cues(VID, "ja", [(Unit(10000, 12000, "changed"), "変更")], "youtube")
        return json.dumps({"hints": [[i, "訳", "解説", "例"] for i in range(3)]})

    with pytest.raises(ValueError, match="字幕が更新"):
        coach.run(library, AI(run), VID)
    assert not library.rows("SELECT * FROM coaching")
    assert library.cues(VID, "ja")[2]["tr"] == "変更"


@pytest.mark.parametrize(
    "hints",
    [None, [], [[0, 1, "a", "b"]], [[True, "a", "b", "c"]], [[1, "a", "b", "c"]], [[0, "", "b", "c"]]],
)
def test_incomplete_response_is_rejected(hints):
    with pytest.raises(AIError):
        coach.check({"hints": hints}, 1)


def test_muse_can_explain_one_selected_word_only_once(library):
    calls = []

    def run(name, prompt):
        assert name == "muse" and VID not in prompt
        parts = json.loads(prompt.split("\n\n")[-1])
        assert len(parts) == 1 and parts[0]["phrase"] == "gosh"
        assert parts[0]["after"] == "Actually, no."
        calls.append(parts)
        return json.dumps({"hints": [[0, "びっくりした", "驚き", "最後の音"]]})

    agent = AI(run)
    query = (library, agent, VID, 10000, 12000, "gosh", "Oh my gosh!")
    assert coach.for_passage(*query)["fresh"]
    saved = coach.for_passage(*query)
    assert not saved["fresh"] and saved["nuance"] == "驚き" and saved["translation"] == "びっくりした"
    assert len(calls) == 1
    assert not library.rows("SELECT * FROM reviews")
    with pytest.raises(ValueError):
        coach.for_passage(library, agent, VID, 10000, 12000, "unrelated", "Oh my gosh!")
    with pytest.raises(ValueError):
        coach.for_passage(library, agent, VID, 10000, 12000, "other", "other")
    assert len(calls) == 1


def test_grouped_explanation_preserves_cue_boundaries(library):
    units = [Unit(20500, 21400, "You could"), Unit(21400, 22900, "say that.")]
    library.add_units(VID, units)
    library.add_cues(VID, "ja", [(units[0], "そうとも"), (units[1], "言える。")], "local")
    agent = AI(lambda *_: json.dumps({"hints": [[0, "そうとも言える。", "控えめな同意", "could の母音"]]}))
    answer = coach.for_passage(library, agent, VID, 20500, 22900, "could say", "You could say that.")
    assert answer["translation"] == "そうとも言える。"
    assert answer["nuance"] == "控えめな同意"
    assert [r["start"] for r in library.cues(VID, "ja", 20500)] == [20500, 21400]
    with pytest.raises(ValueError):
        coach.for_passage(library, agent, VID, 20500, 22901, "could say", "You could say that.")


def test_polish_obeys_budget_keeps_source_and_skips_existing_translations(library):
    calls = []
    engine = Engine(library)

    def run(name, prompt):
        assert name == "muse" and "Do not send" not in prompt
        data = json.loads(prompt.split("\n\n")[-1])
        calls.append(data["lines"])
        return json.dumps(
            {"c": [[i, "訳" + str(i), "A completely different sentence."] for i, _ in data["lines"]]}
        )

    engine.ai = AI(run)
    assert polish.run(library, VID, engine, limit=1) == 1
    assert calls == [[[0, "We did play."]]]
    initial = library.cues(VID, "ja")
    assert initial[0]["text"] == "We did play." and initial[1]["tr"] == "保持"
    assert initial[2]["tr"] == "旧"
    translations.edit(library, VID, "ja", [initial[2] | {"value": "自分の訳"}])
    assert polish.run(library, VID, engine, limit=0) == 1
    assert len(calls) == 2 and calls[1] == [[0, "Actually, no."]]
    assert library.cues(VID, "ja")[2]["tr"] == "自分の訳"


def test_polish_rejects_misaligned_or_stale_response(library):
    engine = Engine(library)
    calls = []

    def run(name, prompt):
        calls.append(name)
        return json.dumps({"c": [[0, "最初だけ"]]})

    engine.ai = AI(run)
    before = library.cues(VID, "ja")
    with pytest.raises(AIError, match="2行のうち1行"):
        polish.run(library, VID, engine, limit=1, from_ms=9999)
    assert calls == ["muse"] and library.cues(VID, "ja") == before

    def stale(name, prompt):
        translations.edit(library, VID, "ja", [before[2] | {"value": "修正済み"}])
        return json.dumps({"c": [[0, "失敗"], [1, "失敗"]]})

    engine.ai = AI(stale)
    with pytest.raises(ValueError, match="字幕が更新"):
        polish.run(library, VID, engine, limit=1, from_ms=9999)
    assert library.cues(VID, "ja")[2]["tr"] == "修正済み"
    assert library.cues(VID, "ja")[3]["tr"] == ""
