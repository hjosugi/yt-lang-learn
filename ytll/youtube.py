"""Everything that comes from YouTube, through yt-dlp and the options youtube-tools uses."""

from __future__ import annotations

import json
import re
from pathlib import Path

from ytcli.download.client import base_options, ensure_ca_bundle
from ytcli.subtitles.languages import best_match

from .errors import AGAIN, RESTRICTIONS, UNKNOWN, YOUTUBE, log, restriction_in, tab_notice
from .text import Unit, base_lang, lines_to_units, mark_turns, parse_json3, to_units

VIDEO_ID = re.compile(r"[A-Za-z0-9_-]{11}")
ID_IN_URL = re.compile(r"(?:v=|youtu\.be/|/shorts/|/live/|/embed/)([A-Za-z0-9_-]{11})")


class YouTubeError(RuntimeError):
    """Its text is shown to the viewer. `final` means that waiting will not help."""

    user_facing = True

    def __init__(self, message: str, final: bool = False, tab: bool = False) -> None:
        super().__init__(message)
        self.final, self.tab = final, tab


def restriction(error: Exception) -> str:
    """Why only the viewer's tab can reach this video, or "" when that is not the reason."""
    if not isinstance(error, YouTubeError):
        return ""
    # The reason yt-dlp gave, not our sentence about it.
    return restriction_in(str(error.__cause__ or error))


def tab_restriction(video: dict) -> str:
    """The restriction remembered for a stored video."""
    return next((key for key in RESTRICTIONS if video.get("tracks", {}).get(key)), "")


def _failed(what: str, error: Exception, *, saving: bool = False) -> YouTubeError:
    """yt-dlp speaks English and names command-line flags. That goes to the log, not the screen."""
    detail = str(error)
    log(what, error)
    if reason := restriction_in(detail):
        if saving:
            return YouTubeError(f"{RESTRICTIONS[reason][1]}は、このアプリでは保存できません。", final=True)
        return YouTubeError(tab_notice(reason))
    for pattern, advice, final, tab in YOUTUBE:
        if re.search(pattern, detail, re.I):
            return YouTubeError(f"{what}。{advice}", final=final, tab=tab)
    return YouTubeError(f"{what}。{AGAIN if saving else UNKNOWN}", tab=True)


def video_id_of(value: str) -> str:
    if VIDEO_ID.fullmatch(value):
        return value
    found = ID_IN_URL.search(value)
    if not found:
        raise YouTubeError(f"YouTube の動画 URL ではありません: {value}")
    return found[1]


def watch_url(video_id: str) -> str:
    return f"https://www.youtube.com/watch?v={video_id}"


def _quiet(_message: str) -> None:
    pass


# Running the player's JavaScript and listing every stream is most of the wait, and is only needed
# for pictures. Anything that fails with these options is tried again without them.
QUICK = {"extractor_args": {"youtube": {"player_skip": ["js"], "skip": ["hls", "dash"]}}}


def warm() -> None:
    """Load yt-dlp ahead of the first video."""
    import yt_dlp

    yt_dlp.YoutubeDL({"quiet": True}).close()


