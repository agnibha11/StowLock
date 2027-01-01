import contextlib
import dataclasses
import errno
import gzip
import os
import random
import shutil
import subprocess

import pytest

from stowlock import fsops, importer, sync, system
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


def test_files_from_a_cut_off_run_are_listed_by_the_next(tmp_path, monkeypatch):
    """The cable is pulled when everything is copied, but the list of files is not saved yet."""
    src, store = tmp_path / "s", BackupSet(str(tmp_path / "d"))
    for name in ("same", "edited", "gone"):
        write(src, name, "1")
    first, _ = store.run([str(src)])
    for change in (lambda: write(src, "edited", "22"), lambda: write(src, "new", "3"), (src / "gone").unlink):
        change()
        with monkeypatch.context() as patch:
            patch.setattr(BackupSet, "_save_manifest", lambda *_: (_ for _ in ()).throw(OSError(errno.EIO, "gone")))
            with pytest.raises(OSError):
                store.run([str(src)])
        last, result = store.run([str(src)])
        assert not result.problems
        store.restore(last, target=str(tmp_path / last))
        assert tree(tmp_path / last / "s") == tree(src)
        assert store.run([str(src)])[0] == last  # nothing changed, so no further version
    store.restore(first, target=str(tmp_path / "first"))
    assert tree(tmp_path / "first" / "s") == {"same": "1", "edited": "1", "gone": "1"}


