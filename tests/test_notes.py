import subprocess

import pytest

from ytll import notes
from ytll.db import Store, now

VIDEO = "abcdefghijk"


def add(store, text, tr="訳", video=VIDEO, start=1000):
    if video:
        store.touch_video(video, "題名")
    return store.run(
        "INSERT INTO phrases(video_id,start,end,lang,text,tr,context,note,created_at,due_at)"
        " VALUES(?,?,?,?,?,?,?,?,?,?)",
        video, start, start + 900, "en", text, tr, f"Well, {text}\tand more.", "", now(), now(),
    )  # fmt: skip


@pytest.fixture
def pair(tmp_path, monkeypatch):
    """Two machines that share one repository."""
    for key, value in {
        "GIT_CONFIG_GLOBAL": str(tmp_path / "gitconfig"), "GIT_CONFIG_NOSYSTEM": "1",
        "GIT_AUTHOR_NAME": "見本", "GIT_AUTHOR_EMAIL": "sample@example.com",
        "GIT_COMMITTER_NAME": "見本", "GIT_COMMITTER_EMAIL": "sample@example.com",
    }.items():  # fmt: skip
        monkeypatch.setenv(key, value)
    subprocess.run(["git", "init", "-q", "--bare", "-b", "main", tmp_path / "remote.git"], check=True)
    machines = []
    for name in ("first", "second"):
        folder = tmp_path / name
        store = Store(tmp_path / f"{name}.db")
        store.update_settings({"git_dir": str(folder)})
        subprocess.run(
            ["git", "clone", "-q", tmp_path / "remote.git", folder], check=True, capture_output=True
        )

        def sync(store=store, name=name):
            monkeypatch.setattr(notes, "place", lambda: name)
            return notes.sync(store)

        machines.append((store, folder, sync))
    yield machines
    for store, *_ in machines:
        store.close()


def texts(store):
    return {row["text"]: row["tr"] for row in store.rows("SELECT text,tr FROM phrases")}


def test_a_new_folder_becomes_a_repository_and_only_changes_are_committed(tmp_path, pair):
    store = pair[0][0]
    folder = tmp_path / "alone"
    store.update_settings({"git_dir": str(folder)})
    add(store, "have a field day")
    done = notes.sync(store)
    assert done["committed"] and not done["remote"]
    assert "have a field day\t訳" in (folder / "phrases.tsv").read_text()
    assert not list(folder.glob("*/history.tsv"))  # private unless asked for
    assert not notes.sync(store)["committed"]
    assert notes.git(folder, "rev-list", "--count", "HEAD") == "1"


def test_other_files_are_never_adopted(tmp_path, pair):
    store = pair[0][0]
    folder = tmp_path / "photos"
    folder.mkdir()
    (folder / "cat.txt").write_text("cat")
    store.update_settings({"git_dir": str(folder)})
    with pytest.raises(ValueError, match="空のフォルダー"):
        notes.sync(store)
    assert not (folder / ".git").exists()
    store.update_settings({"git_dir": "relative/path"})
    with pytest.raises(ValueError, match="から始まる"):
        notes.sync(store)


def test_two_machines_share_additions_changes_and_deletions(pair):
    (a, folder, sync_a), (b, _, sync_b) = pair
    add(a, "menace")
    add(a, "no shot", video=None)
    sync_a()
    add(b, "that being said")
    assert sync_b()["taken"]["added"] == 2
    assert set(texts(b)) == {"menace", "no shot", "that being said"}
    assert sync_a()["taken"]["added"] == 1

    b.run("UPDATE phrases SET tr='厄介なやつ' WHERE text='menace'")
    b.run("DELETE FROM phrases WHERE text='no shot'")
    sync_b()
    assert sync_a()["taken"] == {"added": 0, "changed": 1, "removed": 1}
    assert texts(a) == texts(b) == {"menace": "厄介なやつ", "that being said": "訳"}
    # Nothing is left to say: the two do not go on correcting each other.
    count = notes.git(folder, "rev-list", "--count", "HEAD")
    for sync in (sync_b, sync_a, sync_b, sync_a):
        assert not sync()["committed"]
    assert notes.git(folder, "rev-list", "--count", "HEAD") == count


def test_work_done_offline_on_both_machines_is_joined(pair):
    (a, folder, sync_a), (b, _, sync_b) = pair
    add(a, "menace")
    sync_a()
    sync_b()
    address = notes.git(folder, "remote", "get-url", "origin")
    notes.git(folder, "remote", "remove", "origin")
    add(a, "no shot")
    a.run("UPDATE phrases SET tr='A' WHERE text='menace'")
    sync_a()
    add(b, "cooked")
    b.run("UPDATE phrases SET tr='B' WHERE text='menace'")
    sync_b()
    notes.git(folder, "remote", "add", "origin", address)
    sync_a()
    assert set(texts(a)) == {"menace", "no shot", "cooked"}
    sync_b()
    sync_a()
    assert texts(a) == texts(b)


