import errno
import os
import random
import subprocess

import pytest

from stowlock import fsops, importer, sync
from stowlock.backup import BackupSet

ubuntu = pytest.mark.skipif(os.name == "nt", reason="Windows has no such names and permissions")


def write(root, rel, text, mtime=None):
    path = root / rel
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text)
    if mtime:
        os.utime(path, (mtime, mtime))
    return path


def tree(root):
    found = fsops.scan(str(root), ())
    return {rel: (root / rel).read_text() if e.link is None else ("link", e.link)
            for rel, e in found.files.items()}


# ---------- backup ----------

def test_every_version_restores_exactly(tmp_path):
    """Random edits, deletions and file/folder swaps across many runs."""
    rng = random.Random(7)
    src, store = tmp_path / "Docs", BackupSet(str(tmp_path / "drive"))
    src.mkdir()
    truth = {}
    for step in range(25):
        for _ in range(6):
            rel = rng.choice(["a.txt", "b.txt", "d/a.txt", "d/e/f.txt", "x", "x/y", "ü ñ.txt"])
            path = src / rel
            if rng.random() < 0.35:
                if path.is_file():
                    path.unlink()
                    fsops.prune_empty_parents(str(src), rel)
            elif not path.is_dir() and not (src / "x").is_file() or rel != "x/y" and not path.is_dir():
                write(src, rel, f"{step}-{rng.random()}")
        run, result = store.run([str(src)], keep=0)
        assert not result.problems
        truth[run] = {f"Docs/{k}": v for k, v in tree(src).items()}
    assert len(truth) > 15
    for run, expected in truth.items():
        out = tmp_path / "out" / run
        out.mkdir(parents=True)
        store.restore(run, target=str(out))
        assert tree(out) == expected


def test_prune_keeps_remaining_versions_restorable(tmp_path):
    src, store = tmp_path / "s", BackupSet(str(tmp_path / "d"))
    truth = {}
    for n in range(8):
        write(src, "f", f"v{n}")
        write(src, f"only{n}", "x")
        if n:
            (src / f"only{n-1}").unlink()
        truth[store.run([str(src)], keep=3)[0]] = tree(src)
    assert store.runs() == sorted(truth)[-3:]
    for run in store.runs():
        out = tmp_path / run
        store.restore(run, target=str(out))
        assert tree(out / "s") == truth[run]


def test_same_size_edit_with_close_time_is_noticed(tmp_path):
    src, store = tmp_path / "s", BackupSet(str(tmp_path / "d"))
    write(src, "f", "aaaa", 1000)
    store.run([str(src)])
    write(src, "f", "bbbb", 1001)
    assert store.run([str(src)])[1].copied == 1


def test_missing_source_keeps_its_backup(tmp_path):
    src, store = tmp_path / "s", BackupSet(str(tmp_path / "d"))
    write(src, "f", "precious")
    store.run([str(src)])
    os.rename(src, tmp_path / "elsewhere")
    _, result = store.run([str(src)])
    assert result.problems and result.removed == 0
    assert tree(tmp_path / "d" / "current") == {"s/f": "precious"}


def test_interrupted_run_does_not_damage_older_versions(tmp_path, monkeypatch):
    src, store = tmp_path / "s", BackupSet(str(tmp_path / "d"))
    for n in range(5):
        write(src, f"f{n}", "old")
    first, _ = store.run([str(src)])
    for n in range(5):
        write(src, f"f{n}", "new!")
    real, calls = fsops.put, []

    def unplugged(*a, **k):
        calls.append(1)
        if len(calls) == 3:
            raise OSError(errno.EIO, "I/O error")
        return real(*a, **k)
    monkeypatch.setattr(fsops, "put", unplugged)
    with pytest.raises(OSError):
        store.run([str(src)])
    monkeypatch.setattr(fsops, "put", real)
    store.restore(first, target=str(tmp_path / "before"))
    assert set(tree(tmp_path / "before").values()) == {"old"}
    second, result = store.run([str(src)])
    assert not result.problems
    store.restore(first, target=str(tmp_path / "after"))
    assert set(tree(tmp_path / "after").values()) == {"old"}
    store.restore(second, target=str(tmp_path / "latest"))
    assert set(tree(tmp_path / "latest").values()) == {"new!"}


