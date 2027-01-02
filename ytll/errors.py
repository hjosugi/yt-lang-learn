"""Every failure becomes words for the viewer here. The raw text goes to the log, not the screen.

A message says what failed and what to do next. An exception class whose own text is already
written that way sets `user_facing = True`.
"""

from __future__ import annotations

import re
import sys
import traceback

TAB_AUDIO = "ブラウザー右上の yt-lang-learn アイコンを押し、開始ボタンを押して再生すると、そこから先に字幕が付きます。"
URGENT = "急ぐときは、"
IF_PLAYS = "再生できる場合は、"
NO_CAPTIONS = "この動画には YouTube の字幕がありません。"
RETRY_NOTE = "ごろに自動でもう一度試します。"

# Videos this server may never read without the viewer's login. The viewer's own tab still plays them.
RESTRICTIONS = {
    "members_only": (
        r"members?[- ]only|join this channel to (?:get )?access|メンバー(?:シップ)?限定",
        "メンバー限定の動画",
    ),
    "age": (r"confirm your age|age[- ]restricted|inappropriate for some users", "年齢確認が必要な動画"),
    "private": (r"private video|video is private", "非公開の動画"),
    "paid": (r"requires payment|to (?:rent|purchase) this|premium members", "有料の動画"),
}

DISK = "このPCの空き容量が足りません。不要なファイルを消してから、もう一度試してください。"
FFMPEG = "ffmpeg が見つかりません。このPCに ffmpeg をインストールしてください。"
UNKNOWN = "原因は特定できませんでした。"
_NETWORK_TROUBLE = (
    r"timed? ?out|name resolution|name or service|network is unreachable|getaddrinfo|failed to resolve|"
    r"connection ?(?:error|refused|reset|aborted)|\bssl\b|certificate|urlopen|httperror|unable to download"
)

# What yt-dlp says, in the order to look. After the sentence: `final`, waiting will not change the
# answer; `tab`, capturing the tab still works and is worth offering.
YOUTUBE = (
    (r"no space left|disk quota", DISK, False, False),
    (r"ffmpeg (?:is )?not (?:installed|found)|ffprobe and ffmpeg not found", FFMPEG, False, False),
    (
        r"not a bot|page needs to be reloaded|http error (?:403|429)|too many requests|rate[- ]limit|try again later",
        "YouTube が一時的に取得を断っています。",
        False,
        True,
    ),
    (
        r"available in your (?:country|location)|blocked it in your country|geo[- ]?restrict",
        "お住まいの地域では公開されていない動画です。",
        True,
        True,
    ),
    (r"live event will begin|premieres? (?:in|will begin)", "配信はまだ始まっていません。", False, False),
    (
        r"still being processed|processing this video|recording is not available|live event has ended",
        "YouTube が配信の録画を準備しています。",
        False,
        False,
    ),
    (
        r"video unavailable|video is (?:un|not )available|has been removed|no longer available|"
        r"account .{0,40}terminated|copyright",
        "公開が終了しているか、利用できない動画です。",
        True,
        True,
    ),
    (
        r"requested format is not available|no video formats|unable to extract|signature extraction|nsig|"
        r"player response",
        "YouTube の仕様が変わった可能性があります。yt-lang-learn を最新版に更新してください。",
        False,
        True,
    ),
    (
        _NETWORK_TROUBLE,
        "字幕の取得で通信に失敗しました。ネットワークを確認してください。",
        False,
        True,
    ),
)

