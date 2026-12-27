import os
from pathlib import Path

from ytll.backup import default_remote
from ytll.db import data_dir
from ytll.env import load_env
from ytll.export import default_folder


def test_env_file_fills_in_what_is_not_set(tmp_path, monkeypatch):
    monkeypatch.setattr(os, "environ", {"HOME": "/home/me", "YTLL_HOME": "/already/set"})
    path = tmp_path / ".env"
    path.write_text(
        "# comment\nYTLL_HOME=/ignored\nYTLL_VIDEOS='~/my videos'\nexport YTLL_REMOTE=box:x=1\nEMPTY=\n"
    )
    load_env(path)
    assert data_dir() == Path("/already/set")
    assert default_folder() == Path("/home/me/my videos")
    assert default_remote() == "box:x=1"
    assert "EMPTY" not in os.environ


def test_defaults_without_a_file(tmp_path, monkeypatch):
    monkeypatch.setattr(os, "environ", {"HOME": "/home/me"})
    load_env(tmp_path / "missing")
    assert data_dir() == Path("/home/me/.local/share/yt-lang-learn")
    assert default_remote() == "gdrive:yt-lang-learn"