def test_restore_keeps_newer_local_file(tmp_path):
    src, store = tmp_path / "s", BackupSet(str(tmp_path / "d"))
    write(src, "f.txt", "backed up")
    store.run([str(src)])
    write(src, "f.txt", "newer work")
    _, result = store.restore()
    assert (src / "f.txt").read_text() == "backed up"
    assert [open(p).read() for p in result.conflicts] == ["newer work"]


def test_restore_one_folder_and_same_named_sources(tmp_path):
    a, b = tmp_path / "1" / "Docs", tmp_path / "2" / "Docs"
    write(a, "in/f", "one")
    write(b, "in/f", "two")
    store = BackupSet(str(tmp_path / "d"))
    store.run([str(a), str(b)])
    store.restore(only=["Docs (2)/in"], target=str(tmp_path / "o"))
    assert tree(tmp_path / "o") == {"Docs (2)/in/f": "two"}


# ---------- sync ----------

@pytest.fixture
def pair(tmp_path):
    a, b = tmp_path / "pc", tmp_path / "drive"
    a.mkdir()
    sync.mark(str(b), "job")
    s = sync.Syncer("job", str(a), str(b), str(tmp_path / "archive"), str(tmp_path / "base.json"))
    return a, b, s, tmp_path / "archive"


def test_sync_both_ways_and_archive(pair):
    a, b, s, archive = pair
    write(a, "one", "1")
    write(b, "d/two", "2")
    s.run()
    assert tree(a) == {"one": "1", "d/two": "2"}
    write(a, "one", "edited")
    (b / "d/two").unlink()
    s.run()
    assert (b / "one").read_text() == "edited"
    assert not (a / "d").exists()
    assert sorted(tree(archive).values()) == ["1", "2"]
    assert not s.run().changed


def test_conflict_keeps_both(pair):
    a, b, s, _ = pair
    write(a, "f.txt", "base")
    s.run()
    write(a, "f.txt", "from pc", 2_000_000_000)
    write(b, "f.txt", "from drive", 2_000_000_100)
    result = s.run()
    assert len(result.conflicts) == 1
    assert sorted(tree(a).values()) == ["from drive", "from pc"]
    assert (a / "f.txt").read_text() == "from drive"
    assert tree(a) == {k: v for k, v in tree(b).items() if not k.startswith(".stowlock")}
    assert not s.run().changed


def test_edit_beats_deletion(pair):
    a, b, s, _ = pair
    write(a, "f", "base")
    s.run()
    (a / "f").unlink()
    write(b, "f", "still wanted")
    s.run()
    assert (a / "f").read_text() == "still wanted"


def test_emptied_side_stops(pair):
    a, b, s, _ = pair
    for n in range(20):
        write(a, f"f{n}", "x")
    s.run()
    for n in range(20):
        (b / f"f{n}").unlink()
    with pytest.raises(sync.TooManyDeletions):
        s.run()
    assert len(tree(a)) == 20
    s.run(allow_deletes=True)
    assert tree(a) == {}


def test_missing_drive_folder_stops(pair):
    a, b, s, _ = pair
    write(a, "f", "x")
    s.run()
    os.rename(b, str(b) + "-gone")
    with pytest.raises(FileNotFoundError):
        s.run()
    os.mkdir(b)  # an empty mount folder must not count either
    with pytest.raises(FileNotFoundError):
        s.run()
    assert tree(a) == {"f": "x"}


def test_lost_baseline_deletes_nothing(pair, tmp_path):
    a, b, s, _ = pair
    write(a, "f", "x")
    write(a, "g", "y")
    s.run()
    (tmp_path / "base.json").write_text("{broken")
    (a / "g").unlink()
    s.run()
    assert tree(a) == {"f": "x", "g": "y"}


def test_unreadable_folder_is_not_a_deletion(pair, monkeypatch):
    a, b, s, _ = pair
    write(a, "d/f", "x")
    s.run()
    if os.name == "nt":
        def allow(*change):
            subprocess.run(["icacls", str(a / "d"), *change], check=True, capture_output=True)
        allow("/deny", "*S-1-1-0:(RD)")
    else:
        os.chmod(a / "d", 0)
    try:
        result = s.run()
    finally:
        allow("/remove:d", "*S-1-1-0") if os.name == "nt" else os.chmod(a / "d", 0o755)
    assert result.problems
    assert (b / "d/f").read_text() == "x"


