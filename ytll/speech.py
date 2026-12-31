"""Explicitly requested file transcription. No retries or redirects."""

from __future__ import annotations

import io
import re
import subprocess
import wave

from . import speech_usage
from .asr import RATE, SAMPLE_BYTES
from .db import data_dir
from .text import Word, base_lang

KEY_FORMAT = re.compile(r"sk-[a-zA-Z0-9_-]{20,}")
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


def save_key(key):
    _keyring("store", key)
    data_dir().mkdir(parents=True, exist_ok=True)
    (data_dir() / "openai-registered").touch(mode=0o600)


def _wav(pcm):
    buf = io.BytesIO()
    with wave.open(buf, "wb") as out:
        out.setparams((1, SAMPLE_BYTES, RATE, 0, "NONE", ""))
        out.writeframes(pcm)
    return buf.getvalue()


def transcribe(store, pcm, lang="", rate=1.0, *, active=None):
    """One upload, no redirects or retries. A lost reply might still be billed."""
    if not pcm or len(pcm) % SAMPLE_BYTES:
        raise ValueError("音声を確認してください。")
    key = _keyring("lookup")
    if not KEY_FORMAT.fullmatch(key):
        raise ValueError("OpenAI API キーを登録し直してください。")
    data = {"model": speech_usage.MODEL}
    if lang:
        data["languages[]"] = lang
    samples = len(pcm) // SAMPLE_BYTES
    audio = _wav(pcm)
    with speech_usage.upload(store, samples, active=active):
        response = _send(key, data, audio)
        text, language = _transcript(response, lang)
    # File transcription gives a whole utterance, not individual word times.
    end = max(1, round(samples * rate * 1000 / RATE))
    return ([Word(0, end, text)] if text else []), language, 1.0 if language else 0.0


def _send(key, data, audio):
    import httpx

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
    if not response.is_success:
        detail = {
            401: "API キーを確認してください。",
            403: "権限を確認してください。",
            429: "利用枠か送信頻度を確認してください。",
        }
        raise speech_usage.Rejected(
            f"音声認識APIでエラー（{response.status_code}）。" + detail.get(response.status_code, "")
        )
    return response


def _transcript(response, lang):
    try:
        result = response.json()
        text = result["text"].strip()
        codes = result.get("languages") or []
        language = lang or (base_lang(codes[0]["code"]) if codes else "")
    except (AttributeError, IndexError, TypeError, KeyError, ValueError):
        raise ValueError("音声認識APIの結果を読み取れませんでした。") from None
    return text, language