# Trouble from this machine, matched against "ExceptionName: message".
SYSTEM = (
    (r"no space left|disk quota|database or disk is full", DISK),
    (
        r"permission ?(?:error|denied)|read-only file system",
        "ファイルを読み書きできません。保存先のフォルダーの権限を確認してください。",
    ),
    (r"database is locked", "保存データを別の処理が使っています。少し待ってから、もう一度試してください。"),
    (
        r"database disk image is malformed|file is not a database",
        "保存データ (ytll.db) が壊れています。控えの ytll.db に置き換えてください。",
    ),
    (
        r"memoryerror|out of memory|cannot allocate memory",
        "このPCのメモリーが足りません。ほかのアプリを閉じてから、もう一度試してください。",
    ),
    (r"filenotfounderror.*ff(?:mpeg|probe)", FFMPEG),
    (r"ff(?:mpeg|probe)", "音声や動画を変換できませんでした。もう一度試してください。"),
    (r"timeoutexpired", "時間がかかりすぎたため中止しました。もう一度試してください。"),
    (_NETWORK_TROUBLE, "ネットワークに接続できません。接続を確認してから、もう一度試してください。"),
    (
        r"filenotfounderror",
        "必要なファイルが見つかりません。直らない場合は、yt-lang-learn を入れ直してください。",
    ),
)

AGAIN = "もう一度試しても直らない場合は、このPCを再起動してください。"
_JAPANESE = re.compile(r"[\u3040-\u30ff\u4e00-\u9fff]")
_RAW = re.compile(
    r"ERROR:|\[Errno|Traceback|--cookies|\b\w+(?:Error|Exception)\b|\b(?:ffmpeg|ffprobe|rclone|git|ssh|yt-dlp):"
)


def log(doing: str, error: object, trace: bool = False) -> None:
    print(f"ytll error: {doing}: {type(error).__name__}: {error}", file=sys.stderr, flush=True)
    if trace and isinstance(error, BaseException):
        traceback.print_exception(error)


def _find(table, detail: str):
    return next((row for row in table if re.search(row[0], detail, re.I)), None)


def restriction_in(detail: str) -> str:
    return next((key for key, (p, _) in RESTRICTIONS.items() if re.search(p, detail, re.I)), "")


def tab_notice(reason: str) -> str:
    return f"{RESTRICTIONS[reason][1]}なので、字幕を自動で取得できません。{TAB_AUDIO}"


def tab_part(message: str) -> str:
    """The sentence of a notice that sends the viewer to tab capture, for screens that word it themselves."""
    return next((s for s in (URGENT + TAB_AUDIO, IF_PLAYS + TAB_AUDIO, TAB_AUDIO) if message.endswith(s)), "")


def _ours(error: BaseException, text: str) -> bool:
    if getattr(error, "user_facing", False):
        return True
    # Exact types: a UnicodeDecodeError or a path inside an OSError is not a sentence of ours.
    plain = type(error) in (ValueError, RuntimeError, ConnectionError, InterruptedError)
    # Python's own messages start in English, even when they quote Japanese data.
    return (
        plain and bool(_JAPANESE.search(text)) and not (_RAW.search(text) or re.match(r"[a-z]+ [a-z]", text))
    )


def user_message(error: BaseException, doing: str, then: str = AGAIN) -> str:
    """`doing` names what failed (「字幕の取得」), and `then` is the step when the cause is unknown."""
    text = str(error)
    if _ours(error, text):
        return text
    if text.startswith("ERROR:"):  # yt-dlp, from a call that does not wrap it
        log(doing, error)
        if reason := restriction_in(text):
            return tab_notice(reason)
        if found := _find(YOUTUBE, text):
            return f"{doing}に失敗しました。{found[1]}"
    found = _find(SYSTEM, f"{type(error).__name__}: {text}")
    log(doing, error, trace=not found)
    return f"{doing}に失敗しました。{found[1] if found else then}"


def stored(text: str, doing: str) -> str:
    """A message already in the database. Earlier versions saved the raw text."""
    if not text or (_JAPANESE.search(text) and not _RAW.search(text)):
        return text
    if reason := restriction_in(text):
        return tab_notice(reason)
    found = _find(YOUTUBE, text) or _find(SYSTEM, text)
    return f"{doing}に失敗しました。{found[1] if found else AGAIN}"