@pytest.mark.parametrize("damage", [b"", b"\0" * 300, b"half", b"{}"])
def test_a_damaged_list_does_not_stop_backups(tmp_path, damage):
    src, store = tmp_path / "s", BackupSet(str(tmp_path / "d"))
    write(src, "f", "1")
    first, _ = store.run([str(src)])
    write(src, "f", "22")
    second, _ = store.run([str(src)])
    path = tmp_path / "d" / "manifests" / f"{second}.json.gz"
    whole = path.read_bytes()
    path.write_bytes({b"half": whole[:len(whole) // 2], b"{}": gzip.compress(b"{}")}.get(damage, damage))
    third, result = store.run([str(src)])
    assert not result.problems and store.runs() == [first, third]
    for run, text in ((first, "1"), (third, "22")):
        store.restore(run, target=str(tmp_path / run))
        assert tree(tmp_path / run / "s") == {"f": text}


@pytest.mark.parametrize("name, kept", [("s/../../evil", "s/f"), ("s//evil", "s/f"), ("s/f", "../../../secret"),
                                        ("s/./evil", "s/f"), *([("s\\..\\..\\evil", "s/f"), ("s/..\\..\\evil", "s/f"),
                                         ("s/f", "..\\..\\secret")] if os.name == "nt" else [])])
def test_a_forged_backup_cannot_reach_other_folders(tmp_path, name, kept):
    """A drive from someone else can hold a list made to write or read outside the chosen folder."""
    src, store = tmp_path / "s", BackupSet(str(tmp_path / "drive" / "d"))
    write(src, "f", "x")
    write(tmp_path, "secret", "x")
    (tmp_path / "drive").mkdir()
    run, _ = store.run([str(src)])
    data = store.manifest(run)
    data["files"], data["names"] = {kept: data["files"]["s/f"]}, {kept: name}
    store._save_manifest(run, data)
    out = tmp_path / "in" / "out"
    _, result = store.restore(run, target=str(out))
    assert [why for _, why in result.problems] == ["unsafe path in the backup list"]
    assert not (out.exists() and tree(out)) and not list(tmp_path.rglob("evil"))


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


def lead_away(folder, elsewhere):
    """Put a link where a folder is, as someone with the drive in their hands could."""
    if folder.exists():
        shutil.rmtree(folder)
    if os.name == "nt":  # what anyone may create there, without special rights
        subprocess.run(["cmd", "/c", "mklink", "/J", str(folder), str(elsewhere)], check=True, capture_output=True)
    else:
        folder.symlink_to(elsewhere)


def test_small_files_are_never_written_through_a_link(tmp_path):
    write(tmp_path, "mine", "precious")
    if os.name != "nt":
        for name in ("note", "note.new"):
            (tmp_path / name).symlink_to(tmp_path / "mine")
    fsops.save(str(tmp_path / "note"), b"new")
    assert tree(tmp_path) == {"mine": "precious", "note": "new"}


def test_a_folder_that_leads_away_is_refused(tmp_path):
    (tmp_path / "drive" / "a").mkdir(parents=True)
    write(tmp_path, "home/f", "precious")
    fsops.no_links(str(tmp_path / "drive"), str(tmp_path / "drive" / "a" / "new"))
    lead_away(tmp_path / "drive" / "a" / "b", tmp_path / "home")
    for path in ("a/b", "a/b/c"):
        with pytest.raises(OSError, match="is a link"):
            fsops.no_links(str(tmp_path / "drive"), str(tmp_path / "drive" / path))
    with pytest.raises(fsops.FileProblem):
        fsops.make_parent(str(tmp_path / "drive"), "a/b/c")


def test_restore_reads_nothing_through_a_link_on_the_drive(tmp_path):
    """Otherwise private files of this computer could end up among the restored ones, and on the drive later."""
    src, store = tmp_path / "s", BackupSet(str(tmp_path / "drive" / "d"))
    (tmp_path / "drive").mkdir()
    write(src, "a/f", "my letter")
    write(src, "b/f", "not led away")
    write(tmp_path, "private/f", "my secret")
    store.run([str(src)])
    lead_away(tmp_path / "drive/d/current/s/a", tmp_path / "private")
    _, result = store.restore(target=str(tmp_path / "out"))
    assert tree(tmp_path / "out") == {"s/b/f": "not led away"}
    (name, why), = result.problems
    assert name == "s/a/f" and "is a link" in why


@pytest.mark.skipif(os.name != "nt", reason="other systems can use these names")
@pytest.mark.parametrize("name", ["a:b", "a:b:$DATA", "..\\..\\up", "in\\side", "what?", "star*", "tab\t"])
def test_names_that_windows_cannot_open_are_reported(pair, monkeypatch, name):
    """Ubuntu can write such names to a drive. After a colon, Windows would even hide the content in another file."""
    a, b, s, _ = pair
    write(b, "odd", "x")
    write(b, "fine", "y")
    real = os.scandir

    class Item:
        def __init__(self, item):
            self.item, self.name = item, name if item.name == "odd" else item.name
            self.path = os.path.join(os.path.dirname(item.path), self.name)

        def __getattr__(self, what):
            return getattr(self.item, what)

    class Listing:
        def __init__(self, path):
            self.items = real(path)
            self.close = self.items.close

        def __enter__(self):
            return self

        def __exit__(self, *_):
            self.close()

        def __iter__(self):
            return self

        def __next__(self):
            return Item(next(self.items))
    monkeypatch.setattr(os, "scandir", Listing)
    result = s.run()
    monkeypatch.undo()
    (path, why), = result.problems
    assert path.endswith(name) and why == "Windows does not allow this name"
    assert tree(a) == {"fine": "y"} and result.copied == 1


def test_original_folders_are_only_those_in_the_settings(tmp_path):
    """Otherwise a changed list on the drive could put a program where it starts by itself."""
    src, store = tmp_path / "s", BackupSet(str(tmp_path / "d"))
    write(src, "f", "x")
    run, _ = store.run([str(src)])
    data = store.manifest(run)
    data["sources"] = {"s": str(tmp_path / "autostart")}
    store._save_manifest(run, data)
    _, result = store.restore(known={os.path.normcase(str(src))})
    assert "not in StowLock's settings" in result.problems[0][1] and not (tmp_path / "autostart").exists()
    _, result = store.restore(target=str(tmp_path / "out"), known=set())
    assert not result.problems and tree(tmp_path / "out") == {"s/f": "x"}


# ---------- sync ----------

@pytest.fixture
def pair(tmp_path):
    a, b = tmp_path / "pc", tmp_path / "drive"
    a.mkdir()
    sync.mark(str(tmp_path), str(b), "job")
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


def test_many_small_files_wait_for_the_drive_together(tmp_path, monkeypatch):
    """A hard drive takes a tenth of a second for every wait. No file may get its name before its content is safe."""
    src, usb, safe, waits, shared = tmp_path / "s", tmp_path / "usb", set(), [], [False]
    usb.mkdir()
    for n in range(450):
        write(src, f"{n % 7}/{n}", f"photo {n}")
    real, rename, fsync = fsops._settle, os.rename, os.fsync

    def settle(files):
        before = len(waits)
        real(files)
        assert len(waits) - before == (len(files) if shared[0] and os.name != "nt" else 1)
        safe.update(os.fstat(number).st_ino for number in files)

    def careful(source, target):
        if os.path.basename(source).startswith(fsops.PREFIX + "tmp-"):
            assert os.lstat(source).st_ino in safe, "renamed before it was on the drive"
        rename(source, target)
    monkeypatch.setattr(fsops, "_shared", lambda number: shared[0])
    monkeypatch.setattr(os, "fsync", lambda number: (waits.append(1), fsync(number)))
    monkeypatch.setattr(fsops, "_settle", settle)
    monkeypatch.setattr(os, "rename", careful)
    (usb / "set").mkdir()
    store = BackupSet(str(usb / "set"))
    meters = []
    _, result = store.run([str(src)], meter=meters.append)
    assert result.copied == 450 and not result.problems
    assert len(waits) <= 90  # 10 groups, 7 folders
    assert tree(usb / "set" / "current") == {f"s/{k}": v for k, v in tree(src).items()}
    copies = [m for m in meters if m["phase"] == "copy"]
    assert [m["done"] for m in copies] == sorted(m["done"] for m in copies) and copies[-1]["number"] == 450
    assert copies[-1]["done"] == copies[-1]["total"] == result.bytes
    waits.clear()
    (usb / "Sync").mkdir()
    sync.mark(str(usb), str(usb / "Sync"), "job")
    job = sync.Syncer("job", str(src), str(usb / "Sync"), str(usb / "Archive"), str(tmp_path / "base"))
    assert job.run().copied == 450 and len(waits) <= 90 and not job.run().changed
    shared[0] = True  # another program is copying to the drive, so every file waits for itself
    assert importer.run(str(src), str(usb / "Imports"), today="day").copied == 450
    assert tree(usb / "Imports" / "day") == tree(src)


@ubuntu
@pytest.mark.parametrize("blind", (False, True))
def test_import_keeps_names_apart_only_where_it_must(tmp_path, monkeypatch, blind):
    for name in ("A.txt", "a.txt", "a (2).txt"):
        write(tmp_path / "card", name, name)
    (tmp_path / "usb").mkdir()
    real = fsops.traits
    monkeypatch.setattr(fsops, "traits", lambda root: dataclasses.replace(real(root), case_blind=blind))
    result = importer.run(str(tmp_path / "card"), str(tmp_path / "usb" / "Imports"), today="day")
    found = tree(tmp_path / "usb" / "Imports" / "day")
    assert result.copied == 3 and sorted(found.values()) == ["A.txt", "a (2).txt", "a.txt"]
    assert len({n.casefold() for n in found}) == (3 if blind else 2)


@ubuntu
def test_notices_another_program_writing_to_the_same_drive(tmp_path, monkeypatch):
    with open(tmp_path / "f", "wb") as file:
        number = file.fileno()
        assert fsops._unsaved() >= 0 and fsops._shared(number) in (True, False)
        for unsaved, seen, shared in ((1 << 20, None, False),                       # hardly anything is waiting
                                      (1 << 30, [(500, 0), (500, 0)], False),       # but for another drive
                                      (1 << 30, [(500, 0), (900, 0)], False),       # a few notes of the system
                                      (1 << 30, [(500, 0), (20_000, 0)], True),
                                      (1 << 30, [(500, 3), (500, 3)], True),
                                      (1 << 30, [], True)):                         # unknown
            def activity(_):
                if not seen:
                    raise FileNotFoundError(errno.ENOENT, "no such drive")
                return seen.pop(0)
            monkeypatch.setattr(fsops, "_unsaved", lambda: unsaved)
            monkeypatch.setattr(fsops, "_activity", activity)
            assert fsops._shared(number) is shared


def test_a_loose_cable_still_gets_on(tmp_path, monkeypatch):
    """The drive goes away after every 20 files that are written to it."""
    src, store = tmp_path / "s", BackupSet(str(tmp_path / "d"))
    for n in range(300):
        write(src, f"{n}", f"photo {n}")
    real, left = fsops._write_temp, [0]

    def write_temp(*args, **more):
        left[0] -= 1
        if left[0] < 0:
            raise OSError(errno.EIO, "I/O error")
        return real(*args, **more)
    monkeypatch.setattr(fsops, "_write_temp", write_temp)
    there = 0
    while there < 300:
        left[0] = 20
        try:
            assert not store.run([str(src)])[1].problems
        except OSError:
            pass
        before, there = there, len(tree(tmp_path / "d" / "current"))
        assert there >= min(300, before + 8)
    assert tree(tmp_path / "d" / "current") == {f"s/{k}": v for k, v in tree(src).items()}


def test_one_bad_file_does_not_stop_its_group(tmp_path, monkeypatch):
    src, store = tmp_path / "s", BackupSet(str(tmp_path / "d"))
    for n in range(9):
        write(src, f"{n}", f"text {n}")
    real = system.reading

    def reading(path):
        if os.path.basename(path) == "4":
            raise PermissionError(errno.EACCES, "Permission denied")
        return real(path)
    monkeypatch.setattr(fsops, "reading", reading)
    _, result = store.run([str(src)])
    assert result.copied == 8 and [os.path.basename(p) for p, _ in result.problems] == ["4"]
    assert "s/4" not in tree(tmp_path / "d" / "current")
    monkeypatch.setattr(fsops, "reading", real)
    monkeypatch.setattr(fsops, "_settle", lambda files: (_ for _ in ()).throw(OSError(errno.ENOSPC, "full")))
    write(src, "late", "x")
    with pytest.raises(OSError, match="full"):
        store.run([str(src)])
    assert not [n for _, _, names in os.walk(tmp_path / "d") for n in names if "tmp-" in n]


def test_a_file_that_changes_while_it_is_copied_leaves_nothing_behind(tmp_path, monkeypatch):
    src, store = tmp_path / "s", BackupSet(str(tmp_path / "d"))
    for n in range(5):
        write(src, f"{n}", f"text {n}")
    real, reading, sources = fsops.set_date, fsops.reading, []

    def free():  # the lowest number that no open file has
        number = os.open(src / "0", os.O_RDONLY)
        os.close(number)
        return number

    def set_date(path, changed):
        real(path, changed)
        if len(sources) == 3:
            write(src, os.path.basename(sources[-1]), "a longer text")
    monkeypatch.setattr(fsops, "set_date", set_date)
    monkeypatch.setattr(fsops, "reading", lambda path: sources.append(path) or reading(path))
    before = free()
    _, result = store.run([str(src)])
    assert result.copied == 4 and "changing while it was copied" in result.problems[0][1]
    assert not [n for _, _, names in os.walk(tmp_path / "d") for n in names if "tmp-" in n]
    assert free() == before, "every file was closed again"
    monkeypatch.undo()
    assert store.run([str(src)])[1].copied == 1


def test_every_last_byte_survives(tmp_path):
    """Windows cuts some bytes off the end of a file that is opened as text."""
    src, usb = tmp_path / "s", tmp_path / "usb"
    for folder in (src, usb):
        folder.mkdir()
    wanted = {f"{n}.bin": b"\r\n\x1a data" * (n % 3) + bytes([n]) for n in range(256)}
    for name, data in wanted.items():
        (src / name).write_bytes(data)
    store = BackupSet(str(usb / "set"))
    assert not store.run([str(src)])[1].problems
    assert {p.name: p.read_bytes() for p in (usb / "set" / "current" / "s").iterdir()} == wanted
    assert not store.restore(target=str(tmp_path / "out"))[1].problems
    assert {p.name: p.read_bytes() for p in (tmp_path / "out" / "s").iterdir()} == wanted


def test_dates_survive_every_way_of_copying(tmp_path, monkeypatch):
    src, usb = tmp_path / "s", tmp_path / "usb"
    usb.mkdir()
    for n in range(20):
        write(src, f"{n}", f"photo {n}" * n)  # one is empty
        os.utime(src / f"{n}", (1_500_000_000 + n * 1000,) * 2)
    dates = {n: int(os.stat(src / n).st_mtime) for n in os.listdir(src)}

    def seen(folder):
        return {n: int(os.stat(folder / n).st_mtime) for n in os.listdir(folder)}
    for name, limit in (("together", fsops.SMALL), ("one by one", -1)):
        monkeypatch.setattr(fsops, "SMALL", limit)
        store = BackupSet(str(usb / name))
        store.run([str(src)])
        assert seen(usb / name / "current" / "s") == dates
        store.restore(target=str(tmp_path / "back" / name))
        assert seen(tmp_path / "back" / name / "s") == dates
        importer.run(str(src), str(usb / ("Imports " + name)), today="day")
        assert seen(usb / ("Imports " + name) / "day") == dates
        place = usb / ("Sync " + name)
        sync.mark(str(usb), str(place), "job")
        sync.Syncer("job", str(src), str(place), str(usb / "Archive"), str(tmp_path / name)).run()
        assert {n: d for n, d in seen(place).items() if n in dates} == dates


# ---------- the cable pulled at every single step ----------

class Cable:
    """Takes the drive away at the given file operation on it, before or after it is carried out."""
    STEPS = "rename", "replace", "unlink", "mkdir", "rmdir", "open", "utime", "symlink", "scandir"

    def __init__(self, monkeypatch, drive, at):
        self.drive, self.left, self.before, self.out = str(drive), at // 2, at % 2, False
        for name in self.STEPS:
            monkeypatch.setattr(os, name, self.wrap(getattr(os, name)))

    def wrap(self, real):
        def step(*args, **more):
            touches = any(isinstance(a, (str, os.PathLike)) and self.drive in str(a) for a in args)
            if self.out or not touches:
                return real(*args, **more)
            self.left -= 1
            if self.left >= 0:
                return real(*args, **more)
            self.out = True
            if not self.before:
                with contextlib.suppress(OSError):
                    found = real(*args, **more)
                    if real is REAL["open"]:
                        REAL["close"](found)
                    elif real is REAL["scandir"]:
                        found.close()
            REAL["rename"](self.drive, self.drive + "-away")
            raise OSError(errno.EIO, "I/O error")
        return step

    def put_back(self):
        assert not os.path.lexists(self.drive), "the drive's folder appeared again on the computer"
        REAL["rename"](self.drive + "-away", self.drive)


REAL = {name: getattr(os, name) for name in (*Cable.STEPS, "close")}


def every_step(monkeypatch, drive, start, work):
    """Call start() and then work() with the cable pulled one step later each time. Yields after each."""
    for at in range(10_000):
        start()
        with monkeypatch.context() as patch:
            cable = Cable(patch, drive, at)
            try:
                work()
            except (OSError, fsops.FileProblem):
                assert cable.out
        if not cable.out:
            return
        cable.put_back()
        yield at


@ubuntu
@pytest.mark.parametrize("seed", range(int(os.environ.get("SEEDS", 1))))
def test_backup_survives_the_cable_at_every_step(tmp_path, monkeypatch, seed):
    rng = random.Random(seed)
    home, src, drive = tmp_path / "home", tmp_path / "home" / "s", tmp_path / "usb"
    ready, truth = tmp_path / "ready", {}
    store = BackupSet(str(drive / "set"))
    (drive / "set").mkdir(parents=True)
    for turn in range(3):  # three versions, so that the next run also removes an old one
        for name in rng.sample(["a", "b", "d/c", "d/e/f", "x", "ü"], 4):
            write(src, name, f"{seed} {turn} {rng.random()}")
        truth[store.run([str(src)], keep=3)[0]] = {f"s/{k}": v for k, v in tree(src).items()}
    write(src, "a", "newest")
    for number in range(4):  # these are copied as a group
        write(src, f"new/{number % 2}/{number}", f"{number}")
    (src / rng.choice(["b", "d/c", "d/e/f", "x", "ü", "a"])).unlink(missing_ok=True)
    wanted = {f"s/{k}": v for k, v in tree(src).items()}
    shutil.copytree(drive, ready, symlinks=True)

    def start():
        shutil.rmtree(drive)
        shutil.copytree(ready, drive, symlinks=True)

    def restored(run):
        out = home / "out"
        shutil.rmtree(out, ignore_errors=True)
        assert not store.restore(run, target=str(out))[1].problems
        return tree(out)
    steps = 0
    for at in every_step(monkeypatch, drive, start, lambda: store.run([str(src)], keep=3)):
        steps += 1
        for run in store.runs():
            assert restored(run) == truth.get(run, wanted), (at, run)
        last, result = store.run([str(src)], keep=3)
        assert not result.problems and restored(last) == wanted, at
        assert len(store.runs()) <= 3 and tree(src) == {k[2:]: v for k, v in wanted.items()}
        for run in store.runs():
            assert restored(run) == truth.get(run, wanted), (at, run)
    assert steps > 50
    print(steps, "pulls")


@ubuntu
@pytest.mark.parametrize("seed", range(int(os.environ.get("SEEDS", 1))))
def test_sync_survives_the_cable_at_every_step(tmp_path, monkeypatch, seed):
    rng = random.Random(seed)
    pc, usb, base = tmp_path / "pc", tmp_path / "usb", tmp_path / "base.json"
    names = ["a", "b", "d/c", "d/e/f", "x", "ü"]
    pc.mkdir()
    usb.mkdir()
    sync.mark(str(usb), str(usb / "Sync"), "job")
    job = sync.Syncer("job", str(pc), str(usb / "Sync"), str(usb / "Archive"), str(base))
    for name in names:
        write(pc, name, f"first {name}")
    job.run()
    for name in names:  # every kind of change on both sides
        side, change = rng.choice([pc, usb / "Sync"]), rng.choice(["edit", "edit both", "delete", "none"])
        if change == "delete":
            (side / name).unlink()
        elif change != "none":
            write(pc, name, f"pc {name}", 2_000_000_000)
            if change == "edit both":
                write(usb / "Sync", name, f"usb {name} longer", 2_000_000_100)
    for number in range(4):
        write(pc, f"from pc/{number}", f"{number}")
    write(usb / "Sync", "from usb", "2")
    old = [tmp_path / "old-pc", tmp_path / "old-usb"]
    shutil.copytree(pc, old[0])
    shutil.copytree(usb, old[1])
    shutil.copy(base, tmp_path / "old-base")
    contents = set(tree(pc).values()) | set(tree(usb / "Sync").values())

    def start():
        for folder, kept in zip((pc, usb), old):
            shutil.rmtree(folder)
            shutil.copytree(kept, folder)
        shutil.copy(tmp_path / "old-base", base)

    def everything():
        return set(tree(pc).values()) | set(tree(usb).values()) - {"job"}
    start()
    job.run(allow_deletes=True)
    wanted = set(tree(pc).values())
    steps = 0
    for at in every_step(monkeypatch, usb, start, lambda: job.run(allow_deletes=True)):
        steps += 1
        assert contents <= everything(), at
        assert not job.run(allow_deletes=True).problems, at
        assert tree(pc) == {k: v for k, v in tree(usb / "Sync").items() if k != sync.MARKER}, at
        # A conflict that was cut off may leave one more copy, but never one less.
        assert contents <= everything() and set(tree(pc).values()) == wanted, at
    assert steps > 30
    print(steps, "pulls")