class Look:
    """One look-up of a video. Subtitles are fetched through the same yt-dlp session."""

    def __init__(self, video_id: str, thorough: bool = False) -> None:
        ensure_ca_bundle()
        self.id = video_id
        self.quick = not thorough
        try:
            self.info = self._read(QUICK if self.quick else {})
        except Exception as error:
            if thorough or restriction(error):
                raise
            self.quick = False
            self.info = self._read({})
        self.manual = {k: v for k, v in (self.info.get("subtitles") or {}).items() if k != "live_chat"}
        self.auto = self.info.get("automatic_captions") or {}
        self.live = self.info.get("live_status") or ""
        self.has_chat = "live_chat" in (self.info.get("subtitles") or {})
        self.lang = base_lang(self.info.get("language")) or self._guess_lang()

    def _read(self, options: dict) -> dict:
        import yt_dlp

        self._ydl = yt_dlp.YoutubeDL(base_options(_quiet) | {"skip_download": True} | options)
        # Otherwise a link is built for every caption track, in some 160 languages and seven formats.
        # An optional optimization. Do not depend on a private yt-dlp attribute for correctness.
        ie = self._ydl.get_info_extractor("Youtube")
        if hasattr(ie, "_SUBTITLE_FORMATS"):
            ie._SUBTITLE_FORMATS = ("json3",)
        try:
            return self._ydl.extract_info(watch_url(self.id), download=False, process=False)
        except Exception as error:  # yt-dlp raises many shapes of DownloadError
            self._ydl.close()
            raise _failed("字幕を取得できません", error) from error

    def _guess_lang(self) -> str:
        """The spoken language: YouTube marks its own recognition of it with '-orig'."""
        spoken = [base_lang(code) for code in self.auto if code.endswith("-orig")]
        if len(set(spoken)) == 1:
            return spoken[0]
        if len(self.manual) == 1:
            return base_lang(next(iter(self.manual)))
        return ""

    def spoken_track(self) -> tuple[str, list[Unit]] | None:
        """Subtitles in the spoken language: human-made first, then YouTube's recognition."""
        if not self.lang:
            return None
        code = best_match(self.lang, sorted(self.manual))
        if code:
            return f"manual:{code}", self._units(self.manual[code], code)
        code = best_match(f"{self.lang}-orig", sorted(self.auto)) or best_match(
            self.lang, sorted(c for c in self.auto if c.endswith("-orig"))
        )
        if not code and self.lang in self.auto and not any(c.endswith("-orig") for c in self.auto):
            code = self.lang
        if code:
            return f"auto:{code}", self._units(self.auto[code], code)
        return None

    def human_track(self, lang: str) -> tuple[str, list[Unit]] | None:
        """A human-made translation, when the uploader provides one."""
        code = best_match(lang, sorted(self.manual))
        return (f"manual:{code}", self._units(self.manual[code], code)) if code else None

    def _units(self, formats: list[dict], lang: str) -> list[Unit]:
        url = next((f["url"] for f in formats if f.get("ext") == "json3" and f.get("url")), None)
        if not url:
            raise YouTubeError("字幕の取得先がありません")
        try:
            with self._ydl.urlopen(url) as response:
                data = json.loads(response.read())
        except Exception as error:
            raise _failed("字幕を取得できません", error) from error
        words, word_level = parse_json3(data)
        words, self.last_turns = mark_turns(words)
        self.last_words = words if word_level else []
        return to_units(words, lang, turns=self.last_turns) if word_level else lines_to_units(words)


AUDIO_FORMATS = ("webm", "m4a", "opus", "ogg", "mp4", "mkv", "mp3", "aac")


def cached_audio(video_id: str, folder: Path, *, include_partial=False):
    """Only files matching the yt-dlp output template in the managed cache."""
    if not VIDEO_ID.fullmatch(video_id) or folder.is_symlink() or not folder.is_dir():
        return
    for ext in AUDIO_FORMATS:
        for suffix in ("", ".part", ".ytdl", ".part.ytdl") if include_partial else ("",):
            path = folder / f"{video_id}.{ext}{suffix}"
            if not path.is_symlink() and path.is_file():
                yield path


def download_audio(video_id: str, folder: Path, progress=None) -> Path:
    """The smallest audio stream; speech recognition only needs 16 kHz mono."""
    import yt_dlp

    ensure_ca_bundle()
    if not VIDEO_ID.fullmatch(video_id) or folder.is_symlink():
        raise YouTubeError("音声の一時保存先を確認してください")
    folder.mkdir(parents=True, exist_ok=True)
    done = next(cached_audio(video_id, folder), None)
    if done:
        return done

    def hook(event: dict) -> None:
        total = event.get("total_bytes") or event.get("total_bytes_estimate")
        if progress and total and event.get("downloaded_bytes"):
            progress(event["downloaded_bytes"] / total)

    options = base_options(_quiet) | {
        # "worstaudio" would turn every preference around, and pick a dubbed voice over the real one.
        "format": "bestaudio[abr>=40]/bestaudio/best",
        "format_sort": ["lang", "+abr"],
        "outtmpl": str(folder / "%(id)s.%(ext)s"),
        "progress_hooks": [hook],
        "retries": 3,
        "fragment_retries": 3,
        "updatetime": False,
    }
    for extra in (QUICK, {}):
        try:
            with yt_dlp.YoutubeDL(options | extra) as ydl:
                ydl.download([watch_url(video_id)])
        except Exception as error:
            if extra:
                continue
            raise _failed("字幕にする音声を取得できません", error) from error
        if done := next(cached_audio(video_id, folder), None):
            return done
    raise YouTubeError("音声ファイルができませんでした")


