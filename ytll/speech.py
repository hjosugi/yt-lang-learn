"""Meter local speech and an explicitly requested OpenAI transcription. Never persist audio or keys."""

from __future__ import annotations

import getpass
import io
import re
import subprocess
import sys
import warnings
import wave
from contextlib import closing
from datetime import date

from .db import Store, data_dir
from .text import Word, base_lang

MODEL = "gpt-transcribe"
USD_PER_MINUTE = 0.0045
ATTRIBUTES = ("application", "yt-lang-learn", "service", "openai-transcription")


def registered():
    # A local marker lets us draw the menu without opening the desktop keyring.
    return (data_dir() / "openai-registered").is_file()


def _keyring(action, key=None):
    options = ["--label=yt-lang-learn OpenAI"] if action == "store" else []
    try:
        result = subprocess.run(
            ["secret-tool", action, *options, *ATTRIBUTES],
            input=key or "",
            text=True,
            capture_output=True,
            timeout=30,
        )
    except (OSError, subprocess.SubprocessError, UnicodeError):
        raise ValueError(
            "このPCのキーリングを開けません。secret-tool とログイン状態を確認してください。"
        ) from None
    if result.returncode:
        raise ValueError("キーリングにアクセスできません。登録とロック状態を確認してください。")
    return result.stdout.strip()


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
    if not re.fullmatch(r"sk-[a-zA-Z0-9_-]{20,}", key):
        raise ValueError("OpenAI API キーの形式を確認してください。保存していません。")
    if not _confirm("登録済みのキーを置き換えますか？" if registered() else "保存しますか？"):
        print("保存を中止しました。")
        return
    _keyring("store", key)
    data_dir().mkdir(parents=True, exist_ok=True)
    (data_dir() / "openai-registered").touch(mode=0o600)
    print("保存しました。まだ音声は送信していません。")
    print(
        "動画の拡張メニューで「今回だけ」を選んで開始します。事前に試す場合は ytll openai-key --test を実行してください。"
    )


def record(store, day, kind, samples, count=1):
    # Use sample counts, independent of playback speed and timestamp overlap.
    store.run(
        "INSERT INTO speech_usage VALUES(?,?,?,?) ON CONFLICT(day,kind) DO UPDATE SET "
        "samples=samples+excluded.samples, calls=calls+excluded.calls",
        day,
        kind,
        samples,
        count,
    )


def local(store, samples):
    if samples is not None and len(samples):
        record(store, date.today().isoformat(), "local", len(samples))


def usage(store):
    today = date.today().isoformat()
    rows = store.rows(
        "SELECT * FROM speech_usage WHERE day BETWEEN ? AND ? AND calls>0", today[:8] + "01", today
    )

    def period(start):
        def total(kind, field):
            return sum(r[field] for r in rows if r["day"] >= start and r["kind"] == kind)

        remote = total("api", "samples") / 16000
        return {
            "local_seconds": total("local", "samples") / 16000,
            "api_seconds": remote,
            "calls": total("api", "calls"),
            "usd": round(remote * USD_PER_MINUTE / 60, 8),
            "unconfirmed": total("pending", "calls"),
            "pending_seconds": total("pending", "samples") / 16000,
            "failed": total("failed", "calls"),
        }

    return {
        "today": period(today),
        "month": period(today[:8] + "01"),
        "date": today,
        "model": MODEL,
        "usd_per_minute": USD_PER_MINUTE,
    }


def _wav(pcm):
    buf = io.BytesIO()
    with wave.open(buf, "wb") as out:
        out.setparams((1, 2, 16000, 0, "NONE", ""))
        out.writeframes(pcm)
    return buf.getvalue()


def transcribe(store, pcm, lang="", rate=1.0, *, active=None):
    """One upload, no redirects or retries. A lost reply might still be billed."""
    import httpx

    if not pcm or len(pcm) % 2:
        raise ValueError("音声を確認してください。")
    key = _keyring("lookup")
    if not re.fullmatch(r"sk-[a-zA-Z0-9_-]{20,}", key):
        raise ValueError("OpenAI API キーを登録し直してください。")
    data = {"model": MODEL}
    if lang:
        data["languages[]"] = lang
    day, samples = date.today().isoformat(), len(pcm) // 2
    audio = _wav(pcm)
    # The user can stop while the keyring is waiting to be unlocked.
    if active is not None and not active():
        raise ValueError("送信を中止しました。")
    record(store, day, "pending", samples)
    try:
        response = httpx.post(
            "https://api.openai.com/v1/audio/transcriptions",
            headers={"Authorization": "Bearer " + key},
            data=data,
            files={"file": ("speech.wav", audio, "audio/wav")},
            timeout=12,
            follow_redirects=False,
            trust_env=False,
        )
    except Exception:
        raise ValueError("音声認識APIの応答を確認できませんでした。課金の有無は不明です。") from None
    with store.transaction():
        record(store, day, "pending", -samples, -1)
        record(store, day, "api" if response.is_success else "failed", samples)
    if not response.is_success:
        detail = {
            401: "API キーを確認してください。",
            403: "権限を確認してください。",
            429: "利用枠か送信頻度を確認してください。",
        }
        raise ValueError(
            f"音声認識APIでエラー（{response.status_code}）。" + detail.get(response.status_code, "")
        )
    try:
        result = response.json()
        text = result["text"].strip()
        codes = result.get("languages") or []
        language = lang or (base_lang(codes[0]["code"]) if codes else "")
    except (AttributeError, IndexError, TypeError, KeyError, ValueError):
        raise ValueError("音声認識APIの結果を読み取れませんでした。") from None
    # File transcription gives a whole utterance, not individual word times.
    words = [Word(0, max(1, round(samples * rate / 16)), text)] if text else []
    return words, language, 1.0 if language else 0.0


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


def command(args):
    if not (args.test or args.status):
        register()
        return
    with closing(Store()) as store:
        if args.test:
            if not registered():
                raise ValueError("先に ytll openai-key で登録してください。")
            if not _confirm(
                f"約4秒の英語の合成音声だけを OpenAI に送信しますか？（推定 {_cost(4 * USD_PER_MINUTE / 60)}）"
            ):
                print("中止しました。")
                return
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
            converted = subprocess.run(
                [
                    "ffmpeg",
                    "-v",
                    "error",
                    "-i",
                    "pipe:0",
                    "-ar",
                    "16000",
                    "-ac",
                    "1",
                    "-f",
                    "s16le",
                    "pipe:1",
                ],
                input=spoken.stdout,
                capture_output=True,
                check=True,
            )
            words, _, _ = transcribe(store, converted.stdout, "en")
            print("音声認識のテストに成功しました。" if words else "音声認識APIから文字が返りませんでした。")
            seconds = len(converted.stdout) / 32000
            print(f"今回 {seconds:.1f}秒　推定 {_cost(seconds * USD_PER_MINUTE / 60)}")
        print("キーの登録記録あり" if registered() else "キーの登録記録なし")
        report = usage(store)
        for period, label in (("today", "今日"), ("month", "今月")):
            m = report[period]
            print(
                f"{label}　Whisper（このPC）{_duration(m['local_seconds'])}　OpenAI API {_duration(m['api_seconds'])} "
                f"成功 {m['calls']:,}回　推定 {_cost(m['usd'])}　失敗 {m['failed']:,}回　応答未確認 {m['unconfirmed']:,}回"
            )
        print("このPCの成功分から特典適用前の料金を推定しています。テストを含み、応答未確認分は含みません。")
