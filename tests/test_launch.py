from types import SimpleNamespace

import pytest

from ytll import launch
from ytll.youtube import YouTubeError


def test_separate_brave_profile_only_opens_ytll_or_a_watch_page(tmp_path, monkeypatch):
    monkeypatch.setenv("YTLL_HOME", str(tmp_path))
    monkeypatch.setattr(launch.shutil, "which", lambda name: "/usr/bin/brave")
    monkeypatch.setattr(launch, "ready", lambda: True)
    calls = []
    monkeypatch.setattr(launch.subprocess, "Popen", lambda argv, **kw: calls.append(argv))
    launch.study_browser(SimpleNamespace(url=None))
    launch.study_browser(SimpleNamespace(url="https://youtu.be/aa000000000?t=3"))
    assert calls[0][1:] == [
        f"--user-data-dir={tmp_path}/study-browser",
        f"--load-extension={launch.extension_path()}",
        "--no-first-run",
        "--no-default-browser-check",
        launch.HOME,
    ]
    assert calls[1][-1] == "https://www.youtube.com/watch?v=aa000000000&t=3"
    assert (launch.extension_path() / "content.js").is_file()
    with pytest.raises(YouTubeError):
        launch.study_browser(SimpleNamespace(url="file:///tmp"))
    monkeypatch.setattr(launch, "ready", lambda: False)
    with pytest.raises(RuntimeError, match="ytll serve"):
        launch.study_browser(SimpleNamespace(url=None))
    assert len(calls) == 2