def test_an_emptied_file_deletes_nothing(pair):
    a = pair[0][0]
    add(a, "menace")
    base = notes.phrase_table(a)
    assert notes.merge(a, "", base)["removed"] == 0
    assert notes.merge(a, "text\tbroken\n", base)["removed"] == 0
    assert texts(a)


def test_changes_waiting_in_a_shared_repository_are_left_alone(pair):
    (a, folder, sync_a), (b, other, sync_b) = pair
    (folder / "diary.md").write_text("one\n")
    notes.git(folder, "add", "diary.md")
    add(a, "menace")
    sync_a()
    assert notes.git(folder, "diff", "--cached", "--name-only") == "diary.md"  # staged, not committed
    add(b, "cooked")
    sync_b()
    with pytest.raises(ValueError, match="未コミット"):
        sync_a()
    assert (folder / "diary.md").read_text() == "one\n"


def test_local_record_then_link_in_place(tmp_path, pair, monkeypatch):
    store, _, _ = pair[0]
    folder = tmp_path / "保存"
    add(store, "have a nice day")
    options = dict(git_dir=str(folder), git_auto="off", git_history="off", git_mode="local")
    plan = notes.inspect_folder(options)
    assert not folder.exists()
    first = notes.sync(store, options | {"target": plan["target"]})
    assert first["changed"] and not first["remote"] and not (folder / ".git").exists()
    assert first["snapshot"]["through"] <= first["snapshot"]["synced"]
    assert not notes.sync(store)["changed"]
    assert len(notes.state(store)["recent"]) == 1
    options.update(git_mode="git", url="git@example.invalid:example/test.git")
    plan = notes.inspect_folder(options)
    assert plan["url"] == "https://example.invalid/example/test"
    assert not (folder / ".git").exists()
    with pytest.raises(ValueError, match="保存先が変わり"):
        notes.sync(store, options | {"target": "stale"})
    assert store.settings()["git_mode"] == "local"
    # Replace the transport only. The test operates on a local temporary bare repo.
    git = notes.git

    def offline_git(path, *args, **kw):
        if args[0] in ("fetch", "push"):
            args = ("-c", f"url.{tmp_path / 'remote.git'}.insteadOf={options['url']}", *args)
        return git(path, *args, **kw)

    monkeypatch.setattr(notes, "git", offline_git)
    done = notes.sync(store, options | {"target": plan["target"]})
    assert done["url"] == plan["url"] and done["branch"] == "main" and done["snapshot"]["through"]
    assert done["recent"][0]["commit"] == done["commit"]
    assert "have a nice day" in git(tmp_path / "remote.git", "show", "HEAD:phrases.tsv")
    git(folder, "remote", "set-url", "origin", str(tmp_path / "other"))
    assert not notes.state(store)["snapshot"]
    with pytest.raises(ValueError, match="送信先が変わり"):
        notes.sync(store)


def test_git_links_do_not_include_login_or_tokens(tmp_path):
    assert (
        notes.web_url("https://someone:secret@example.org/team/notes.git?signature=x")
        == "https://example.org/team/notes"
    )
    for url in [
        "https://example.org/u/r?x=token",
        "https://name:secret@example.org/user/dir",
        "file:///tmp/local",
        "-x",
    ]:
        with pytest.raises(ValueError, match="URL"):
            notes.inspect_folder(dict(git_dir=str(tmp_path / "empty"), git_mode="git", url=url))
    (tmp_path / "phrases.tsv").write_text("other app")
    with pytest.raises(ValueError, match="別の"):
        notes.inspect_folder(dict(git_dir=str(tmp_path), git_mode="local"))
    assert (tmp_path / "phrases.tsv").read_text() == "other app"


def test_failed_connection_keeps_previous_local_settings(pair, tmp_path, monkeypatch):
    store = pair[0][0]
    folder = tmp_path / "notes"
    local = dict(git_mode="local", git_dir=str(folder), git_history="off", git_auto="on")
    notes.sync(store, local | {"target": notes.inspect_folder(local)["target"]})
    git = notes.git

    def fail(path, *args, **kw):
        if args[0] == "fetch":
            raise notes.NotesError("offline")
        return git(path, *args, **kw)

    monkeypatch.setattr(notes, "git", fail)
    options = local | dict(git_mode="git", url="https://example.invalid/test/notes.git")
    with pytest.raises(notes.NotesError, match="offline"):
        notes.sync(store, options | {"target": notes.inspect_folder(options)["target"]})
    assert git(folder, "remote") == ""
    assert store.settings()["git_mode"] == "local"
    assert notes.sync(store, automatic=True)["mode"] == "local"


def test_auto_sync_never_publishes_unrelated_unpushed_commits(pair):
    store, folder, sync = pair[0]
    add(store, "initial")
    sync()
    store.update_settings({"git_auto": "on"})
    (folder / "diary.md").write_text("personal note")
    notes.git(folder, "add", "diary.md")
    notes.git(folder, "commit", "-m", "Private note")
    before = notes.git(folder, "rev-parse", "origin/main")
    with pytest.raises(ValueError, match="未送信の別の変更"):
        notes.sync(store, automatic=True)
    assert notes.git(folder, "rev-parse", "origin/main") == before
