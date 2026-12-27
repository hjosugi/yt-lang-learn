"""ytll: run the local server, or do one thing from the terminal."""

from __future__ import annotations

import argparse
import shutil
import subprocess
import sys
import time
from pathlib import Path

from . import __version__
from .env import load_env

UNIT = """[Unit]
Description=yt-lang-learn (YouTube の2言語字幕と履歴)

[Service]
ExecStart={python} -m ytll serve
Environment=PATH={path}
Restart=on-failure
Nice=10

[Install]
WantedBy=default.target
"""


def parse_time(value: str) -> int:
    """'1:23:45', '12:30' or '90' in milliseconds."""
    try:
        seconds = 0.0
        for part in value.split(":"):
            seconds = seconds * 60 + float(part)
    except ValueError as error:
        raise argparse.ArgumentTypeError(f"時刻として読めません: {value}") from error
    return int(seconds * 1000)


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="ytll", description="YouTube を2言語字幕で見て、フレーズを残し、復習する"
    )
    parser.add_argument("--version", action="version", version=__version__)
    sub = parser.add_subparsers(dest="command", required=True)

    serve = sub.add_parser("serve", help="拡張機能と履歴ページのためのサーバーを動かす")
    serve.add_argument("--port", type=int, default=4820)

    prepare = sub.add_parser("prepare", help="1本の字幕を最後まで作る (取得 → 音声認識 → 修正と翻訳)")
    prepare.add_argument("url")

    text = sub.add_parser("sub", help="字幕をファイルに書き出す")
    text.add_argument("url")
    text.add_argument("-f", "--format", choices=("srt", "vtt", "txt"), default="srt")
    text.add_argument("--lines", choices=("both", "source", "target"), default="both")
    text.add_argument("-o", "--output", type=Path, default=Path("."))

    video = sub.add_parser("video", help="字幕とコメント付きの動画を作る")
    video.add_argument("url")
    video.add_argument("--comments", action="store_true", help="コメントを流す")
    video.add_argument("--burn", action="store_true", help="MP4 の映像に書き込む (既定は切り替えられる MKV)")
    video.add_argument("--quality", choices=("360", "480", "720", "1080"), default="720")
    video.add_argument("--from", dest="start", type=parse_time, help="始まり (例 12:30)")
    video.add_argument("--to", dest="end", type=parse_time, help="終わり")
    video.add_argument("-o", "--output", type=Path)

    phrases = sub.add_parser("phrases", help="全文から覚えたいフレーズの候補を選ぶ")
    phrases.add_argument("url")

    history = sub.add_parser("history", help="見た動画の履歴")
    history.add_argument("query", nargs="?", default="")
    sub.add_parser("review", help="今日復習するフレーズを表示する")
    backup = sub.add_parser("backup", help="Google Drive に控えを置く (rclone)")
    backup.add_argument("--remote", help="送り先 (既定は .env の YTLL_REMOTE か gdrive:yt-lang-learn)")
    sub.add_parser("service", help="ログイン時にサーバーが動くよう systemd に登録する")
    return parser


def main(argv: list[str] | None = None) -> int:
    load_env()
    args = build_parser().parse_args(argv)
    try:
        return COMMANDS[args.command](args) or 0
    except KeyboardInterrupt:
        return 130
    except Exception as error:
        print(f"ytll: {error}", file=sys.stderr)
        return 1


def cmd_serve(args) -> None:
    from .server import serve

    try:
        serve(args.port)
    except OSError as error:
        raise RuntimeError(
            f"ポート {args.port} を使えません。すでに動いていないか確認してください ({error})"
        ) from error


def open_video(url: str):
    from .db import Store
    from .engine import Engine
    from .youtube import video_id_of

    store = Store()
    engine = Engine(store)
    video_id = video_id_of(url)
    store.touch_video(video_id)
    if not store.video(video_id)["source"]:
        engine.fetch(video_id, wait=True)
    return store, engine, store.video(video_id)