def test_never_writes_through_a_link(pair, tmp_path):
    a, b, s, _ = pair
    outside = tmp_path / "outside"
    outside.mkdir()
    write(a, "d/f", "x")
    (b / "d").symlink_to(outside)
    s.run()
    assert list(outside.iterdir()) == []


def test_random_sync_converges_without_losing_content(pair):
    a, b, s, archive = pair
    rng = random.Random(3)
    for step in range(300):
        for side in (a, b):
            for _ in range(rng.randint(0, 3)):
                rel = rng.choice(["a", "b", "d/a", "d/b", "e/f/g"])
                if rng.random() < 0.3:
                    (side / rel).unlink(missing_ok=True)
                else:
                    text = f"{step}{rng.random()}"
                    write(side, rel, text, 1_000_000 + step * 10 + rng.randint(0, 9))
        # Whatever exists just before a sync must exist after it, in place or archived.
        written = set(tree(a).values()) | set(tree(b).values()) - {"job"}
        result = s.run(allow_deletes=True)
        assert not result.problems
        left = tree(a)
        right = {k: v for k, v in tree(b).items() if not k.startswith(".stowlock")}
        assert left == right
        assert written <= set(left.values()) | set(tree(archive).values())


# ---------- import ----------

def test_import_skips_known_and_keeps_same_names(tmp_path):
    card, to = tmp_path / "card", tmp_path / "imports"
    write(card, "DCIM/1.jpg", "sunset")
    assert importer.run(str(card), str(to), today="2027-01-01").copied == 1
    assert importer.run(str(card), str(to), today="2027-01-02").copied == 0
    write(card, "DCIM/1.jpg", "sunris")  # the camera reused the name
    assert importer.run(str(card), str(to), today="2027-01-01").copied == 1
    assert tree(to) == {"2027-01-01/DCIM/1.jpg": "sunset", "2027-01-01/DCIM/1 (2).jpg": "sunris"}
    assert tree(card) == {"DCIM/1.jpg": "sunris"}


# ---------- drives that cannot store everything ----------

@ubuntu
def test_names_links_and_permissions_survive_a_limited_drive(tmp_path, monkeypatch):
    monkeypatch.setattr(fsops, "traits", lambda _: fsops.Traits(True, True, False, False))
    src, store = tmp_path / "s", BackupSet(str(tmp_path / "d"))
    write(src, "a:b?/c. ", "odd")
    write(src, "a%3Ab", "percent")
    write(src, "key", "secret").chmod(0o600)
    (src / "link").symlink_to("key")
    first, result = store.run([str(src)])
    assert not result.problems
    stored = tree(tmp_path / "d" / "current")
    assert set(stored) == {"s/a%3Ab%3F/c.%20", "s/a%3Ab", "s/key"}
    for path in (tmp_path / "d/current").rglob("*"):
        path.chmod(0o777)
    assert store.run([str(src)])[0] == first  # nothing new to save
    (src / "link").unlink()
    second, _ = store.run([str(src)])
    assert second != first
    store.restore(first, target=str(tmp_path / "o"))
    assert tree(tmp_path / "o/s") == {"a:b?/c. ": "odd", "a%3Ab": "percent", "key": "secret",
                                      "link": ("link", "key")}
    assert (tmp_path / "o/s/key").stat().st_mode & 0o777 == 0o600
    store.restore(second, target=str(tmp_path / "p"))
    assert "link" not in tree(tmp_path / "p/s")


@ubuntu
def test_sync_from_a_drive_without_permissions_keeps_ours(pair, monkeypatch):
    a, b, s, _ = pair
    monkeypatch.setattr(fsops, "traits", lambda p: fsops.Traits(False, False, True, p == str(a)))
    write(a, "key", "1").chmod(0o600)
    s.run()
    write(b, "key", "22").chmod(0o777)
    write(b, "new", "3").chmod(0o777)
    s.run()
    assert (a / "key").read_text() == "22"
    assert (a / "key").stat().st_mode & 0o777 == 0o600
    assert (a / "new").stat().st_mode & 0o777 == 0o644


def test_probe_leaves_nothing_behind(tmp_path):
    found = fsops.traits(str(tmp_path))
    assert (found.case_blind, found.plain_names, found.modes) == ((True, True, False) if os.name == "nt" else (False, False, True))
    assert os.listdir(tmp_path) == []
