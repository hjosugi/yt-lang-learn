from ytll import export
from ytll.youtube import time_in_text, video_id_of

CUES = [
    {"start": 1000, "end": 2500, "text": "Hi <b>", "tr": "やあ"},
    {"start": 3_700_000, "end": 3_701_000, "text": "x", "tr": ""},
]


def test_text_formats():
    assert export.to_srt(CUES).startswith("1\n00:00:01,000 --> 00:00:02,500\nHi <b>\nやあ\n\n2\n01:01:40,000")
    assert "Hi &lt;b>" in export.to_vtt(CUES)
    assert export.to_srt(CUES, "target").count("-->") == 1


def test_strangers_cannot_write_ass_commands():
    ass = export.to_ass(
        [CUES[0] | {"text": "{\\pos(0,0)}boo\\N"}], [{"at": 0, "text": "{\\b1}x\ny", "likes": 0}], 60_000
    )
    events = [line for line in ass.splitlines() if line.startswith("Dialogue")]
    assert len(events) == 2
    assert "{\\pos" not in ass and "{\\b1}" not in ass


def test_comments_never_touch_in_a_lane():
    comments = [{"at": i * 150, "text": "w" * (1 + i * 7 % 50), "likes": 0} for i in range(300)]
    placed = export.place_comments(comments, 60_000)
    assert 20 < len(placed) < 300

    def left(start, width, at):
        return export.WIDTH - (at - start) * (export.WIDTH + width) / export.CROSSING

    for lane in range(export.LANES):
        row = [p for p in placed if p[1] == lane]
        for (a, _, aw, _), (b, _, bw, _) in zip(row, row[1:], strict=False):
            for at in range(b, a + export.CROSSING, 100):
                assert left(a, aw, at) + aw <= left(b, bw, at) + 1


def test_a_section_starts_at_zero():
    ass = export.to_ass(CUES, [{"at": 3_700_500, "text": "late", "likes": 0}], 10_000, offset=3_695_000)
    assert "0:00:05.00,0:00:06.00,Sub" in ass and "0:00:05.50" in ass and "Hi" not in ass


def test_urls_and_times():
    for url in (
        "https://youtu.be/AEX8jOiBrg0?t=1",
        "https://www.youtube.com/watch?a=b&v=AEX8jOiBrg0",
        "AEX8jOiBrg0",
    ):
        assert video_id_of(url) == "AEX8jOiBrg0"
    assert time_in_text("lol 1:02:03 here") == 3_723_000 and time_in_text("no 12") is None


def test_file_names():
    assert export.safe_name('a/b: "c"\n', "id") == "a b c [id]"
    assert len(export.safe_name("あ" * 200, "id").encode()) < 200


def test_long_japanese_lines_are_broken_and_nothing_is_lost():
    text = "ホロライブでタイコのトーナメントがあったよね。リズムズ・グッド・シャークも出てたら最高だったのに。次はGura vs Suiseiが見たいな。"
    lines = export.wrap(text, export.WIDTH - 200, export.SUB_SIZE).split("\\N")
    assert len(lines) > 1 and "".join(lines).replace(" ", "") == text.replace(" ", "")
    assert all(
        export.text_width(line, export.SUB_SIZE) <= export.WIDTH - 200 + 2 * export.SUB_SIZE for line in lines
    )
    assert not any(line[0] in "、。ー" for line in lines)
    assert export.wrap("short words", 1000, 38) == "short words"