def cmd_prepare(args) -> None:
    store, engine, video = open_video(args.url)
    print(f"{video['title']} ({video['duration'] // 60} 分)")
    engine.start()
    engine.want_all(video["id"])
    shown = ""
    while True:
        time.sleep(1)
        video = store.video(video["id"])
        status = " / ".join(engine.status.get(video["id"], {}).values())
        if status != shown:
            shown = status
            print(f"  {status}", flush=True)
        view = engine.views[video["id"]]
        settings = store.settings()
        if engine.next_slot(video, view, settings) is not None:
            continue
        target = engine.target(video)
        left = store.pending_units(video["id"], target, 0, 1 << 60)
        left = [u for u in left if engine._tries.get((video["id"], target, u.start), 0) < 2]
        if not left or not engine.ai.candidates(settings["ai"]):
            break
    engine.close()
    cues = store.cues(video["id"], target)
    done = sum(1 for cue in cues if cue["tr"])
    print(f"字幕 {len(cues)} 件、うち翻訳済み {done} 件")


def cmd_sub(args) -> None:
    from .export import TEXT_FORMATS, safe_name

    store, engine, video = open_video(args.url)
    cues = store.cues(video["id"], engine.target(video))
    if not cues:
        raise RuntimeError("字幕がまだありません。先に ytll prepare を実行してください")
    args.output.mkdir(parents=True, exist_ok=True)
    path = args.output / f"{safe_name(video['title'], video['id'])}.{args.format}"
    path.write_text(TEXT_FORMATS[args.format](cues, args.lines), encoding="utf-8")
    print(path)


def cmd_video(args) -> None:
    from .export import default_folder, make_video

    store, engine, video = open_video(args.url)
    if args.start is not None and args.end is None or args.end is not None and args.end <= (args.start or 0):
        raise RuntimeError("--from と --to で範囲を指定してください (例 --from 10:00 --to 12:00)")
    section = (args.start or 0, args.end) if args.end is not None else None
    path = make_video(
        video, store.cues(video["id"], engine.target(video)), args.output or default_folder(),
        burn=args.burn, comments=args.comments, quality=args.quality, section=section,
        say=lambda message: print(f"  {message}", flush=True),
    )  # fmt: skip
    print(path)


def cmd_phrases(args) -> None:
    store, engine, video = open_video(args.url)
    engine.find_phrases(video["id"])
    for p in store.rows("SELECT * FROM phrases WHERE video_id=? ORDER BY start", video["id"]):
        print(
            f"{p['start'] // 60000}:{p['start'] // 1000 % 60:02}  {p['text']}\n      {p['tr']}  {p['note']}"
        )


def cmd_history(args) -> None:
    from .db import Store

    for v in Store().history(args.query):
        when = time.strftime("%Y-%m-%d %H:%M", time.localtime(v["last_at"]))
        print(
            f"{when}  {v['watched_ms'] // 60000:>4} 分  {v['times']} 回  {v['title']}  https://youtu.be/{v['id']}"
        )


def cmd_review(_args) -> None:
    from .db import Store
    from .review import due

    cards = due(Store())
    print(f"今日の復習: {len(cards)} 件  http://127.0.0.1:4820/#review")
    for card in cards:
        print(f"  {card['text']}  —  {card['tr']}")


def cmd_backup(args) -> None:
    from .backup import backup
    from .db import Store

    print(f"{backup(Store(), args.remote)} に保存しました")


def cmd_service(_args) -> None:
    path = Path.home() / ".config" / "systemd" / "user" / "ytll.service"
    # The AI CLIs, ffmpeg and rclone are found through PATH, which systemd does not take over.
    tools = ("claude", "codex", "hermes", "ffmpeg", "rclone", "node", "deno")
    folders = [str(Path(found).parent) for tool in tools if (found := shutil.which(tool))]
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(UNIT.format(python=sys.executable, path=":".join(dict.fromkeys([*folders, "/usr/bin"]))))
    subprocess.run(["systemctl", "--user", "daemon-reload"], check=True)
    subprocess.run(["systemctl", "--user", "enable", "--now", "ytll.service"], check=True)
    print(f"{path} を登録して起動しました。止めるときは systemctl --user disable --now ytll")


COMMANDS = {
    "serve": cmd_serve, "prepare": cmd_prepare, "sub": cmd_sub, "video": cmd_video, "phrases": cmd_phrases,
    "history": cmd_history, "review": cmd_review, "backup": cmd_backup, "service": cmd_service,
}  # fmt: skip
