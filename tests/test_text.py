from ytll.text import Unit, Word, lines_to_units, overlay, parse_json3, to_units


def auto(*events):
    return {"events": [{"tStartMs": 0, "dDurationMs": 9999, "id": 1}, *events]}


def test_auto_captions_become_timed_words():
    data = auto(
        {"tStartMs": 1000, "dDurationMs": 3000, "segs": [
            {"utf8": "yo", "acAsrConf": 255}, {"utf8": " she", "tOffsetMs": 160}, {"utf8": " should", "tOffsetMs": 320}]},
        {"tStartMs": 2000, "dDurationMs": 10, "aAppend": 1, "segs": [{"utf8": "\n"}]},
        {"tStartMs": 2100, "dDurationMs": 3000, "segs": [{"utf8": "go", "acAsrConf": 255}]},
    )  # fmt: skip
    words, word_level = parse_json3(data)
    assert word_level
    assert [(w.start, w.text) for w in words] == [
        (1000, " yo"),
        (1160, " she"),
        (1320, " should"),
        (2100, " go"),
    ]
    assert all(a.end <= b.start for a, b in zip(words, words[1:], strict=False))
    assert [u.text for u in to_units(words, "en")] == ["yo she should go"]


def test_human_captions_stay_lines():
    words, word_level = parse_json3(
        {"events": [{"tStartMs": 0, "dDurationMs": 900, "segs": [{"utf8": "two \nlines  "}]}]}
    )
    assert not word_level
    assert lines_to_units(words) == [Unit(0, 900, "two lines")]


def test_units_break_at_pauses_sentences_and_size():
    words = [Word(0, 300, " Hello."), Word(300, 600, " I"), Word(600, 900, " see"), Word(2000, 2300, " you")]
    assert [u.text for u in to_units(words, "en")] == ["Hello.", "I see", "you"]
    long = [Word(i * 100, i * 100 + 100, " word") for i in range(40)]
    assert all(len(u.text) <= 60 for u in to_units(long, "en"))


def test_japanese_is_joined_without_spaces():
    words = [Word(0, 300, "今日"), Word(300, 600, "は"), Word(600, 900, "雨")]
    assert [u.text for u in to_units(words, "ja")] == ["今日は雨"]


def test_music_marks_and_overlaps_are_cleaned():
    lines = [Word(0, 500, "[♪]"), Word(500, 2000, "a"), Word(1500, 3000, "b"), Word(3000, 3500, "b")]
    assert lines_to_units(lines) == [Unit(500, 1500, "a"), Unit(1500, 3500, "b")]


def test_overlay_joins_units_under_one_translated_line():
    units = [Unit(0, 1000, "I would"), Unit(1000, 2000, "do it"), Unit(5000, 6000, "yes")]
    other = [Unit(100, 1900, "やります"), Unit(5000, 5400, "はい"), Unit(5400, 6000, "そう")]
    pairs = overlay(units, other, "en", "ja")
    assert [(c.text, tr) for c, tr in pairs] == [("I would do it", "やります"), ("yes", "はいそう")]
    assert (pairs[0][0].start, pairs[0][0].end) == (0, 2000)
