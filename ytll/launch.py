"""Open a separate study profile without closing or changing an existing browser session."""

from __future__ import annotations

import http.client
import json
import re
import shutil
import subprocess
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

from .db import data_dir
from .youtube import video_id_of, watch_url

HOME = "http://127.0.0.1:4820/#review"


def extension_path():
    root = Path(__file__).resolve().parent
    for extension in (root / "extension", root.parent / "extension"):
        if (extension / "manifest.json").is_file():
            if "," in str(extension):
                raise ValueError("拡張のフォルダ名にコンマを使えません")
            return extension
    raise RuntimeError("拡張を見つけられません。ソースのフォルダで uv sync を実行してください。")


def ready():
    con = http.client.HTTPConnection("127.0.0.1", 4820, timeout=3)
    try:
        con.request("GET", "/api/ping", headers={"X-YTLL": "1"})
        response = con.getresponse()
        if response.status != 200:
            return False
        data = json.loads(response.read(8192))
        return isinstance(data, dict) and data.get("app") == "ytll"
    except (OSError, http.client.HTTPException, ValueError):
        return False
    finally:
        con.close()


def study_browser(args):
    target = watch_url(video_id_of(args.url)) if args.url else HOME
    if args.url:
        at = parse_qs(urlsplit(args.url).query).get("t", [""])[0]
        if re.fullmatch(r"(?:[0-9]{1,4}h)?(?:[0-9]{1,4}m)?(?:[0-9]{1,7}s?)?", at) and at:
            target += "&t=" + at
    open_browser(target)


def open_browser(target: str):
    exe = next(
        (
            path
            for name in ("brave", "brave-browser", "chromium", "chromium-browser")
            if (path := shutil.which(name))
        ),
        None,
    )
    if not exe:
        raise RuntimeError(
            f"Brave または Chromium が必要です。手動で拡張を読み込む場合は {extension_path()} を指定してください。"
        )
    if not ready():
        raise RuntimeError("別の端末で ytll serve を起動してください。")
    profile = (data_dir() / "study-browser").resolve()
    profile.mkdir(mode=0o700, parents=True, exist_ok=True)
    subprocess.Popen(
        [
            exe,
            f"--user-data-dir={profile}",
            f"--load-extension={extension_path()}",
            "--no-first-run",
            "--no-default-browser-check",
            target,
        ],
        stdin=subprocess.DEVNULL,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        start_new_session=True,
    )
    print(f"学習用の別プロファイルで開きます。{target}")
