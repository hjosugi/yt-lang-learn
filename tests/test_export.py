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
        "https://youtu.be/export00001?t=1",
        "https://www.youtube.com/watch?a=b&v=export00001",
        "export00001",
    ):
        assert video_id_of(url) == "export00001"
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


def test_repack_switchable_without_changing_source(tmp_path):
    import shutil
    import subprocess

    import pytest

    if not shutil.which("ffmpeg") or not shutil.which("ffprobe"):
        pytest.skip("ffmpeg and ffprobe are needed to test remuxing")

    def subprocess_ff(*args):
        return subprocess.check_output(["ffmpeg", "-nostdin", "-v", "error", *args], cwd=tmp_path)

    chat = [{"at": 100, "text": "hello", "likes": 2}]
    for i, (subtitles, comments) in enumerate([(CUES, chat), (CUES, []), ([], chat)]):
        (tmp_path / f"{i}.ass").write_text(export.to_ass(subtitles, comments, 3000))
    src = tmp_path / "fixture.mkv"
    subprocess_ff(
        "-f",
        "lavfi",
        "-i",
        "color=c=black:s=64x64:r=4:d=3",
        "-f",
        "lavfi",
        "-i",
        "sine=duration=3",
        "-i",
        "0.ass",
        "-i",
        "1.ass",
        "-i",
        "2.ass",
        "-map",
        "0:v",
        "-map",
        "1:a",
        "-map",
        "2",
        "-map",
        "3",
        "-map",
        "4",
        "-c:v",
        "ffv1",
        "-c:a",
        "pcm_s16le",
        "-c:s",
        "copy",
        "-metadata:s:s:0",
        "title=字幕とコメント",
        "-metadata:s:s:1",
        "title=字幕",
        "-metadata:s:s:2",
        "title=コメント",
        str(src),
    )
    before = src.read_bytes()
    new = export.repack(src, [CUES[0] | {"tr": "新しい訳"}], tmp_path)
    assert new != src and src.read_bytes() == before

    def read(path, i):
        return subprocess_ff("-i", str(path), "-map", f"0:s:{i}", "-c", "copy", "-f", "ass", "-").decode()

    assert "新しい訳" in read(new, 0) and "新しい訳" in read(new, 1)
    assert "hello" in read(new, 0) and "hello" not in read(new, 1)
    assert read(src, 2) == read(new, 2)
    assert export.repack(src, CUES, tmp_path) != new
    with pytest.raises(ValueError):
        export.repack(src, [], tmp_path)
