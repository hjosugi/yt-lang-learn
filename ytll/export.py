"""Files to keep: SRT / VTT / text, and a video with both subtitles and comments."""

from __future__ import annotations

import json
import os
import re
import subprocess
import tempfile
import unicodedata
from pathlib import Path

from .env import folder
from .youtube import download_video, fetch_comments

WIDTH, HEIGHT = 1280, 720
COMMENT_SIZE, LANE = 28, 38
SUB_SIZE = 38
LANES = 9  # the upper half; the lower half belongs to the subtitles
CROSSING = 9000  # ms a comment takes from right to left


def clock(ms: int, mark: str = ",", digits: int = 3) -> str:
    seconds, rest = divmod(max(0, ms), 1000)
    hours, seconds = divmod(seconds, 3600)
    return f"{hours:02}:{seconds // 60:02}:{seconds % 60:02}{mark}{rest // 10 ** (3 - digits):0{digits}}"


def pick(cue: dict, lines: str) -> str:
    parts = {"both": (cue["text"], cue["tr"]), "source": (cue["text"],), "target": (cue["tr"],)}[lines]
    return "\n".join(part for part in parts if part)


def to_srt(cues: list[dict], lines: str = "both") -> str:
    blocks = [(c, pick(c, lines)) for c in cues]
    return "".join(
        f"{n}\n{clock(c['start'])} --> {clock(c['end'])}\n{text}\n\n"
        for n, (c, text) in enumerate(((c, t) for c, t in blocks if t), start=1)
    )


def to_vtt(cues: list[dict], lines: str = "both") -> str:
    def safe(text: str) -> str:
        return text.replace("&", "&amp;").replace("<", "&lt;")

    return "WEBVTT\n\n" + "".join(
        f"{clock(c['start'], '.')} --> {clock(c['end'], '.')}\n{safe(text)}\n\n"
        for c in cues
        if (text := pick(c, lines))
    )


def to_txt(cues: list[dict], lines: str = "both") -> str:
    return "".join(pick(c, lines).replace("\n", "\t") + "\n" for c in cues)


TEXT_FORMATS = {"srt": to_srt, "vtt": to_vtt, "txt": to_txt}


def ass_text(text: str) -> str:
    """Braces and backslashes are commands in ASS, and this text was written by strangers."""
    text = text.replace("\\", "＼").replace("{", "｛").replace("}", "｝")
    return " ".join(text.split())


def wrap(text: str, limit: int, size: int) -> str:
    """Break lines ourselves: libass only breaks at spaces, so Japanese would run off the picture."""
    lines, line = [], ""
    # A run of ASCII stays whole; every other character may start a new line.
    for part in re.findall(r"[!-~]+|\s|.", text):
        starts_badly = part[0] in "、。，．！？!?…」』）)〜ー・ぁぃぅぇぉっゃゅょァィゥェォッャュョ"
        if line and not starts_badly and text_width(line + part, size) > limit:
            lines.append(line.rstrip())
            line = ""
        if line or not part.isspace():
            line += part
    return "\\N".join([*lines, line.rstrip()] if line.strip() else lines)


def ass_time(ms: int) -> str:
    return clock(ms, ".", 2)[1:] if ms < 36_000_000 else clock(ms, ".", 2)


def text_width(text: str, size: int = COMMENT_SIZE) -> int:
    return sum(size if unicodedata.east_asian_width(ch) in "WFA" else size * 0.55 for ch in text).__ceil__()


