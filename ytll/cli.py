"""ytll: run the local server, or do one thing from the terminal."""

from __future__ import annotations

import argparse
import shutil
import subprocess
import sys
import time
from pathlib import Path

from . import __version__, launch, muse, openai_key
from .env import load_env
from .errors import log, user_message

UNIT = """[Unit]
Description=yt-lang-learn (YouTube の2言語字幕と履歴)

[Service]
ExecStart={python} -m ytll serve
Environment=PATH={path}
Restart=on-failure
Nice=0

[Install]
WantedBy=default.target
"""


BACKUP_UNIT = """[Unit]
Description=yt-lang-learn の控えを Google Drive に置く

[Service]
Type=oneshot
ExecStart={python} -m ytll backup
Environment=PATH={path}
Nice=10
"""
# The morning copy feeds the 8 a.m. reminder; the late one takes in what was reviewed that day.
BACKUP_TIMER = """[Unit]
Description=yt-lang-learn の控えを1日4回置く

[Timer]
OnCalendar=*-*-* 07,12,18,23:30
RandomizedDelaySec=60
Persistent=true

[Install]
WantedBy=timers.target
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

    muse.add_command(sub)
    key = sub.add_parser("openai-key", help="このPCのキーリングに音声認識用の OpenAI API キーを登録する")
    action = key.add_mutually_exclusive_group()
    action.add_argument(
        "--status", action="store_true", help="登録記録と今日・今月の音声認識の使用量を表示する"
    )
    action.add_argument("--test", action="store_true", help="短い合成音声を OpenAI に送って試す（従量課金）")
    timing = sub.add_parser("timings", help="保存した字幕に単語時刻を追加する")
    timing.add_argument("url")
    timing.add_argument("--align", action="store_true", help="保存済みの英語の音声と手動字幕を端末内で照合")
    browser = sub.add_parser("open", help="拡張を読み込んだ別の Brave / Chromium で学習を始める")
    browser.add_argument("url", nargs="?", help="動画 URL か ID。省略時は今日の聞き取り")
    sub.add_parser("mcp", help="Muse Code から呼び出す聞き取り用 MCP サーバー（標準入出力）")
    serve = sub.add_parser("serve", help="拡張機能と履歴ページのためのサーバーを動かす")
    serve.add_argument("--port", type=int, default=4820)

    prepare = sub.add_parser("prepare", help="1本の字幕を最後まで作る (取得 → 音声認識 → 修正と翻訳)")
    prepare.add_argument("url")

    coach = sub.add_parser("coach", help="今日の問題か指定動画の数場面にだけ Muse Code で解説を付ける")
    coach.add_argument("url", nargs="?", help="動画 URL か ID。省略時は今日の問題")
    coach.add_argument("--limit", type=int, default=3, help="解説する場面数の上限（1～12、依頼は1回）")

    polish = sub.add_parser("polish", help="既存の自動訳を Muse Code で会話の流れに合わせて調整する")
    polish.add_argument("url")
    polish.add_argument("--from", dest="start", type=parse_time, default=0)
    polish.add_argument("--batches", type=int, default=1, help="依頼回数の上限（0 は最後まで）")
    from .polish import CHUNK

    polish.add_argument("--lines", type=int, default=CHUNK, help="1回あたりの行数（1～160）")

    text = sub.add_parser("sub", help="字幕をファイルに書き出す")
    text.add_argument("url")
    text.add_argument("-f", "--format", choices=("srt", "vtt", "txt"), default="srt")
    text.add_argument("--lines", choices=("both", "source", "target"), default="both")
    text.add_argument("-o", "--output", type=Path, help="保存先フォルダー。省略時は設定の字幕の保存先")

    video = sub.add_parser("video", help="字幕とコメント付きの動画を作る")
    video.add_argument("url")
    video.add_argument("--comments", action="store_true", help="コメントを流す")
    video.add_argument("--burn", action="store_true", help="MP4 の映像に書き込む (既定は切り替えられる MKV)")
    video.add_argument("--quality", choices=("360", "480", "720", "1080"), default="720")
    video.add_argument("--from", dest="start", type=parse_time, help="始まり (例 12:30)")
    video.add_argument("--to", dest="end", type=parse_time, help="終わり")
    video.add_argument("-o", "--output", type=Path)

    pack = sub.add_parser("repack", help="保存済み MKV の字幕を、再取得せずに新しいファイルへ差し替える")
    pack.add_argument("url")
    pack.add_argument("-o", "--output", type=Path, help="保存先フォルダ。省略時は元ファイルと同じ場所")

    phrases = sub.add_parser("phrases", help="全文から覚えたいフレーズの候補を選ぶ")
    phrases.add_argument("url")

    sub.add_parser("model", help="英日翻訳モデルを取得または照合する")
    takeout = sub.add_parser("import-history", help="Google Takeout の再生履歴 JSON を取り込む")
    takeout.add_argument("path", type=Path)
    takeout.add_argument(
        "--captions", action="store_true", help="履歴にある全動画の字幕を順次取得する（サーバー稼働中）"
    )
    history = sub.add_parser("history", help="見た動画の履歴")
    history.add_argument("query", nargs="?", default="")
    sub.add_parser("review", help="今日復習するフレーズを表示する")
    sub.add_parser("git", help="フレーズと訳の修正を、設定した git のリポジトリに記録して同期する")
    agent = sub.add_parser("hermes", help="Hermes Agent からフレーズ集と聞き取りを使えるようにする")
    agent.add_argument("--test", action="store_true", help="復習待ちのフレーズを1件送って確かめる")
    backup = sub.add_parser("backup", help="Google Drive に控えを置く (rclone)")
    backup.add_argument("--remote", help="送り先 (既定は .env の YTLL_REMOTE か gdrive:yt-lang-learn)")
    service = sub.add_parser("service", help="ログイン時にサーバーが動くよう systemd に登録する")
    service.add_argument("--backup", action="store_true", help="Google Drive への控えも1日4回とる")
    return parser


def main(argv: list[str] | None = None) -> int:
    load_env()
    args = build_parser().parse_args(argv)
    try:
        return COMMANDS[args.command](args) or 0
    except KeyboardInterrupt:
        return 130
    except Exception as error:
        print(f"ytll: {user_message(error, 'コマンドの実行')}", file=sys.stderr)
        return 1


def cmd_timings(args):
    from contextlib import closing

    from .db import Store
    from .timing import prepare
    from .youtube import video_id_of

    with closing(Store()) as store:
        count = prepare(store, video_id_of(args.url), align_audio=args.align)
        print(f"単語時刻 {count}件を保存しました")


def cmd_mcp(_args):
    from .muse_server import serve

    serve()


def cmd_serve(args) -> None:
    from .server import serve

    try:
        serve(args.port)
    except OSError as error:
        log("サーバーの起動", error)
        raise RuntimeError(
            f"ポート {args.port} を使えません。すでに動いていないか確認してください。"
        ) from error


def open_video(url: str):
    from .db import Store
    from .engine import Engine
    from .youtube import video_id_of

    store = Store()
    engine = Engine(store)
    video_id = video_id_of(url)
    store.touch_video(video_id)
    if not store.video(video_id)["source"] or engine.needs_fetch(store.video(video_id)):
        engine.fetch(video_id, wait=True)
    return store, engine, store.video(video_id)


def cmd_prepare(args) -> None:
    store, engine, video = open_video(args.url)
    print(f"{video['title']} ({video['duration'] // 60} 分)")
    try:
        engine.prepare(video["id"], lambda message: print(f"  {message}", flush=True))
        found = store.video(video["id"])
        cues = store.cues(found["id"], engine.target(found))
        print(f"字幕 {len(cues)} 件、うち翻訳済み {sum(bool(c['tr']) for c in cues)} 件")
    finally:
        engine.close()
        store.close()


def cmd_coach(args):
    from contextlib import closing

    from . import coach
    from .ai import AI
    from .db import Store
    from .youtube import video_id_of

    with closing(Store()) as store:
        count = coach.run(store, AI(), video_id_of(args.url) if args.url else None, args.limit)
        print(f"{count}場面の解説を保存しました" if count else "新しく解説が必要な場面はありません")


def cmd_polish(args):
    from . import polish
    from .db import Store
    from .engine import Engine
    from .youtube import video_id_of

    store = Store()
    try:
        n = polish.run(
            store,
            video_id_of(args.url),
            Engine(store),
            args.batches,
            lambda s: print(s, flush=True),
            args.start,
            args.lines,
        )
        if not n:
            print("調整する字幕はありません")
    finally:
        store.close()


def cmd_model(_args) -> None:
    from .localmt import install

    print(f"英日翻訳モデルを確認しました　{install()}")


def cmd_import(args) -> None:
    from .db import Store
    from .history import import_takeout

    store = Store()
    try:
        counts = import_takeout(store, args.path, captions=args.captions)
        print(
            f"再生履歴を {counts['added']} 件追加、重複 {counts['duplicates']} 件、対象外 {counts['skipped']} 件"
        )
        if args.captions:
            print(f"字幕の取得待ちに {counts['queued']} 本を追加しました。ytll serve で処理します")
    finally:
        store.close()


def cmd_sub(args) -> None:
    from .export import TEXT_FORMATS, default_folder, safe_name, save_subtitles

    store, engine, video = open_video(args.url)
    cues = store.cues(video["id"], engine.target(video))
    if not cues:
        raise RuntimeError("字幕がまだありません。先に ytll prepare を実行してください")
    folder = args.output or default_folder(store.settings()["subtitle_dir"])
    name = f"{safe_name(video['title'], video['id'])}.{args.format}"
    print(save_subtitles(folder, name, TEXT_FORMATS[args.format](cues, args.lines)))


def cmd_video(args) -> None:
    from . import drive
    from .export import default_folder, make_video

    store, engine, video = open_video(args.url)
    if args.start is not None and args.end is None or args.end is not None and args.end <= (args.start or 0):
        raise RuntimeError("--from と --to で範囲を指定してください (例 --from 10:00 --to 12:00)")
    section = (args.start or 0, args.end) if args.end is not None else None
    settings = store.settings()
    path = make_video(
        video, store.cues(video["id"], engine.target(video)), args.output or default_folder(settings["video_dir"]),
        burn=args.burn, comments=args.comments, quality=args.quality, section=section,
        say=lambda message: print(f"  {message}", flush=True),
    )  # fmt: skip
    if not section:
        store.remember_media(video["id"], path)
    if not args.output and settings["video_drive"] == "on" and store.settings()["video_drive"] == "on":
        drive.enqueue(store, video["id"], path)
    print(path)


def cmd_repack(args) -> None:
    from contextlib import closing

    from .db import Store
    from .export import repack
    from .text import target_for
    from .youtube import video_id_of

    with closing(Store()) as store:
        vid = video_id_of(args.url)
        video = store.video(vid)
        src = store.media(vid)
        if not video or not src:
            raise ValueError("この動画の保存済み MKV がありません")
        print(
            repack(
                src, store.cues(vid, target_for(store.settings(), video["lang"])), args.output or src.parent
            )
        )


def cmd_phrases(args) -> None:
    store, engine, video = open_video(args.url)
    engine.find_phrases(video["id"])
    for p in store.rows("SELECT * FROM phrases WHERE video_id=? ORDER BY start", video["id"]):
        print(
            f"{p['start'] // 60000}:{p['start'] // 1000 % 60:02}  {p['text']}\n      {p['tr']}  {p['note']}"
        )


def cmd_history(args) -> None:
    from .db import Store

    for v in Store().history(args.query, limit=-1):
        when = time.strftime("%Y-%m-%d %H:%M", time.localtime(v["last_at"]))
        print(
            f"{when}  {v['watched_ms'] // 60000:>4} 分  {v['times']} 回  {v['title']}  https://youtu.be/{v['id']}"
        )


def cmd_review(_args) -> None:
    from .db import Store
    from .listening import lesson

    store = Store()
    try:
        today = lesson(store)
        count = len(today["cards"])
        print(f"今日の聞き取り　{count}問　http://127.0.0.1:4820/#review")
        for card in today["cards"]:
            if card["video_id"]:
                print(f"  https://youtu.be/{card['video_id']}?t={max(0, card['start'] // 1000 - 1)}")
    finally:
        store.close()


def cmd_backup(args) -> None:
    from .backup import backup
    from .db import Store

    print(f"{backup(Store(), args.remote)} に保存しました")


def cmd_git(_args) -> None:
    from contextlib import closing

    from . import notes
    from .db import Store

    with closing(Store()) as store:
        done = notes.sync(store)
        if done.get("mode") == "local":
            print(f"{done['folder']} に保存しました")
            return
        taken = done["taken"]
        print(
            f"{done['folder']}　" + (f"{done['commit']} に記録しました" if done["committed"] else "変更なし")
        )
        if any(taken.values()):
            print(f"ほかのPCから　追加 {taken['added']}　変更 {taken['changed']}　削除 {taken['removed']}")
        if not done["remote"]:
            print("リモートがないため、このPCだけに記録しています")


def cmd_hermes(args) -> None:
    from contextlib import closing

    from . import hermes
    from .db import Store

    hermes.setup()
    if args.test:
        with closing(Store()) as store:
            settings = store.settings()
            to, host = settings["hermes_to"], settings["hermes_host"]
            hermes.send(store.phrase_page("due", "", 0)["items"][:1], to, host)
            print(f"{host or 'このPC'} の Hermes から {to} に1件送りました")


def service_units(backup: bool) -> dict[str, str]:
    """File name -> contents."""
    # The AI CLIs, ffmpeg and rclone are found through PATH, which systemd does not take over.
    tools = ("muse", "claude", "codex", "hermes", "git", "ffmpeg", "rclone", "node", "deno")
    folders = [str(Path(found).parent) for tool in tools if (found := shutil.which(tool))]
    values = {"python": sys.executable, "path": ":".join(dict.fromkeys([*folders, "/usr/bin"]))}
    units = {"ytll.service": UNIT.format(**values)}
    if backup:
        units |= {"ytll-backup.service": BACKUP_UNIT.format(**values), "ytll-backup.timer": BACKUP_TIMER}
    return units


def cmd_service(args) -> None:
    folder = Path.home() / ".config" / "systemd" / "user"
    folder.mkdir(parents=True, exist_ok=True)
    units = service_units(args.backup)
    for name, text in units.items():
        (folder / name).write_text(text, encoding="utf-8")
    started = [name for name, text in units.items() if "[Install]" in text]
    subprocess.run(["systemctl", "--user", "daemon-reload"], check=True)
    subprocess.run(["systemctl", "--user", "enable", *started], check=True)
    subprocess.run(["systemctl", "--user", "restart", *started], check=True)  # also after an update
    print(f"{folder} に {', '.join(started)} を登録して起動しました")
    print(f"止めるときは systemctl --user disable --now {' '.join(started)}")


COMMANDS = {
    "openai-key": openai_key.command,
    "timings":cmd_timings,
    "open":launch.study_browser, "study":muse.study, "mcp":cmd_mcp, "serve": cmd_serve, "prepare": cmd_prepare, "sub": cmd_sub, "video": cmd_video, "repack": cmd_repack, "phrases": cmd_phrases,
    "coach":cmd_coach, "polish":cmd_polish, "muse": muse.command, "model": cmd_model, "import-history": cmd_import,
    "history": cmd_history, "review": cmd_review, "git": cmd_git, "hermes": cmd_hermes, "backup": cmd_backup, "service": cmd_service,
}  # fmt: skip
