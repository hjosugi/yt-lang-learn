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
