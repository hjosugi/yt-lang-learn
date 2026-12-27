"""Decode a short section in memory. The video is always chosen from the local catalog."""

from __future__ import annotations

import shutil
import subprocess


def wav(store, video_id: str, start: int, end: int) -> bytes:
    path = store.media(video_id)
    if not path:
        raise ValueError("保存した動画が見つかりません。YouTube で再生してください")
    if not 0 <= start < 1 << 48 or not 0 < end - start <= 30000:
        raise ValueError("聞き直す範囲は 30 秒以内にしてください")
    done = subprocess.run(
        [
            "ffmpeg",
            "-nostdin",
            "-v",
            "error",
            "-ss",
            f"{start / 1000:.3f}",
            "-i",
            str(path),
            "-t",
            f"{(end - start) / 1000:.3f}",
            "-vn",
            "-sn",
            "-ac",
            "1",
            "-ar",
            "24000",
            "-c:a",
            "pcm_s16le",
            "-f",
            "wav",
            "-",
        ],
        capture_output=True,
        timeout=20,
    )
    if done.returncode or len(done.stdout) < 128:
        raise ValueError("音声を切り出せませんでした。YouTube で再生してください")
    return done.stdout


def play(store, card: dict, slow: bool = False) -> dict:
    start = max(0, card["start"] - 700)
    end = min(start + 30000, max(start + 1500, card["end"] + 550))
    vid = card["video_id"]
    if not vid:
        return {"played": False, "reason": "動画のないフレーズです"}
    url = f"https://youtu.be/{vid}?t={start // 1000}"
    result = {"played": False, "url": url, "stop_seconds": (end + 999) // 1000}
    if not store.media(vid) or not shutil.which("ffplay"):
        return result
    try:
        data = wav(store, vid, start, end)
        args = ["ffplay", "-nodisp", "-autoexit", "-nostats", "-hide_banner", "-v", "error", "-vn", "-sn"]
        if slow:
            args += ["-af", "atempo=0.8"]
        done = subprocess.run([*args, "-i", "pipe:0"], input=data, capture_output=True, timeout=45)
    except (OSError, ValueError, subprocess.TimeoutExpired):
        return result
    # ffplay can emit an ANSI erase-line marker even with -nostats and exit code 0.
    if done.returncode or done.stderr.replace(b"\x1b[2K", b"").strip():
        return result
    return {"played": True, "speed": 0.8 if slow else 1, "duration_ms": end - start}