def place_comments(comments: list[dict], length: int) -> list[tuple[int, int, int, str]]:
    """(start, lane, width, text) for each comment that fits without touching another.

    Comments without a time (ordinary videos) are spread over the video, most liked first in
    each stretch; a comment that finds no free lane is left out.
    """
    timed = [(c["at"], c["text"]) for c in comments if c["at"] is not None and c["at"] < length]
    loose = sorted((c for c in comments if c["at"] is None), key=lambda c: -c["likes"])
    step = max(1500, length // (len(loose) + 1))
    timed += [((i + 1) * step, c["text"]) for i, c in enumerate(loose) if (i + 1) * step < length]
    lanes: list[tuple[int, int]] = [(-(10**9), 0)] * LANES
    placed = []
    for start, raw in sorted(timed, key=lambda item: item[0]):
        text = ass_text(raw)[:60]
        if not text:
            continue
        width = text_width(text)
        for lane, (before, before_width) in enumerate(lanes):
            has_entered = before + CROSSING * (before_width + 40) / (WIDTH + before_width)
            never_catches = start + CROSSING * WIDTH / (WIDTH + width) >= before + CROSSING
            if start >= has_entered and never_catches:
                lanes[lane] = (start, width)
                placed.append((start, lane, width, text))
                break
    return placed


def to_ass(cues: list[dict], comments: list[dict], length: int, offset: int = 0, lines: str = "both") -> str:
    font = "Noto Sans CJK JP"
    out = [
        "[Script Info]", "ScriptType: v4.00+", f"PlayResX: {WIDTH}", f"PlayResY: {HEIGHT}",
        "WrapStyle: 0", "ScaledBorderAndShadow: yes", "", "[V4+ Styles]",
        "Format: Name,Fontname,Fontsize,PrimaryColour,SecondaryColour,OutlineColour,BackColour,Bold,Italic,"
        "Underline,StrikeOut,ScaleX,ScaleY,Spacing,Angle,BorderStyle,Outline,Shadow,Alignment,MarginL,MarginR,"
        "MarginV,Encoding",
        f"Style: Sub,{font},{SUB_SIZE},&H00FFFFFF,&H00FFFFFF,&H00101010,&H80000000,0,0,0,0,100,100,0,0,1,2.4,0,2,90,90,34,1",
        f"Style: Chat,{font},{COMMENT_SIZE},&H20FFFFFF,&H00FFFFFF,&H40101010,&H80000000,"
        "0,0,0,0,100,100,0,0,1,1.6,0,7,0,0,0,1",
        "", "[Events]", "Format: Layer,Start,End,Style,Name,MarginL,MarginR,MarginV,Effect,Text",
    ]  # fmt: skip
    for cue in cues:
        start, end = cue["start"] - offset, cue["end"] - offset
        parts = [wrap(ass_text(part), WIDTH - 200, SUB_SIZE) for part in pick(cue, lines).split("\n") if part]
        if len(parts) == 2:
            parts[1] = "{\\c&H8AE0FF&}" + parts[1]  # the same colour as on the page
        text = "\\N".join(parts)
        if end > 0 and start < length and text:
            out.append(f"Dialogue: 1,{ass_time(start)},{ass_time(min(end, length))},Sub,,0,0,0,,{text}")
    shifted = [c | {"at": None if c["at"] is None else c["at"] - offset} for c in comments]
    shifted = [c for c in shifted if c["at"] is None or c["at"] >= 0]
    for start, lane, width, text in place_comments(shifted, length):
        y = 12 + lane * LANE
        stop = min(length, start + CROSSING)
        if stop // 10 <= start // 10:
            continue
        # A subtitle extending past the picture lengthens the MKV timeline. Keep scrolling
        # at the original speed even when the last comment has only a moment on screen.
        x = round(WIDTH - (WIDTH + width) * (stop - start) / CROSSING)
        out.append(
            f"Dialogue: 0,{ass_time(start)},{ass_time(stop)},Chat,,0,0,0,,"
            f"{{\\move({WIDTH},{y},{x},{y})}}{text}"
        )
    return "\n".join(out) + "\n"


def safe_name(title: str, video_id: str) -> str:
    cleaned = re.sub(r'[\x00-\x1f<>:"/\\|?*]+', " ", title)
    cleaned = " ".join(cleaned.split()).strip(". ")
    while len(cleaned.encode()) > 150:
        cleaned = cleaned[:-1]
    return f"{cleaned} [{video_id}]" if cleaned else video_id


def default_folder(configured: str = "") -> Path:
    if configured:
        return Path(configured).expanduser()
    return folder("YTLL_VIDEOS", Path.home() / "Videos" / "yt-lang-learn").absolute()


def save_subtitles(destination: Path, name: str, text: str) -> Path:
    """Publish a complete file with the same collision policy as a saved movie."""
    if not text.strip() or (name.endswith(".vtt") and text.strip() == "WEBVTT"):
        raise ValueError("選んだ内容で保存できる字幕がまだありません。")
    try:
        destination.mkdir(parents=True, exist_ok=True)
        with tempfile.TemporaryDirectory(prefix="ytll-", dir=destination) as work:
            made = Path(work) / "subtitles"
            made.write_text(text, encoding="utf-8")
            return keep_copy(made, destination / name)
    except OSError as error:
        raise ValueError(
            f"字幕を保存できません。空き容量と保存先を確認してください。{destination}"
        ) from error


def ffmpeg(args: list[str], cwd: str, check=None) -> None:
    with subprocess.Popen(
        ["ffmpeg", "-v", "error", "-nostdin", "-y", *args],
        cwd=cwd,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.PIPE,
        text=True,
    ) as proc:
        while True:
            try:
                _, errors = proc.communicate(timeout=0.4 if check else None)
                break
            except subprocess.TimeoutExpired:
                try:
                    check()
                except BaseException:
                    proc.kill()
                    proc.communicate()
                    raise
        if proc.returncode != 0:
            raise RuntimeError("ffmpeg: " + errors.strip()[-400:])


def make_video(
    video: dict, cues: list[dict], folder: Path, *, burn: bool, comments: bool, quality: str = "720",
    section: tuple[int, int] | None = None, say=lambda message: None, check=None,
) -> Path:  # fmt: skip
    """MKV with switchable subtitle tracks, or (burn) an MP4 with everything drawn into the picture."""
    folder.mkdir(parents=True, exist_ok=True)
    begin, end = section or (0, video["duration"] * 1000)
    name = safe_name(video["title"], video["id"])
    if section:
        name += f" {begin // 1000}-{end // 1000}s"
    with tempfile.TemporaryDirectory(prefix="ytll-", dir=folder) as work:
        chat: list[dict] = []
        if comments:
            say("コメントを取得しています")
            chat = fetch_comments(video["id"], Path(work), bool(video["tracks"].get("chat")))
        say("動画を取得しています")
        source = download_video(
            video["id"],
            Path(work),
            quality,
            section,
            lambda part: say(f"動画を取得しています ({int(part * 10) * 10}%)"),
        )
        variants = [("字幕", cues, [])]
        if chat:
            variants = [("字幕とコメント", cues, chat), ("字幕", cues, []), ("コメント", [], chat)]
        for index, (_, some_cues, some_chat) in enumerate(variants):
            path = Path(work) / f"sub{index}.ass"
            path.write_text(to_ass(some_cues, some_chat, end - begin, begin), encoding="utf-8")
        if burn:
            say("字幕を映像に書き込んでいます")
            ffmpeg(["-i", source.name, "-vf", "ass=sub0.ass", "-c:v", "libx264", "-preset", "veryfast", "-crf", "22",
                    "-pix_fmt", "yuv420p", "-c:a", "copy", "-movflags", "+faststart", "out.mp4"], work, check)  # fmt: skip
            made, target = Path(work) / "out.mp4", folder / f"{name}.mp4"
        else:
            say("字幕を動画に入れています")
            args = ["-i", source.name]
            for index in range(len(variants)):
                args += ["-i", f"sub{index}.ass"]
            args += ["-map", "0:v", "-map", "0:a?"]
            for index in range(len(variants)):
                args += ["-map", str(index + 1)]
            args += ["-c", "copy", "-disposition:s:0", "default"]
            for index, (title, _, _) in enumerate(variants):
                args += [f"-metadata:s:s:{index}", f"title={title}"]
            ffmpeg([*args, "out.mkv"], work, check)
            made, target = Path(work) / "out.mkv", folder / f"{name}.mkv"
        if check:
            check(saving=True)
        return keep_copy(made, target)


def keep_copy(made, target):
    # Preserve a previous version (for example one with a different target language).
    for suffix in range(10000):
        dest = target if not suffix else target.with_name(f"{target.stem} ({suffix}){target.suffix}")
        try:
            os.link(made, dest)
            target = dest
            break
        except FileExistsError:
            continue
    else:
        raise FileExistsError("同名のファイルが多すぎます。別の保存先を選んでください")
    return target


def repack(source: Path, cues: list[dict], folder: Path) -> Path:
    """Update our existing switchable tracks in an independent copy, keeping the streams intact."""
    if source.suffix.lower() != ".mkv" or not cues:
        raise ValueError("字幕と、以前に保存した MKV が必要です")
    meta = subprocess.run(
        [
            "ffprobe",
            "-v",
            "error",
            "-show_entries",
            "stream=codec_type,codec_name:stream_tags=title:format=duration",
            "-of",
            "json",
            str(source.resolve()),
        ],
        capture_output=True,
        text=True,
        check=True,
    )
    video = json.loads(meta.stdout)
    tracks = [s for s in video["streams"] if s["codec_type"] == "subtitle"]
    titles = [t.get("tags", {}).get("title", "") for t in tracks]
    if titles not in (["字幕"], ["字幕とコメント", "字幕", "コメント"]) or any(
        t["codec_name"] != "ass" for t in tracks
    ):
        raise ValueError("このツールで保存した切替式字幕の MKV を指定してください")
    length = round(float(video["format"]["duration"]) * 1000)
    folder.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix="ytll-", dir=folder) as work:
        dest = Path(work)
        subs = to_ass(cues, [], length)
        if ",Sub,," not in subs:
            raise ValueError("映像に該当する時間帯の字幕がありません")
        (dest / "sub.ass").write_text(subs, encoding="utf-8")
        args = ["-i", str(source.resolve()), "-i", "sub.ass"]
        maps = ["-map", "0:v", "-map", "0:a?"]
        if len(tracks) == 3:
            ffmpeg(["-i", str(source.resolve()), "-map", "0:s:2", "-c:s", "copy", "chat.ass"], work)
            lines = (dest / "chat.ass").read_text(encoding="utf-8-sig").splitlines(keepends=True)
            chat = "".join(line for line in lines if line.startswith("Dialogue:") and ",Chat,," in line)
            if not chat:
                raise ValueError("既存のコメントを取り出せませんでした")
            (dest / "both.ass").write_text(subs + chat, encoding="utf-8")
            args += ["-i", "both.ass"]
            maps += ["-map", "2:s:0", "-map", "1:s:0", "-map", "0:s:2"]
        else:
            maps += ["-map", "1:s:0"]
        args += maps + ["-c", "copy", "-disposition:s:0", "default"]
        for i, title in enumerate(titles):
            args += [f"-metadata:s:s:{i}", f"title={title}"]
        ffmpeg([*args, "out.mkv"], work)
        return keep_copy(dest / "out.mkv", folder / f"{source.stem} 字幕更新.mkv")
