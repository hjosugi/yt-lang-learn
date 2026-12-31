"""Terminal-only registration, optional synthetic test and local usage summary."""

import getpass
import subprocess
import sys
import warnings
from contextlib import closing

from . import speech, speech_usage
from .asr import PCM_BYTES_PER_SECOND, RATE
from .db import Store


def _confirm(question):
    if not sys.stdin.isatty():
        raise ValueError("入力を隠せる端末で実行してください。")
    try:
        return input(question + " [y/N] ").strip().lower() in {"y", "yes"}
    except EOFError:
        return False


def register():
    if not sys.stdin.isatty():
        raise ValueError("入力を隠せる端末で実行してください。キーを引数やパイプで渡さないでください。")
    print("このPCのキーリングに yt-lang-learn 用の OpenAI API キーを保存します。空欄で中止します。")
    with warnings.catch_warnings():
        warnings.simplefilter("error", getpass.GetPassWarning)
        try:
            key = getpass.getpass("API キー（入力は表示されません）　").strip()
        except (EOFError, getpass.GetPassWarning):
            raise ValueError("入力を中止しました。保存していません。") from None
    if not key:
        print("保存を中止しました。")
        return
    if not speech.KEY_FORMAT.fullmatch(key):
        raise ValueError("OpenAI API キーの形式を確認してください。保存していません。")
    if not _confirm("登録済みのキーを置き換えますか？" if speech.registered() else "保存しますか？"):
        print("保存を中止しました。")
        return
    speech.save_key(key)
    print("保存しました。まだ音声は送信していません。")
    print(
        "拡張メニューの「今回の認識先」で OpenAI API を選べます。事前に試す場合は ytll openai-key --test を実行してください。"
    )


def _duration(seconds):
    if 0 < seconds < 1:
        return "1秒未満"
    hours, rest = divmod(int(seconds), 3600)
    minutes, secs = divmod(rest, 60)
    return (f"{hours}時間" if hours else "") + (f"{minutes}分" if minutes else "") + f"{secs}秒"


def _cost(usd):
    if 0 < usd < 0.0001:
        return "0.0001米ドル未満"
    return f"{usd:.4f}".rstrip("0").rstrip(".") + "米ドル"


def _sample():
    spoken = subprocess.run(
        [
            "espeak-ng",
            "--stdout",
            "-v",
            "en-us",
            "-s",
            "140",
            "I would like to take the train to London tomorrow.",
        ],
        capture_output=True,
        check=True,
    )
    return subprocess.run(
        ["ffmpeg", "-v", "error", "-i", "pipe:0", "-ar", str(RATE), "-ac", "1", "-f", "s16le", "pipe:1"],
        input=spoken.stdout,
        capture_output=True,
        check=True,
    ).stdout


def _status(store):
    print("キーの登録記録あり" if speech.registered() else "キーの登録記録なし")
    report = speech_usage.usage(store)
    for period, label in (("today", "今日"), ("month", "今月")):
        m = report[period]
        print(
            f"{label}　Whisper（このPC）{_duration(m['local_seconds'])}　OpenAI API {_duration(m['api_seconds'])} "
            f"成功 {m['calls']:,}回　推定 {_cost(m['usd'])}　失敗 {m['failed']:,}回　応答未確認 {m['unconfirmed']:,}回"
        )
    print("このPCの成功分から特典適用前の料金を推定しています。テストを含み、応答未確認分は含みません。")


def command(args):
    if not (args.test or args.status):
        register()
        return
    with closing(Store()) as store:
        if args.test:
            if not speech.registered():
                raise ValueError("先に ytll openai-key で登録してください。")
            if not _confirm(
                f"約4秒の英語の合成音声だけを OpenAI に送信しますか？（推定 {_cost(speech_usage.cost(4))}）"
            ):
                print("中止しました。")
                return
            pcm = _sample()
            words, _, _ = speech.transcribe(store, pcm, "en")
            print("音声認識のテストに成功しました。" if words else "音声認識APIから文字が返りませんでした。")
            seconds = len(pcm) / PCM_BYTES_PER_SECOND
            print(f"今回 {seconds:.1f}秒　推定 {_cost(speech_usage.cost(seconds))}")
        _status(store)