def fetch_comments(video_id: str, folder: Path, live_chat: bool, limit: int = 300) -> list[dict]:
    """Comments as [{at: ms or None, text, likes}]. Archives of streams keep their live chat."""
    import yt_dlp

    ensure_ca_bundle()
    folder.mkdir(parents=True, exist_ok=True)
    if live_chat:
        options = base_options(_quiet) | {
            "skip_download": True,
            "writesubtitles": True,
            "subtitleslangs": ["live_chat"],
            "outtmpl": str(folder / "%(id)s.%(ext)s"),
        }
        with yt_dlp.YoutubeDL(options) as ydl:
            ydl.download([watch_url(video_id)])
        path = folder / f"{video_id}.live_chat.json"
        return parse_live_chat(path) if path.exists() else []
    options = base_options(_quiet) | {
        "skip_download": True,
        "getcomments": True,
        "extractor_args": {"youtube": {"max_comments": [str(limit), "all", "0"], "comment_sort": ["top"]}},
    }
    with yt_dlp.YoutubeDL(options) as ydl:
        info = ydl.extract_info(watch_url(video_id), download=False)
    return [
        {
            "at": time_in_text(c.get("text") or ""),
            "text": c.get("text") or "",
            "likes": c.get("like_count") or 0,
        }
        for c in info.get("comments") or []
        if c.get("parent", "root") == "root"
    ]


TIME_IN_TEXT = re.compile(r"(?<![\d:])(?:(\d{1,2}):)?(\d{1,2}):(\d{2})(?![\d:])")


def time_in_text(text: str) -> int | None:
    found = TIME_IN_TEXT.search(text)
    if not found:
        return None
    hours, minutes, seconds = (int(part or 0) for part in found.groups())
    return ((hours * 60 + minutes) * 60 + seconds) * 1000


def parse_live_chat(path: Path) -> list[dict]:
    comments = []
    with path.open(encoding="utf-8") as handle:
        for raw in handle:
            try:
                action = json.loads(raw)["replayChatItemAction"]
                at = int(action["videoOffsetTimeMsec"])
                actions = action.get("actions") or []
            except (KeyError, IndexError, ValueError, TypeError):
                continue
            for message in actions:
                try:
                    item = message["addChatItemAction"]["item"]["liveChatTextMessageRenderer"]
                    text = "".join(run.get("text") or _emoji(run) for run in item["message"]["runs"]).strip()
                except (KeyError, AttributeError, TypeError):
                    continue
                if text and at >= 0:
                    comments.append({"at": at, "text": text, "likes": 0})
    return comments


def _emoji(run: dict) -> str:
    """Standard emoji are kept; channel stamps are pictures and have no character."""
    code = (run.get("emoji") or {}).get("emojiId") or ""
    return code if len(code) <= 8 and not code.isascii() else ""


def download_video(video_id: str, folder: Path, quality: str, section=None, progress=None) -> Path:
    """An MP4, or an exact part of one when `section` is (start_ms, end_ms)."""
    import yt_dlp
    from yt_dlp.utils import download_range_func
    from ytcli.download.formats import build_format_sort, build_video_format

    ensure_ca_bundle()

    def hook(event: dict) -> None:
        total = event.get("total_bytes") or event.get("total_bytes_estimate")
        if progress and total and event.get("downloaded_bytes"):
            progress(event["downloaded_bytes"] / total)

    options = base_options(_quiet) | {
        "format": build_video_format(quality, "mp4"),
        "format_sort": build_format_sort(quality, "mp4"),
        "merge_output_format": "mp4",
        "outtmpl": str(folder / "video.%(ext)s"),
        "progress_hooks": [hook],
        "retries": 3,
        "fragment_retries": 3,
    }
    if section:
        start, end = (ms / 1000 for ms in section)
        # Without the re-encode a cut starts at the previous keyframe and subtitles drift.
        options |= {
            "download_ranges": download_range_func(None, [(start, end)]),
            "force_keyframes_at_cuts": True,
        }
    try:
        with yt_dlp.YoutubeDL(options) as ydl:
            ydl.download([watch_url(video_id)])
    except Exception as error:
        raise _failed("動画を取得できません", error, saving=True) from error
    found = next((p for p in folder.glob("video.*") if p.suffix != ".part"), None)
    if not found:
        raise YouTubeError("動画ファイルができませんでした")
    return found
