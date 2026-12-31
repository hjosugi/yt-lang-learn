"""Open the desktop's folder chooser outside the server's HTTP threads."""

import json
import shutil
import subprocess
import sys
import threading
from pathlib import Path

_active = threading.Lock()


def choose(raw: str, title: str = "学習記録の保存先") -> str:
    if not _active.acquire(blocking=False):
        raise ValueError("開いているフォルダー選択画面を確認してください。")
    try:
        start = (
            Path(raw).expanduser() if isinstance(raw, str) and raw.startswith(("/", "~/")) else Path.home()
        )
        if not start.is_dir():
            start = start.parent if start.parent.is_dir() else Path.home()
        for executable in dict.fromkeys(("/usr/bin/python3", sys.executable, shutil.which("python3"))):
            if not executable or not Path(executable).is_file():
                continue
            result = subprocess.run(
                [executable, "-I", __file__, str(start), title],
                stdin=subprocess.DEVNULL,
                capture_output=True,
                text=True,
                timeout=300,
            )
            if not result.returncode:
                return json.loads(result.stdout)
        raise ValueError("フォルダー選択画面を開けません。パスを直接入力してください。")
    except subprocess.TimeoutExpired as error:
        raise ValueError("フォルダー選択の時間が切れました。もう一度開いてください。") from error
    finally:
        _active.release()


def dialog(start, title):
    try:
        import gi

        gi.require_version("Gtk", "4.0")
        from gi.repository import Gio, GLib, Gtk
    except (ImportError, ValueError):
        from tkinter import Tk, filedialog

        root = Tk()
        root.withdraw()
        return filedialog.askdirectory(title=title, initialdir=start)
    loop = GLib.MainLoop()
    picker = Gtk.FileChooserNative.new(title, None, Gtk.FileChooserAction.SELECT_FOLDER, "選択", "キャンセル")
    picker.set_current_folder(Gio.File.new_for_path(start))
    selected = ""

    def finish(window, response):
        nonlocal selected
        if response == Gtk.ResponseType.ACCEPT:
            selected = window.get_file().get_path()
        loop.quit()

    picker.connect("response", finish)
    picker.show()
    loop.run()
    if selected is None:
        raise ValueError("ローカルのフォルダーを選んでください。")
    return selected


if __name__ == "__main__":
    print(json.dumps(dialog(*sys.argv[1:])))
