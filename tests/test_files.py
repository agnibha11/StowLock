import contextlib
import ctypes
import dataclasses
import errno
import gzip
import os
import pathlib
import random
import re
import shutil
import stat
import subprocess
import sys
import time
import types
from datetime import datetime, timezone

import pytest

from stowlock import backup, config, fsops, importer, sync, system
from stowlock.backup import BackupSet

on_windows = pytest.mark.skipif(os.name != "nt", reason="Windows' own habits")
ubuntu = pytest.mark.skipif(os.name == "nt", reason="Windows has no such names and permissions")


def write(root, rel, text, mtime=None):
    path = root / rel
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text)
    if mtime:
        os.utime(path, (mtime, mtime))
    return path


def kept(store, src):
    """Where a backup keeps the files of a source: below its whole path."""
    return pathlib.Path(store) / "current" / backup.full_label(str(src))


def as_before(store, sources):
    """Turn a new backup into one as StowLock 0.8.0 left it."""
    short = backup.source_labels(sources)
    root = pathlib.Path(store.root)
    names = {backup.full_label(source): label for source, label in short.items()}

    def old(rel):
        label = next(label for label in names if rel.startswith(label + "/"))
        return names[label] + rel[len(label):]
    for run in store.runs():
        data = store.manifest(run)
        data["files"] = {old(rel): item[:5] for rel, item in data["files"].items()}
        data["links"] = {old(rel): link for rel, link in data["links"].items()}
        data["names"] = {old(rel): old(name) for rel, name in data["names"].items()}
        data["sources"] = {names[label]: source for label, source in data["sources"].items()}
        store._save_manifest(run, data)
    for base in (root / "current", *(root / "versions").iterdir()):
        there = {name: root / f"between {name}" for label, name in names.items() if (base / label).exists()}
        for label, name in names.items():
            if name in there:
                os.rename(base / label, there[name])
        for label in names:
            shutil.rmtree(base / label.partition("/")[0], ignore_errors=True)
        for name, place in there.items():
            os.rename(place, base / name)
    os.rename(root / ".manifests", root / "manifests")
    with contextlib.suppress(FileNotFoundError):
        os.unlink(root / "manifests/checked.json")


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
    assert len(store.runs()) == 3 and {min(truth), max(truth)} < set(store.runs())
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
    assert tree(kept(tmp_path / "d", src)) == {"f": "precious"}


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


@pytest.mark.parametrize("damage", [
    b"", b"\0" * 300, b"half", b"{}", b"deep", b"[]", b'{"files": [], "names": {}, "links": {}, "sources": {}}',
    b'{"files": {"s/f": 5}, "names": {}, "links": {}, "sources": {}}',
    b'{"files": {"s/f": [1, 2, null, "3", null]}, "names": {}, "links": {}, "sources": {}}',
    b'{"files": {}, "names": {"s/f": 7}, "links": {}, "sources": {}}'])
def test_a_damaged_list_does_not_stop_backups(tmp_path, damage):
    src, store = tmp_path / "s", BackupSet(str(tmp_path / "d"))
    write(src, "f", "1")
    first, _ = store.run([str(src)])
    write(src, "f", "22")
    second, _ = store.run([str(src)])
    path = tmp_path / "d" / ".manifests" / f"{second}.json.gz"
    whole = path.read_bytes()
    path.write_bytes({b"half": whole[:len(whole) // 2], b"deep": gzip.compress(b"[" * 200_000)}.get(
        damage, gzip.compress(damage) if damage[:1] in (b"{", b"[") else damage))
    with pytest.raises(ValueError, match="list of this backup version is damaged"):
        store.restore(second, target=str(tmp_path / "damaged"))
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
    label = backup.full_label(str(src))
    name, kept = (label + text[1:] if text[0] == "s" else text for text in (name, kept))
    data["files"], data["names"] = {kept: data["files"][label + "/f"]}, {kept: name}
    store._save_manifest(run, data)
    out = tmp_path / "in" / "out"
    _, result = store.restore(run, target=str(out))
    assert [why for _, why in result.problems] == ["unsafe path in the backup list"]
    assert not (out.exists() and tree(out)) and not list(tmp_path.rglob("evil"))


def change_list(store, run, **parts):
    """Put something into a backup list, as someone with the drive in their hands could."""
    data = store.manifest(run)
    data.update(parts)
    store._save_manifest(run, data)


@ubuntu
@pytest.mark.parametrize("mode, kept", [(0o4755, 0o755), (0o2755, 0o755), (0o1777, 0o775), (0o666, 0o664),
                                        (0o600, 0o600), (1 << 40 | 0o640, 0o640), (-1, 0o775)])
def test_a_restored_file_gets_no_special_rights(tmp_path, mode, kept):
    """A program that runs with the rights of its owner, or a file that everyone on this computer may change."""
    src, store = tmp_path / "s", BackupSet(str(tmp_path / "d"))
    write(src, "f", "x")
    run, _ = store.run([str(src)])
    (name, item), = store.manifest(run)["files"].items()
    change_list(store, run, files={name: [*item[:4], mode]})
    _, result = store.restore(target=str(tmp_path / "out"))
    assert not result.problems and (tmp_path / "out/s/f").stat().st_mode & 0o7777 == kept


def test_one_impossible_name_does_not_stop_a_restore(tmp_path):
    src, store = tmp_path / "s", BackupSet(str(tmp_path / "d"))
    write(src, "f", "x")
    run, _ = store.run([str(src)])
    (name, item), = store.manifest(run)["files"].items()
    change_list(store, run, files={name: item, name + "\0": item}, links={name + "a\0b": "x", name + "c": "x\0y"})
    _, result = store.restore(target=str(tmp_path / "out"))
    assert tree(tmp_path / "out") == {"s/f": "x"} and len(result.problems) == 3


def test_a_list_that_unpacks_without_end_is_refused(tmp_path, monkeypatch):
    """A few megabytes on a drive could otherwise fill all the memory as soon as it is plugged in."""
    src, store = tmp_path / "s", BackupSet(str(tmp_path / "d"))
    write(src, "f", "x")
    first, _ = store.run([str(src)])
    monkeypatch.setattr(backup, "LIST_ROOM", 1 << 20)
    path = tmp_path / "d/.manifests/2030-01-01T000000Z.json.gz"
    whole = gzip.decompress((tmp_path / f"d/.manifests/{first}.json.gz").read_bytes())
    path.write_bytes(gzip.compress(whole + b" " * (3 << 20)))
    with pytest.raises(ValueError, match="damaged"):
        store.manifest("2030-01-01T000000Z")
    write(src, "f", "new")
    assert not store.run([str(src)])[1].problems and len(store.runs()) == 2


@ubuntu
def test_a_list_that_is_not_a_file_is_refused(tmp_path):
    """Opening a pipe would wait for ever, and a link could lead to anything on this computer."""
    src, store = tmp_path / "s", BackupSet(str(tmp_path / "d"))
    write(src, "f", "x")
    first, _ = store.run([str(src)])
    os.mkfifo(tmp_path / "d/.manifests/2030-01-01T000000Z.json.gz")
    os.symlink(tmp_path / f"d/.manifests/{first}.json.gz", tmp_path / "d/.manifests/2030-01-01T000001Z.json.gz")
    for run in store.runs()[1:]:
        with pytest.raises(ValueError, match="damaged"):
            store.manifest(run)
    write(src, "f", "new")
    last, result = store.run([str(src)])
    assert not result.problems and store.runs() == [first, last]


@pytest.mark.parametrize("name", ["2027-99-99T999999Z", "9999-12-31T235959Z", "0000-00-00T000000Z"])
def test_an_impossible_date_on_the_drive_does_not_stop_backups(tmp_path, name):
    src, store = tmp_path / "s", BackupSet(str(tmp_path / "d"))
    write(src, "f", "1")
    first, _ = store.run([str(src)])
    (tmp_path / "d/versions" / name).mkdir()
    (tmp_path / "d/.manifests" / f"{name}.json.gz").write_bytes(b"x")
    write(src, "f", "22")
    last, result = store.run([str(src)])
    assert not result.problems and store.runs() == [first, last] and last < "2100"
    store.restore(first, target=str(tmp_path / "out"))
    assert tree(tmp_path / "out") == {"s/f": "1"}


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
        import _winapi
        _winapi.CreateJunction(str(elsewhere), str(folder))
    else:
        folder.symlink_to(elsewhere)


@pytest.mark.skipif(os.name != "nt", reason="only Windows refuses it")
def test_small_files_are_replaced_when_write_protected(tmp_path):
    """Read-only in the properties of a folder protects all files in it."""
    for name in ("note", "note.new"):
        write(tmp_path, name, "old")
        (tmp_path / name).chmod(0o444)
    fsops.save(str(tmp_path / "note"), b"new")
    assert tree(tmp_path) == {"note": "new"}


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
    lead_away(kept(tmp_path / "drive/d", src) / "a", tmp_path / "private")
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
    write(src, "g", "y")
    run, _ = store.run([str(src)])
    data = store.manifest(run)
    data["sources"] = {backup.full_label(str(src)): str(tmp_path / "autostart")}
    store._save_manifest(run, data)
    _, result = store.restore(known={os.path.normcase(str(src))})
    problem, = result.problems  # one for the whole folder
    assert "not in StowLock's settings" in problem[1] and not (tmp_path / "autostart").exists()
    _, result = store.restore(target=str(tmp_path / "out"), known=set())
    assert not result.problems and tree(tmp_path / "out") == {"s/f": "x", "s/g": "y"}


def test_choosing_files_to_restore(tmp_path):
    src, store = tmp_path / "s", BackupSet(str(tmp_path / "d"))
    for name, text in (("a", "1"), ("sub/b", "22"), ("sub/deep/c", "333"), ("subway", "4444")):
        write(src, name, text)
    run, _ = store.run([str(src)])
    sizes, sources = store.contents(run)
    assert sizes == {"s/a": 1, "s/sub/b": 2, "s/sub/deep/c": 3, "s/subway": 4} and sources == [str(src)]
    for only, found in ((["s/sub"], ["s/sub/b", "s/sub/deep/c"]), (["s/a", "s/sub/deep/"], ["s/a", "s/sub/deep/c"]),
                        (["s"], list(sizes)), ((), list(sizes)), (["s/subway"], ["s/subway"])):
        out, seen = tmp_path / f"out-{'-'.join(only).replace('/', '_')}", []
        store.restore(run, only, str(out), meter=lambda state: seen.append(state))
        assert sorted(tree(out)) == found, only
        total = sum(sizes[name] for name in found)
        done = [state["done"] for state in seen]
        assert done == sorted(done) and done[0] == 0 and done[-1] == total == seen[-1]["total"], seen
        assert [seen[-1]["number"], seen[-1]["count"], seen[-1]["name"]] == [len(found), len(found), found[-1]]
    with pytest.raises(ValueError, match="nothing in that version matches: s/su"):
        store.restore(run, ["s/su"], str(tmp_path / "none"))


def test_a_folder_without_a_plan_is_named_once(tmp_path):
    store = BackupSet(str(tmp_path / "d"))
    for n in range(5):
        write(tmp_path, f"known/{n}", "x"), write(tmp_path, f"old/{n}", "x")
    run, _ = store.run([str(tmp_path / "known"), str(tmp_path / "old")])
    shutil.rmtree(tmp_path / "known"), shutil.rmtree(tmp_path / "old")
    _, result = store.restore(run, known={os.path.normcase(tmp_path / "known")})
    assert result.copied == 5 and len(os.listdir(tmp_path / "known")) == 5 and not (tmp_path / "old").exists()
    assert [name for name, _ in result.problems] == [str(tmp_path / "old")], "one message, and not one for each file"


def test_choosing_every_one_of_many_files_is_quick(tmp_path):
    src, store = tmp_path / "s", BackupSet(str(tmp_path / "d"))
    write(src, "f", "x")
    run, _ = store.run([str(src)])
    data = store.manifest(run)
    (name, item), = data["files"].items()
    data["files"] = {f"{name} missing {n}": item for n in range(30000)}
    store._save_manifest(run, data)
    chosen = [name for name in store.files(run) if not name.endswith(" 7")]
    began = time.monotonic()
    _, result = store.restore(run, chosen, str(tmp_path / "out"))
    assert len(result.problems) == 29999 and time.monotonic() - began < 20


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


@pytest.mark.parametrize("name", ["desktop.ini", "zzz", "9999-12-31T235959Z", "2027-99-99T999999Z"])
def test_something_else_in_the_archive_does_not_stop_the_sync(pair, name):
    a, b, s, archive = pair
    write(a, "one", "1")
    s.run()
    write(archive, name + "/x" if name[0].isdigit() else name, "not ours")
    write(a, "one", "22")
    assert not s.run().problems and tree(b) == {"one": "22"} and "1" in tree(archive).values()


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


@pytest.mark.parametrize("text", ["{broken", "5", "[]", '{"g": 5}', '{"g": [[1, 2, null]]}', '{"g": [[1], [2]]}',
                                  '{"g": [5, 6]}', "[" * 100_000, "\0"])
def test_a_damaged_sync_memory_never_stops_the_sync(pair, tmp_path, text):
    a, b, s, _ = pair
    write(a, "f", "x")
    write(a, "g", "y")
    s.run()
    (tmp_path / "base.json").write_text(text)
    (a / "g").unlink()
    s.run()
    assert tree(a) == tree(b) == {"f": "x", "g": "y"}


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


def test_a_folder_that_became_a_file_takes_one_run(pair):
    a, b, s, archive = pair
    for side in (a, b), (b, a):
        write(side[0], "was a folder/x", "1"), write(side[0], "was a folder/deep/y", "2"), write(side[0], "was a file", "3")
        assert not s.run().problems
        shutil.rmtree(side[0] / "was a folder"), (side[0] / "was a file").unlink()
        write(side[0], "was a folder", "4"), write(side[0], "was a file/z", "5")
        assert not s.run(allow_deletes=True).problems
        for one in side:
            assert {k: v for k, v in tree(one).items() if k != sync.MARKER} == {"was a folder": "4", "was a file/z": "5"}
            (one / "was a folder").unlink(), shutil.rmtree(one / "was a file")
        assert not s.run(allow_deletes=True).changed
    assert {"1", "2", "3"} <= set(tree(archive).values())
    write(a, "both/x", "1")
    write(b, "both", "2")  # only a person can say which one it should be
    for _ in range(2):
        assert [why for _, why in s.run().problems] and (a / "both/x").read_text() == "1" and (b / "both").read_text() == "2"


@pytest.mark.parametrize("seed", range(3, 3 + int(os.environ.get("SEEDS", 1))))
def test_random_sync_converges_without_losing_content(pair, seed):
    a, b, s, archive = pair
    rng = random.Random(seed)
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
    assert set(tree(kept(tmp_path / "d", src))) == {"a%3Ab%3F/c.%20", "a%3Ab", "key"}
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
    monkeypatch.setattr(fsops, "rename", careful)
    (usb / "set").mkdir()
    store = BackupSet(str(usb / "set"))
    meters = []
    _, result = store.run([str(src)], meter=meters.append)
    assert result.copied == 450 and not result.problems
    assert len(waits) <= 90  # 10 groups, 7 folders
    assert tree(kept(usb / "set", src)) == tree(src)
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
    assert tree(kept(tmp_path / "d", src)) == tree(src)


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
    assert "4" not in tree(kept(tmp_path / "d", src))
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


@ubuntu
def test_a_file_that_changes_while_it_is_copied_and_gets_its_old_date_again(tmp_path, monkeypatch):
    src, store = tmp_path / "s", BackupSet(str(tmp_path / "d"))
    write(src, "a", "first")
    real = fsops.set_date

    def set_date(path, changed):
        real(path, changed)
        write(src, "a", "other"), real(str(src / "a"), changed)
    monkeypatch.setattr(fsops, "set_date", set_date)
    _, result = store.run([str(src)])
    assert not result.copied and "changing while it was copied" in result.problems[0][1]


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
    assert {p.name: p.read_bytes() for p in kept(usb / "set", src).iterdir()} == wanted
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
        assert seen(kept(usb / name, src)) == dates
        store.restore(target=str(tmp_path / "back" / name))
        assert seen(tmp_path / "back" / name / "s") == dates
        importer.run(str(src), str(usb / ("Imports " + name)), today="day")
        assert seen(usb / ("Imports " + name) / "day") == dates
        place = usb / ("Sync " + name)
        sync.mark(str(usb), str(place), "job")
        sync.Syncer("job", str(src), str(place), str(usb / "Archive"), str(tmp_path / name)).run()
        assert {n: d for n, d in seen(place).items() if n in dates} == dates


# ---------- the cable pulled at every single step ----------

def whole(path):
    """A path of fsops.Folder as people write it."""
    start = re.match("/proc/self/fd/[0-9]+", str(path))
    return os.readlink(start[0]) + str(path)[start.end():] if start else str(path)


class Cable:
    """Takes the drive away at the given file operation on it, before or after it is carried out."""
    STEPS = "rename", "replace", "unlink", "mkdir", "rmdir", "open", "utime", "symlink", "scandir"

    def __init__(self, monkeypatch, drive, at):
        self.drive, self.left, self.before, self.out = str(drive), at // 2, at % 2, False
        for name in self.STEPS:
            monkeypatch.setattr(os, name, self.wrap(getattr(os, name)))
        monkeypatch.setattr(fsops, "rename", lambda *paths: os.rename(*paths))
        monkeypatch.setattr(fsops, "unlink", lambda path: os.unlink(path))

    def wrap(self, real):
        def step(*args, **more):
            places = [whole(a) for a in args if isinstance(a, (str, os.PathLike))]
            touches = any(self.drive in place for place in places)
            if self.out and any(self.drive + "-away" in place for place in places):
                raise OSError(errno.EIO, "I/O error")  # a folder that was open when the cable was pulled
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
            if system.WINDOWS:  # it does not rename a folder with open files, but lets go of one that leads there
                REAL["rmdir"](self.drive)
            else:
                REAL["rename"](self.drive, self.drive + "-away")
            raise OSError(errno.EIO, "I/O error")
        return step

    def put_back(self):
        assert not os.path.lexists(self.drive), "the drive's folder appeared again on the computer"
        if system.WINDOWS:
            lead_away(pathlib.Path(self.drive), self.drive + "-disk")
        else:
            REAL["rename"](self.drive + "-away", self.drive)


class Hiccup(Cable):
    """One operation fails, for the drive or the computer's folder, and the next one works again."""
    STEPS = *Cable.STEPS, "lstat", "fsync"
    ERRORS = errno.EBUSY, errno.EACCES, errno.EIO, errno.EMFILE, errno.EINVAL

    def __init__(self, monkeypatch, drive, at):
        self.at = at
        super().__init__(monkeypatch, os.path.dirname(drive), 2 * at)

    def wrap(self, real):
        def step(*args, **more):
            if not self.out and (type(args[0]) is int or any(self.drive in whole(a) for a in args)):
                self.left -= 1
                if self.left < 0:
                    self.out = True
                    number = self.ERRORS[self.at % len(self.ERRORS)]
                    raise OSError(number, os.strerror(number))
            return real(*args, **more)
        return step

    def put_back(self):
        pass


REAL = {name: getattr(os, name) for name in (*Cable.STEPS, "close")}


def new_drive(path):
    """A folder that Cable can take away. Returns where its files really are."""
    if not system.WINDOWS:
        path.mkdir()
        return path
    disk = path.with_name(path.name + "-disk")
    disk.mkdir()
    lead_away(path, disk)
    return disk


def no_waiting(monkeypatch):
    """Windows writes out the whole disk to have a name on it. Hundreds of times, that takes an hour and proves nothing."""
    if system.WINDOWS:
        from stowlock.windows import api
        monkeypatch.setattr(api, "save_names", lambda _: True)


def every_step(monkeypatch, drive, start, work, Cable=Cable, part=0, parts=1):
    """Call start() and then work() with the cable pulled one step later each time. Yields after each."""
    for at in range(part, 10_000, parts):
        start()
        with monkeypatch.context() as patch:
            cable = Cable(patch, str(drive), at)
            try:
                work()
            except (OSError, fsops.FileProblem):
                assert cable.out
        if not cable.out:
            return
        cable.put_back()
        yield at


@pytest.mark.parametrize("seed", range(int(os.environ.get("SEEDS", 1))))
@pytest.mark.parametrize("fault", [Cable, Hiccup])
@pytest.mark.parametrize("part", range(4))  # each takes every fourth step, so that they can run at the same time
def test_backup_survives_the_cable_at_every_step(tmp_path, monkeypatch, seed, fault, part):
    no_waiting(monkeypatch)
    rng = random.Random(seed)
    home, src, drive = tmp_path / "home", tmp_path / "home" / "s", tmp_path / "usb"
    ready, truth = tmp_path / "ready", {}
    store, disk = BackupSet(str(drive / "set")), new_drive(drive)
    (drive / "set").mkdir()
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
        shutil.rmtree(disk)
        shutil.copytree(ready, disk, symlinks=True)

    def restored(run):
        out = home / "out"
        shutil.rmtree(out, ignore_errors=True)
        assert not store.restore(run, target=str(out))[1].problems
        return tree(out)
    steps, told, earlier = 0, [], truth[max(truth)]

    def work():
        told[:] = [""]  # every name, if it does not get to the end
        told[:] = [path.replace("\\", "/") for path, _ in store.run([str(src)], keep=3)[1].problems]
    for at in every_step(monkeypatch, drive, start, work, fault, part, 4):
        steps += 1
        for run in store.runs():
            found, right = restored(run), truth.get(run, wanted)
            if fault is Hiccup and run not in truth:  # a file that could not be copied stays as it was, and is named
                for name in {k for k in {**found, **right} if found.get(k) != right.get(k)}:
                    assert found.get(name) == earlier.get(name), (at, name)
                    parts = name.split("/")  # or a folder that it is in
                    names = tuple("/".join(parts[:end]) for end in range(1, len(parts) + 1))
                    assert any(path.endswith(names) or not path for path in told), (at, name, told)
            else:
                assert found == right, (at, run)
        last, result = store.run([str(src)], keep=3)
        assert not result.problems and restored(last) == wanted, at
        assert len(store.runs()) <= 3 and tree(src) == {k[2:]: v for k, v in wanted.items()}
        for run in store.runs():
            if fault is Cable or run in truth or run == last:
                assert restored(run) == truth.get(run, wanted), (at, run)
    assert steps > 50 // 4
    print(steps, "pulls")


@pytest.mark.parametrize("seed", range(int(os.environ.get("SEEDS", 1))))
@pytest.mark.parametrize("fault", [Cable, Hiccup])
def test_sync_survives_the_cable_at_every_step(tmp_path, monkeypatch, seed, fault):
    rng = random.Random(seed)
    pc, usb, base = tmp_path / "pc", tmp_path / "usb", tmp_path / "base.json"
    names = ["a", "b", "d/c", "d/e/f", "x", "ü"]
    pc.mkdir()
    disk = new_drive(usb)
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
        for folder, kept in zip((pc, disk), old):
            shutil.rmtree(folder)
            shutil.copytree(kept, folder)
        shutil.copy(tmp_path / "old-base", base)

    def everything():
        return set(tree(pc).values()) | set(tree(usb).values()) - {"job"}
    start()
    job.run(allow_deletes=True)
    wanted = set(tree(pc).values())
    steps = 0
    for at in every_step(monkeypatch, usb, start, lambda: job.run(allow_deletes=True), fault):
        steps += 1
        assert contents <= everything(), at
        assert not job.run(allow_deletes=True).problems, at
        assert tree(pc) == {k: v for k, v in tree(usb / "Sync").items() if k != sync.MARKER}, at
        # A conflict that was cut off may leave one more copy, but never one less.
        assert contents <= everything() and set(tree(pc).values()) == wanted, at
    assert steps > 30
    print(steps, "pulls")


@pytest.mark.parametrize("unread", [None, "edited", "both", "new", ""])
def test_a_sync_that_was_cut_off_does_not_trust_a_forgetful_drive(pair, monkeypatch, unread):
    """A drive can lose what it got in the last seconds. That must not look as if somebody had changed it there."""
    pc, usb, job, archive = pair
    for name in ("same", "edited", "deleted", "both", "d/later"):
        write(pc, name, f"first {name}", 1_000_000_000)
    assert not job.run().problems
    before = usb.with_name("before")
    write(pc, "edited", "second", 1_500_000_000), write(pc, "new/1", "1"), write(pc, "new/2", "2")
    (pc / "deleted").unlink()
    write(pc, "both", "mine", 1_700_000_000), write(usb, "both", "theirs", 1_600_000_000)
    shutil.copytree(usb, before)

    def gone(*_, **__):
        raise OSError(errno.EIO, "the cable was pulled out")
    with monkeypatch.context() as patch:
        real = fsops.save_names
        patch.setattr(fsops, "save_names", lambda *folders, **more: (
            gone() if folders[0] == job.roots[1] and not more else real(*folders, **more)))  # after the very last change
        with pytest.raises(OSError):
            job.run()
    mine = {k: v for k, v in tree(pc).items()}
    assert mine["both"] == "mine" and "theirs" in mine.values()
    shutil.rmtree(usb), shutil.copytree(before, usb), shutil.rmtree(archive, ignore_errors=True)  # it forgot everything
    if unread is not None:  # and for a while, a part of it cannot even be read
        def scan(root, *args):
            found = look(root, *args)
            if root == job.roots[1]:
                found.unreadable[unread] = "it does not answer"
                found.files = {rel: item for rel, item in found.files.items() if not found.unknown(rel)}
            return found
        with monkeypatch.context() as patch:
            look = fsops.scan
            patch.setattr(fsops, "scan", scan)
            for _ in range(2):
                assert len(job.run().problems) == 1
    assert not job.run().problems
    assert tree(pc) == mine == {k: v for k, v in tree(usb).items() if k != sync.MARKER}
    (usb / "new/1").unlink()  # what a person deletes after a run that ended well stays deleted
    assert not job.run().problems
    assert not (pc / "new/1").exists() and not job.run().changed


@pytest.mark.parametrize("other_drive", [False, True])
def test_an_old_copy_is_safe_before_the_new_one_takes_its_place(tmp_path, monkeypatch, other_drive):
    steps, drive, pc = [], tmp_path / "drive", tmp_path / "pc"
    monkeypatch.setattr(fsops, "_kind", lambda _: "vfat")
    write(drive, "d/a", "old"), write(pc, "a", "new"), (drive / "archive").mkdir()
    rename, unlink, save = os.rename, os.unlink, fsops.save_names

    def renamed(old, new):
        if other_drive and "archive" in whole(new) and fsops.PREFIX not in str(old):
            raise OSError(errno.EXDEV, "another drive")
        steps.append("name " + os.path.relpath(whole(new), drive).replace(os.sep, "/"))
        rename(old, new)
    monkeypatch.setattr(fsops, "rename", renamed)
    monkeypatch.setattr(os, "unlink", lambda path: (steps.append("delete " + os.path.basename(path)), unlink(path)))
    monkeypatch.setattr(fsops, "unlink", lambda path: os.unlink(path))
    monkeypatch.setattr(fsops, "save_names", lambda *folders, **more: (
        steps.append("save " + os.path.relpath(whole(folders[0]), drive).replace(os.sep, "/")), save(*folders, **more)))
    fsops.put(str(pc / "a"), str(drive), "d/a", (str(drive / "archive"), "run"))
    both = [s for s in steps if s.startswith(("save", "delete"))] if other_drive else steps
    first = ["save archive/run/d", "delete a", "save archive/run/d"] if other_drive else [
        "name archive/run/d/a", "save archive/run/d", "name d/a"]
    assert both == first + ["save d"]
    assert tree(drive) == {"d/a": "new", "archive/run/d/a": "old"}


def test_a_restore_says_when_another_version_took_the_place(tmp_path):
    src, store = tmp_path / "s", BackupSet(str(tmp_path / "set"))
    write(src, "a", "one"), write(src, "b", "same")
    first, _ = store.run([str(src)], now=datetime(2026, 1, 1, tzinfo=timezone.utc))
    write(src, "a", "two", 2_000_000_000)
    store.run([str(src)], now=datetime(2026, 1, 2, tzinfo=timezone.utc))
    assert not store.restore(first, target=str(tmp_path / "out"))[1].problems
    shutil.rmtree(tmp_path / "set/versions")  # the old copy is lost, and the new one has the same size
    result = store.restore(first, target=str(tmp_path / "out 2"))[1]
    assert [p[0] for p in result.problems] == ["s/a"] and "another version" in result.problems[0][1]
    os.utime(store.locate(backup.full_label(str(src)) + "/b", first), ns=(1, 1_000_000_000 - 7200 * 10**9))  # only the clock of a FAT drive
    data = store.manifest(first)
    data["files"][backup.full_label(str(src)) + "/b"][1] = 1_000_000_000
    store._save_manifest(first, data)
    assert [p[0] for p in store.restore(first, target=str(tmp_path / "out 3"))[1].problems] == ["s/a"]


def test_a_drive_that_does_not_answer_is_not_an_empty_place(pair, monkeypatch):
    """os.path.lexists() says no after any error. The old file would then be replaced without being kept."""
    pc, usb, job, archive = pair
    write(pc, "a", "old", 1_000_000_000)
    job.run()
    write(pc, "a", "new", 1_500_000_000)
    real, looks = os.lstat, []

    def lstat(path, *args, **more):
        if whole(path).endswith(str(usb / "a")):  # Windows has two spellings
            looks.append(path)
            if len(looks) == fails:
                raise OSError(errno.EBUSY, "Device or resource busy")
        return real(path, *args, **more)
    monkeypatch.setattr(os, "lstat", lstat)
    for fails in range(1, 20):
        looks.clear()
        job.run()
        kept = list(archive.rglob("a")) if archive.exists() else []
        assert "old" in [path.read_text() for path in (usb / "a", *kept)], fails
        if len(looks) < fails:
            break
        job.run()
        shutil.rmtree(archive, ignore_errors=True), write(usb, "a", "old", 1_000_000_000), write(pc, "a", "old", 1_000_000_000)
        job.run(), write(pc, "a", "new", 1_500_000_000)
    assert 3 < fails < 19 and (usb / "a").read_text() == "new"


@pytest.mark.parametrize("other_drive", [False, True])
def test_the_old_file_comes_back_when_the_new_one_cannot_take_its_place(tmp_path, monkeypatch, other_drive):
    """Such as on Windows, while a virus scanner holds the new copy."""
    write(tmp_path, "pc/d/a", "old", 1_000_000_000), write(tmp_path, "usb/a", "new"), (tmp_path / "archive").mkdir()
    real, held = fsops.rename, [True]

    def rename(*paths):
        old, new = map(whole, paths)
        if "tmp-" in old and new.endswith("a") and "archive" not in new and held.pop():
            held.append(False)
            raise OSError(errno.EBUSY, "in use")
        if other_drive and ("archive" in old) != ("archive" in new):
            raise OSError(errno.EXDEV, "another drive")
        real(*paths)
    monkeypatch.setattr(fsops, "rename", rename)
    with pytest.raises(OSError, match="in use"):
        fsops.put(str(tmp_path / "usb/a"), str(tmp_path / "pc"), "d/a", (str(tmp_path / "archive"), "run"))
    assert tree(tmp_path) == {"pc/d/a": "old", "usb/a": "new"} and not os.listdir(tmp_path / "archive")
    assert os.stat(tmp_path / "pc/d/a").st_mtime == 1_000_000_000


@pytest.fixture
def bad_spots(monkeypatch):
    """Files whose content cannot be read, as on a disk that begins to fail."""
    bad, fdopen, real_open = set(), os.fdopen, open

    class Failing:
        def __init__(self, file):
            self.file = file

        def read(self, size=-1):
            raise OSError(errno.EIO, "Input/output error")

        def fileno(self):
            return self.file.fileno()

        def __enter__(self):
            return self

        def __exit__(self, *_):
            self.file.close()

    def is_bad(number):
        return any(os.path.exists(path) and os.path.samestat(os.fstat(number), os.stat(path)) for path in bad)

    def wrapped(number, mode="r", *args, **more):
        file = fdopen(number, mode, *args, **more)
        return Failing(file) if mode == "rb" and is_bad(number) else file

    def opened(path, mode="r", *args, **more):
        file = real_open(path, mode, *args, **more)
        return Failing(file) if mode == "rb" and is_bad(file.fileno()) else file
    monkeypatch.setattr(os, "fdopen", wrapped)
    monkeypatch.setattr(fsops, "open", opened, raising=False)
    return bad


def test_a_bad_spot_on_the_computer_does_not_stop_the_backup(tmp_path, bad_spots):
    src, store = tmp_path / "s", BackupSet(str(tmp_path / "set"))
    for name in "abcd":
        write(src, name, f"first {name}", 1_000_000_000)
    first, _ = store.run([str(src)])
    for name in "bcd":
        write(src, name, f"second {name}", 1_500_000_000)
    write(src, "new", "new")
    bad_spots.update({src / "b", src / "new"})
    run, result = store.run([str(src)])
    assert result.copied == 2 and {os.path.basename(p) for p, _ in result.problems} == {"b", "new"}
    assert all("disk may be failing" in why for _, why in result.problems)
    out = tmp_path / "out"
    assert not store.restore(run, target=str(out))[1].problems
    assert tree(out) == {"s/a": "first a", "s/b": "first b", "s/c": "second c", "s/d": "second d"}


def test_a_bad_spot_on_the_drive_costs_one_file_when_restoring(tmp_path, bad_spots):
    src, store = tmp_path / "s", BackupSet(str(tmp_path / "set"))
    for name in "abcd":
        write(src, name, f"saved {name}", 1_000_000_000)
    store.run([str(src)])
    for name in "abc":
        write(src, name, f"edited {name}", 1_500_000_000)
    (src / "d").unlink()
    bad_spots.add(kept(tmp_path / "set", src) / "a")
    _, result = store.restore()
    assert [p[0] for p in result.problems] == ["s/a"] and "disk may be failing" in result.problems[0][1]
    now = tree(src)
    assert now["a"] == "edited a", "nothing may move before the stored copy is known to be good"
    assert {k: now[k] for k in "bcd"} == {k: f"saved {k}" for k in "bcd"} and len(result.conflicts) == 2
    write(src, "a", "edited a", 1_600_000_000)
    assert not store.run([str(src)])[1].problems  # this replaces it with a good one
    bad_spots.clear()
    assert not store.restore()[1].problems and tree(src)["a"] == "edited a"


def test_a_bad_spot_in_the_newest_list_does_not_end_all_backups(tmp_path, monkeypatch):
    src, store = tmp_path / "s", BackupSet(str(tmp_path / "set"))
    write(src, "a", "1")
    one, _ = store.run([str(src)], now=datetime(2026, 1, 1, tzinfo=timezone.utc))
    write(src, "a", "22")
    two, _ = store.run([str(src)], now=datetime(2026, 1, 2, tzinfo=timezone.utc))
    write(src, "a", "333")
    load = fsops.load
    with monkeypatch.context() as patch:
        def failing(path, room):
            if two in path:
                raise OSError(errno.EIO, "Input/output error")
            return load(path, room)
        patch.setattr(fsops, "load", failing)
        three, result = store.run([str(src)], now=datetime(2026, 1, 3, tzinfo=timezone.utc))
    assert not result.problems and store.runs() == [one, two, three]  # it may be readable again next time
    for run, text in ((one, "1"), (two, "22"), (three, "333")):
        assert not store.restore(run, target=str(tmp_path / run))[1].problems
        assert tree(tmp_path / run) == {"s/a": text}


def test_a_bad_spot_does_not_stop_a_sync(pair, bad_spots):
    pc, usb, job, archive = pair
    for name in "abcd":
        write(pc, name, f"first {name}", 1_000_000_000)
    job.run()
    write(usb, "a", "from the drive", 1_500_000_000), write(pc, "b", "from the computer", 1_500_000_000)
    write(pc, "c", "mine", 1_500_000_000), write(usb, "c", "theirs", 1_600_000_000), write(usb, "d", "edited", 1_500_000_000)
    bad_spots.update({usb / "a", usb / "c"})
    result = job.run()
    assert {p[0] for p in result.problems} == {"a", "c"}
    now = tree(pc)
    assert now["a"] == "first a" and now["c"] == "mine" and now["d"] == "edited" and tree(usb)["b"] == "from the computer"
    bad_spots.clear()  # the drive could read them after all
    assert not job.run().problems
    assert tree(pc)["a"] == "from the drive" and tree(pc)["c"] == "theirs" and "mine" in tree(pc).values()


def test_an_import_goes_on_after_a_bad_spot_but_not_without_the_card(tmp_path, bad_spots, monkeypatch):
    card, to = tmp_path / "card", tmp_path / "Imports"
    for name in "abc":
        write(card, name, f"photo {name}")
    bad_spots.add(card / "b")
    result = importer.run(str(card), str(to), today="day")
    assert result.copied == 2 and [p[0] for p in result.problems] == ["b"]
    bad_spots.update({card / "a", card / "b", card / "c"})
    shutil.rmtree(to)
    real = os.path.isdir
    monkeypatch.setattr(os.path, "isdir", lambda path: not str(path).endswith(str(card)) and real(path))
    with pytest.raises(OSError, match="card was unplugged"):
        importer.run(str(card), str(to), today="day")


def test_errors_are_sentences_with_the_file_they_are_about():
    assert fsops.tell(OSError(errno.EIO, "Input/output error", "/x/a")) == (
        "the drive did not answer. Check its cable, and the drive for errors: /x/a")
    assert "can only be read" in fsops.tell(OSError(errno.EROFS, "Read-only file system", "/x/a"))
    assert fsops.tell(ValueError("this is wrong")) == "this is wrong" and fsops.tell(OSError("no number")) == "no number"


@on_windows
def test_a_part_that_a_program_has_locked_is_said(tmp_path):
    """Python only knows "Permission denied" here, as for everything else that goes wrong while it reads."""
    import msvcrt
    write(tmp_path, "s/mail", "x" * 5000)
    with open(tmp_path / "s/mail", "r+b") as file:
        msvcrt.locking(file.fileno(), msvcrt.LK_NBLCK, 5000)
        _, result = BackupSet(str(tmp_path / "set")).run([str(tmp_path / "s")])
        file.seek(0)
        msvcrt.locking(file.fileno(), msvcrt.LK_UNLCK, 5000)
    assert "another program is using this file" in result.problems[0][1]


@pytest.mark.parametrize("modern", [True, False])
def test_a_rename_never_replaces_a_file(tmp_path, monkeypatch, modern):
    write(tmp_path, "one", "1"), write(tmp_path, "two", "2")
    if not modern:  # such as an NTFS drive on an older Ubuntu
        class Old:
            @staticmethod
            def renameat2(*_):
                ctypes.set_errno(errno.EINVAL)
                return -1
            statfs = renameat2
        monkeypatch.setattr(ctypes, "CDLL", lambda *_, **__: Old)
    with pytest.raises(FileExistsError):
        fsops.rename(str(tmp_path / "one"), str(tmp_path / "two"))
    fsops.rename(str(tmp_path / "one"), str(tmp_path / "ünï"))
    assert tree(tmp_path) == {"two": "2", "ünï": "1"}
    with pytest.raises(FileNotFoundError):
        fsops.rename(str(tmp_path / "one"), str(tmp_path / "three"))
    write(tmp_path, "s/a", "new"), (tmp_path / "d").mkdir()
    monkeypatch.setattr(fsops, "exists", lambda path: False)  # a program saves it right after the look
    write(tmp_path, "d/a", "saved just now")
    if modern:
        with pytest.raises(fsops.FileProblem, match="changed meanwhile"):
            fsops.put(str(tmp_path / "s/a"), str(tmp_path / "d"), "a")
        assert tree(tmp_path / "d") == {"a": "saved just now"}
        found = list(fsops.put_all([fsops.Copy("a", str(tmp_path / "s/a"), fsops.entry(str(tmp_path / "s/a")), None)], str(tmp_path / "d")))
        assert "changed meanwhile" in str(found[0][-1]) and tree(tmp_path / "d") == {"a": "saved just now"}


def test_trial_files_that_stayed_are_deleted_next_time(tmp_path, monkeypatch):
    unlink = os.unlink

    def busy(path, *args, **more):
        if "probe" in str(path):
            raise PermissionError(errno.EACCES, "in use")
        return unlink(path, *args, **more)
    with monkeypatch.context() as patch:
        patch.setattr(os, "unlink", busy)
        fsops.traits(str(tmp_path))
    assert any(fsops.PREFIX in name for name in os.listdir(tmp_path))
    fsops.remove_stale_temps(str(tmp_path))
    assert not os.listdir(tmp_path)
    write(tmp_path, "card/a", "photo"), write(tmp_path, f"Imports/day/{fsops.PREFIX}tmp-1", "half")
    assert importer.run(str(tmp_path / "card"), str(tmp_path / "Imports"), today="day").copied == 1
    assert tree(tmp_path / "Imports") == {"day/a": "photo"}


def test_names_are_saved_on_drives_without_a_log(tmp_path, monkeypatch):
    """FAT and NTFS save only the folder that is asked for, not the one that a new folder is in."""
    if system.WINDOWS:
        from stowlock.windows import api
        write(tmp_path, "d/a", "1")
        assert api.save_names(str(tmp_path / "d")) and api.save_names(system.long(str(tmp_path / "d")))
        assert not api.save_names("\\\\?\\Volume{00000000-0000-0000-0000-000000000000}\\x")
        return
    (tmp_path / "x/y").mkdir(parents=True)
    saved, whole, fsync = [], [], os.fsync
    monkeypatch.setattr(os, "fsync", lambda number: (saved.append(os.readlink(f"/proc/self/fd/{number}")), fsync(number)))
    monkeypatch.setattr(fsops, "_linux", lambda call, number, *_: whole.append(call))
    monkeypatch.setattr(os.path, "ismount", lambda path: path == str(tmp_path))
    place = str(tmp_path / "x/y")
    for kind, shared, folders in (("ext4", False, [place]), ("vfat", False, [place]),
                                  ("ntfs3", True, [place, str(tmp_path / "x"), str(tmp_path)])):
        saved.clear(), whole.clear()
        monkeypatch.setattr(fsops, "_kind", lambda _: kind)
        monkeypatch.setattr(fsops, "_shared", lambda _: shared)
        fsops.save_names(place)
        assert saved == folders and whole == (["syncfs"] if kind == "vfat" else [])
        saved.clear(), whole.clear()
        with fsops.Folder(str(tmp_path), "x/y") as folder:
            fsops.save_names(folder.path)
        assert saved == folders and whole == (["syncfs"] if kind == "vfat" else [])

    def broken(_):
        raise OSError(errno.EIO, "I/O error")
    monkeypatch.setattr(os, "fsync", broken)
    with pytest.raises(OSError):  # the original must not be deleted then
        fsops.save_names(place)


# ---------- what people have on Windows ----------



def every_file(root):
    """Like tree(), for any name and for paths of any length."""
    root, found = system.long(str(root)), {}
    for rel in fsops.scan(root, ()).files:
        with open(fsops.at(root, rel), "rb") as file:
            found[rel] = file.read().decode()
    return {rel: text for rel, text in found.items() if rel != sync.MARKER}


def put_in(root, files):
    root = system.long(str(root))
    for rel, text in files.items():
        os.makedirs(os.path.dirname(fsops.at(root, rel)), exist_ok=True)
        with open(fsops.at(root, rel), "wb") as file:
            file.write(text.encode())


@pytest.fixture
def blind_drive(monkeypatch):
    """Ubuntu with an exFAT drive, as far as that can be had without one: only the drive ignores the case."""
    real = fsops.traits
    monkeypatch.setattr(fsops, "traits", lambda root: dataclasses.replace(
        real(root), case_blind=os.path.basename(root) == "drive"))


@ubuntu
def test_case_changed_on_an_exfat_drive_reaches_ubuntu(pair, blind_drive):
    a, b, s, archive = pair
    put_in(a, {"letter.txt": "1", "Photos/Old/x.jpg": "2", "Photos/y.jpg": "3", "Work/a": "4", "Work/b": "5"})
    (a / "Photos").chmod(0o700)
    s.run()
    for old, new in (("letter.txt", "Letter.TXT"), ("Photos", "photos"), ("Work", "work")):
        os.rename(b / old, b / new)
    put_in(a, {"Photos/not on the drive yet.jpg": "6", "Work/c": "7"})
    (b / "work/b").unlink()
    number = (a / "letter.txt").stat().st_ino
    assert not s.run().problems and not s.run().problems
    assert every_file(a) == every_file(b) == {
        "Letter.TXT": "1", "photos/Old/x.jpg": "2", "photos/y.jpg": "3", "photos/not on the drive yet.jpg": "6",
        "work/a": "4", "work/c": "7"}
    assert (a / "Letter.TXT").stat().st_ino == number, "renamed, not copied again"
    assert (a / "photos").stat().st_mode & 0o777 == 0o700 and not (a / "Work").exists()
    assert [p.name for p in archive.rglob("*") if p.is_file()] == ["b"], "only what was deleted"
    assert not s.run().changed


@ubuntu
@pytest.mark.parametrize("side", ("computer", "drive"))
def test_a_folder_and_one_in_it_get_new_names_at_once(pair, blind_drive, side):
    a, b, s, archive = pair
    put_in(a, {**{f"Photos/Old/Sub/{n}.jpg": str(n) for n in range(30)}, "Photos/Old/b": "b", "Photos/a": "a", "other": "1"})
    s.run()
    one = a if side == "computer" else b
    for old, new in (("Photos", "photos"), ("photos/Old", "photos/old"), ("photos/old/Sub", "photos/old/SUB"),
                     ("photos/old/SUB/7.jpg", "photos/old/SUB/7.JPG")):
        os.rename(one / old, one / new)
    wanted = every_file(one)
    result = s.run()
    assert not result.problems and not result.changed
    assert every_file(a) == every_file(b) == wanted and len(wanted) == 33 and not archive.exists()
    assert not s.run().changed


@ubuntu
def test_a_folder_in_use_keeps_its_old_name_and_its_files_until_the_next_run(pair, blind_drive, monkeypatch):
    a, b, s, archive = pair
    put_in(a, {**{f"Photos/Old/{n}.jpg": str(n) for n in range(30)}, "Photos/y.jpg": "y", "other": "1"})
    s.run()
    os.rename(a / "Photos", a / "photos")
    put_in(a, {"photos/new.jpg": "new", "photos/y.jpg": "edited", "other": "2"})
    (a / "photos/Old/3.jpg").unlink()
    here, there, usual, tries = every_file(a), every_file(b), os.rename, []

    def rename(old, new):
        if "hotos" in os.path.basename(old):
            tries.append(old)
            raise OSError(errno.EBUSY, "Device or resource busy")
        usual(old, new)
    with monkeypatch.context() as patch:
        patch.setattr(os, "rename", rename)
        for _ in range(2):
            result = s.run()
            (place, why), = result.problems
            assert place == str(b / "Photos") and why and len(tries) == 1, "once, not for every file in it"
            assert every_file(a) == here and every_file(b) == {**there, "other": "2"}
            tries.clear()
    assert [p.name for p in archive.rglob("*") if p.is_file()] == ["other"]
    names = []
    with monkeypatch.context() as patch:
        patch.setattr(os, "rename", lambda old, new: (names.append(os.path.basename(new)), usual(old, new)))
        assert not s.run().problems
    assert [n for n in names if "hotos" in n] == ["photos (renaming)", "photos"], "once for the whole folder"
    assert every_file(a) == every_file(b) == here and not s.run().changed
    assert sorted(p.name for p in archive.rglob("*") if p.is_file()) == ["3.jpg", "other", "y.jpg"]


@ubuntu
def test_case_changed_on_ubuntu_reaches_an_exfat_drive(pair, blind_drive):
    a, b, s, archive = pair
    put_in(a, {"letter.txt": "1", "Photos/y.jpg": "2"})
    s.run()
    os.rename(a / "letter.txt", a / "Letter.txt")
    os.rename(a / "Photos", a / "photos")
    put_in(a, {"Letter.txt": "edited too"})
    result = s.run()
    assert not result.problems and result.copied == 1
    assert every_file(a) == every_file(b) == {"Letter.txt": "edited too", "photos/y.jpg": "2"}
    assert not s.run().changed


@ubuntu
def test_respell_never_replaces_or_follows(tmp_path):
    put_in(tmp_path, {"Dir/x": "old", "dir/x": "new", "Dir/y": "1", "away/z": "2"})
    with pytest.raises(FileExistsError):
        fsops.respell(str(tmp_path), "Dir/x", "dir/x", False)
    assert fsops.respell(str(tmp_path), "Dir/y", "dir/y", False) == [("Dir/y", "dir/y")]
    (tmp_path / "AWAY").symlink_to(tmp_path / "dir")
    with pytest.raises(FileExistsError):
        fsops.respell(str(tmp_path), "away/z", "AWAY/z", False)
    (tmp_path / "AWAY").unlink()
    assert every_file(tmp_path)["Dir/x"] == "old" and every_file(tmp_path)["away/z"] == "2"


@on_windows
@pytest.mark.parametrize("side", ("computer", "drive"))
def test_sync_follows_a_name_whose_case_was_changed(pair, side):
    a, b, s, archive = pair
    put_in(a, {"letter.txt": "1", "Photos/Old/x.jpg": "2", "Photos/y.jpg": "3", "other": "4"})
    s.run()
    one = a if side == "computer" else b
    os.rename(one / "letter.txt", one / "Letter.TXT")
    os.rename(one / "Photos", one / "photos")
    result = s.run()
    assert not result.problems
    wanted = {"Letter.TXT": "1", "photos/Old/x.jpg": "2", "photos/y.jpg": "3", "other": "4"}
    assert every_file(a) == every_file(b) == wanted and not archive.exists()
    put_in(a, {"Letter.TXT": "a new text"})
    put_in(b, {"photos/y.jpg": "a new photo"})
    assert s.run().copied == 2
    assert every_file(a) == every_file(b) == {**wanted, "Letter.TXT": "a new text", "photos/y.jpg": "a new photo"}
    result = s.run()
    assert not result.changed and not result.problems


@pytest.fixture
def exfat(monkeypatch):
    """On exFAT, Windows says yes to a rename that only changes upper and lower case, and does nothing."""
    from stowlock.windows import api
    real, kind = os.rename, api.file_system

    def rename(old, new):
        if os.path.normcase(old) != os.path.normcase(new):
            real(old, new)
    monkeypatch.setattr(api, "file_system", lambda path: "exFAT" if f"{os.sep}drive" in str(path) else kind(path))
    return lambda: monkeypatch.setattr(os, "rename", rename)


@on_windows
def test_sync_changes_the_case_of_names_on_exfat(pair, exfat, monkeypatch):
    a, b, s, archive = pair
    put_in(a, {"letter.txt": "1", "Photos/Old/x.jpg": "2", "Photos/y.jpg": "3", "x" * 251 + ".txt": "4"})
    s.run()
    os.rename(a / "letter.txt", a / "Letter.TXT")
    os.rename(a / "Photos", a / "photos")
    os.rename(a / ("x" * 251 + ".txt"), a / ("X" * 251 + ".txt"))
    wanted = {"Letter.TXT": "1", "photos/Old/x.jpg": "2", "photos/y.jpg": "3", "X" * 251 + ".txt": "4"}
    exfat()
    result = s.run()
    assert not result.problems and every_file(b) == wanted and not archive.exists()
    result = s.run()
    assert not result.changed and not result.problems and every_file(a) == wanted


@on_windows
@pytest.mark.parametrize("step", (1, 2))
def test_a_name_survives_when_its_case_cannot_be_changed(pair, exfat, monkeypatch, step):
    a, b, s, _ = pair
    put_in(a, {"Photos/x.jpg": "1"})
    s.run()
    os.rename(a / "Photos", a / "photos")
    exfat()
    usual, calls = os.rename, []

    def rename(old, new):
        if "hotos" in os.path.basename(old):
            calls.append(old)
            if len(calls) == step:
                raise OSError(errno.EACCES, "no")
        usual(old, new)
    monkeypatch.setattr(system, "patient", lambda action, *args: action(*args))
    monkeypatch.setattr(fsops, "patient", lambda action, *args: action(*args))
    monkeypatch.setattr(os, "rename", rename)
    assert len(s.run().problems) == 1
    assert every_file(b) == {"Photos/x.jpg": "1"} and every_file(a) == {"photos/x.jpg": "1"}
    assert not s.run().problems
    assert every_file(a) == every_file(b) == {"photos/x.jpg": "1"}


@on_windows
def test_sync_keeps_an_edit_when_the_case_was_changed_too(pair):
    a, b, s, _ = pair
    put_in(a, {"letter.txt": "1", "plan.txt": "1"})
    s.run()
    os.rename(a / "letter.txt", a / "Letter.txt")
    put_in(a, {"Letter.txt": "edited here"})
    os.rename(a / "plan.txt", a / "Plan.txt")
    put_in(b, {"plan.txt": "edited there"})
    for _ in range(2):
        assert not s.run().problems
    assert every_file(a) == every_file(b) == {"Letter.txt": "edited here", "Plan.txt": "edited there"}


@on_windows
def test_backup_follows_a_name_whose_case_was_changed(tmp_path):
    src, store = tmp_path / "s", BackupSet(str(tmp_path / "d"))
    put_in(src, {"letter.txt": "1", "Photos/Old/x.jpg": "2", "Photos/y.jpg": "3"})
    first, _ = store.run([str(src)])
    os.rename(src / "letter.txt", src / "Letter.txt")
    os.rename(src / "Photos", src / "photos")
    second, result = store.run([str(src)])
    assert not result.problems and not store.run([str(src)])[1].changed
    for run, wanted in ((first, {"s/letter.txt": "1", "s/Photos/Old/x.jpg": "2", "s/Photos/y.jpg": "3"}),
                        (second, {"s/Letter.txt": "1", "s/photos/Old/x.jpg": "2", "s/photos/y.jpg": "3"})):
        assert not store.restore(run, target=str(tmp_path / run))[1].problems
        assert every_file(tmp_path / run) == wanted


def test_names_that_differ_by_more_than_case_are_all_kept(tmp_path, pair):
    """To Python, a German sharp s is the same as two letters s. To a drive it is not."""
    a, b, s, _ = pair
    files = {"straße.txt": "1", "strasse.txt": "2", "ﬁlm": "3", "film": "4", "İ": "5", "i̇": "6"}
    put_in(a, files)
    for _ in range(2):
        assert not s.run().problems
    assert every_file(b) == files
    store = BackupSet(str(tmp_path / "d"))
    run, result = store.run([str(a)])
    assert not result.problems and not store.run([str(a)])[1].changed
    store.restore(run, target=str(tmp_path / "out"))
    assert every_file(tmp_path / "out" / "pc") == files


ODD = ("con", "nul.txt", "AUX", "ends with a dot.", "ends with a space ", " begins with one", "a%3Ab", "100%",
       "#1 [x] {y} 'z' & co;", "ছবি ও চিঠি.txt", "👩‍👩‍👧 family.txt", "\u202etxt.doc", "-rf", "~", "e\u0301", "\u00e9", "\ud800 half")


@on_windows
def test_odd_names_that_windows_allows(tmp_path, pair):
    a, b, s, _ = pair
    files = {f"{folder}{name}": name.encode("utf-8", "replace").decode() for name in ODD for folder in ("", "in con./")}
    put_in(a, files)
    for run in (0, 1):
        result = s.run()
        assert not result.problems and bool(result.copied) == (not run)
    assert every_file(b) == files
    store = BackupSet(str(tmp_path / "d"))
    run, result = store.run([str(a)])
    assert not result.problems and not store.run([str(a)])[1].changed
    assert not store.restore(run, target=str(tmp_path / "out"))[1].problems
    assert every_file(tmp_path / "out") == {fsops.portable("pc/" + rel): text for rel, text in files.items()}
    assert importer.run(str(a), str(tmp_path / "imports"), today="day").problems == []
    assert every_file(tmp_path / "imports" / "day") == files
    assert not store.restore(run)[1].problems  # to where they came from
    assert files.items() <= every_file(a).items()


@on_windows
def test_paths_far_beyond_the_old_limit(tmp_path, pair):
    a, b, s, archive = pair
    far = "/".join(["a folder whose name is rather long"] * 20)
    put_in(a, {f"{far}/one.txt": "1", f"{far}/two.txt": "2"})
    assert s.run().copied == 2 and every_file(b) == every_file(a)
    os.unlink(fsops.at(system.long(str(b)), f"{far}/one.txt"))
    put_in(b, {f"{far}/two.txt": "two"})
    result = s.run()
    assert (result.copied, result.removed, result.problems) == (1, 1, [])
    assert every_file(a) == every_file(b) == {f"{far}/two.txt": "two"}
    store = BackupSet(str(tmp_path / "d"))
    for text in ("v1", "v2", "v3"):
        put_in(a, {f"{far}/two.txt": text + text[-1] * int(text[-1])})
        run, result = store.run([str(a)], keep=2)
        assert not result.problems
    assert len(store.runs()) == 2
    assert not store.restore(run, target=str(tmp_path / "out"))[1].problems
    assert every_file(tmp_path / "out") == {f"pc/{far}/two.txt": "v3333"}


@on_windows
def test_write_protected_and_hidden_files(tmp_path, pair):
    import ctypes
    a, b, s, _ = pair

    def mark(path, attributes):
        assert ctypes.windll.kernel32.SetFileAttributesW(str(path), attributes)
    put_in(a, {"fixed": "1", "hidden": "1", "system": "1"})
    marks = {"fixed": 1, "hidden": 2, "system": 6}
    store = BackupSet(str(tmp_path / "d"))
    runs = []
    for turn in range(1, 4):
        for name, attributes in marks.items():
            mark(a / name, 0x80)
            (a / name).write_text("x" * turn)
            mark(a / name, attributes)
        run, result = store.run([str(a)], keep=2)
        assert (result.copied, result.problems) == (3, [])
        for folder, _, names in os.walk(tmp_path / "d"):  # someone protected the files on the drive
            for name in names:
                mark(os.path.join(folder, name), 1)
        runs.append(run)
        assert s.run().problems == [] and every_file(a) == every_file(b)
        for name in marks:
            mark(b / name, 1)
    assert store.runs() == [runs[0], runs[2]] and os.listdir(tmp_path / "d" / "versions") == [runs[1]]
    (b / "hidden").chmod(0o666)
    (b / "hidden").unlink()
    (a / "fixed").rename(a / "renamed")
    result = s.run()
    assert not result.problems and every_file(a) == every_file(b) == {"renamed": "xxx", "system": "xxx"}
    _, result = store.restore(runs[0])  # over protected files
    assert not result.problems and (a / "fixed").read_text() == (a / "system").read_text() == "x"


@on_windows
def test_old_versions_are_deleted_without_following_a_junction(tmp_path):
    """Someone could have put one on the drive."""
    src, store = tmp_path / "s", BackupSet(str(tmp_path / "d"))
    put_in(tmp_path / "private", {"diary": "precious", ".stowlock-tmp-1": "mine too"})
    for turn in range(4):
        put_in(src, {"f": "x" * turn})
        store.run([str(src)], keep=3)
        for version in os.listdir(tmp_path / "d" / "versions"):
            if not (tmp_path / "d" / "versions" / version / "away").exists():
                lead_away(tmp_path / "d" / "versions" / version / "away", tmp_path / "private")
        if not (kept(tmp_path / "d", src) / "away").exists():
            lead_away(kept(tmp_path / "d", src) / "away", tmp_path / "private")
    assert len(store.runs()) == 3
    assert sorted(os.listdir(tmp_path / "private")) == [".stowlock-tmp-1", "diary"]


@on_windows
def test_an_old_version_that_someone_looks_at_does_not_stop_the_backup(tmp_path):
    from stowlock.windows import api
    src, store = tmp_path / "s", BackupSet(str(tmp_path / "d"))
    for turn in range(3):
        put_in(src, {"f": "x" * turn, f"new {turn}": "1"})
        store.run([str(src)], keep=2)
    (old,) = os.listdir(tmp_path / "d/versions")
    put_in(src, {"f": "newest"})
    with api.Device(str(tmp_path / "d/versions" / old / backup.full_label(str(src)) / "f"), api.READ, share=1):
        for _ in range(2):
            run, result = store.run([str(src)], keep=1)
            (path, why), = result.problems
            assert path.endswith(old) and "another program is using this file" in why
    assert result.copied == 0 and every_file(kept(tmp_path / "d", src))["f"] == "newest"
    assert not store.run([str(src)], keep=1)[1].problems
    assert store.runs() == [run] and not os.listdir(tmp_path / "d/versions")


def test_what_the_virus_protection_does_is_said():
    for number, text in ((225, "virus protection"), (226, "virus protection"), (32, "another program")):
        error = OSError(errno.EINVAL, "Operation did not complete successfully")
        error.winerror = number
        assert text in fsops.explain(error)


@contextlib.contextmanager
def denied(path, what):
    """Take a right away from everyone, as Windows does for folders of other people."""
    subprocess.run(["icacls", str(path), "/deny", f"*S-1-1-0:({what})"], check=True, capture_output=True)
    try:
        yield
    finally:
        subprocess.run(["icacls", str(path), "/remove:d", "*S-1-1-0"], check=True, capture_output=True)


@on_windows
def test_what_windows_refuses_to_open_is_not_taken_for_deleted(tmp_path, pair):
    a, b, s, archive = pair
    put_in(a, {"letter": "1", "other/people": "2", "free": "3"})
    store = BackupSet(str(tmp_path / "d"))
    s.run()
    first, _ = store.run([str(a)])
    put_in(a, {"letter": "one", "free": "three"})
    with denied(a / "letter", "RD"), denied(a / "other", "RD"):
        result = s.run()
        assert result.removed == 0 and len(result.problems) == 2, result
        _, backup = store.run([str(a)])
        assert backup.removed == 0 and len(backup.problems) == 2, backup
    assert every_file(b) == {"letter": "1", "other/people": "2", "free": "three"} and not (archive / "x").exists()
    assert s.run().problems == store.run([str(a)])[1].problems == []
    assert every_file(a) == every_file(b) == {"letter": "one", "other/people": "2", "free": "three"}
    assert not store.restore(first, target=str(tmp_path / "out"))[1].problems
    assert every_file(tmp_path / "out/pc") == {"letter": "1", "other/people": "2", "free": "3"}


@on_windows
def test_sync_waits_for_files_that_a_program_holds(pair):
    from stowlock.windows import api
    a, b, s, _ = pair
    put_in(a, {"edited": "1", "deleted": "1"})
    s.run()
    put_in(a, {"edited": "one"})
    (b / "deleted").unlink()
    with api.Device(str(a / "edited"), api.READ, share=0), api.Device(str(a / "deleted"), api.READ, share=0):
        result = s.run()
        assert [why for _, why in result.problems] == ["another program is using this file"] * 2
    assert every_file(b) == {"edited": "1"}
    assert not s.run().problems and every_file(a) == every_file(b) == {"edited": "one"}


@on_windows
def test_a_copy_that_a_program_holds_is_not_written_again_and_again(tmp_path, pair, monkeypatch):
    """A film that someone watches from the drive would be copied there every few seconds until they are done."""
    from stowlock.windows import api
    a, b, s, _ = pair
    store = BackupSet(str(tmp_path / "d"))
    put_in(a, {"films/film": "1"})
    s.run()
    store.run([str(a)])
    put_in(a, {"films/film": "another cut"})
    copied, real = [], fsops._write_temp
    monkeypatch.setattr(fsops, "_write_temp", lambda *args, **more: copied.append(args) or real(*args, **more))
    with api.Device(str(b / "films/film"), api.READ, share=1), api.Device(str(kept(tmp_path / "d", a) / "films/film"), api.READ, share=1):
        for result in (s.run(), store.run([str(a)])[1]):
            assert [why for _, why in result.problems] == ["another program is using this file"]
    assert not copied
    assert s.run().copied == store.run([str(a)])[1].copied == 1


@on_windows
def test_only_real_changes_wake_a_mirror(tmp_path):
    """Windows also tells that a folder changed when StowLock makes its own temporary files in it."""
    from stowlock.windows.watch import Watcher
    put_in(tmp_path / "w", {"sub/below/file": "1"})
    time.sleep(0.3)
    watcher, folder = Watcher(str(tmp_path / "w")), tmp_path / "w/sub/below"

    def woken():
        time.sleep(0.3)
        return watcher.changed()
    try:
        woken()
        for _ in range(3):
            (folder / ".stowlock-tmp-1").write_text("half")
            (folder / ".stowlock-tmp-1").unlink()
            assert not woken()
        for change in (lambda: (folder / "file").write_text("22"), lambda: (folder / "new").write_text(""), (folder / "new").unlink,
                       lambda: (folder / "file").rename(folder / "other"), (folder / "empty").mkdir, (folder / "empty").rmdir,
                       lambda: folder.rename(tmp_path / "w/sub/renamed"), lambda: shutil.rmtree(tmp_path / "w/sub/renamed")):
            change()
            assert woken(), change
            assert not woken()
    finally:
        watcher.close()


@on_windows
@pytest.mark.parametrize("share", (0, 1), ids=("closed to others", "readable"))
@pytest.mark.parametrize("held", ("newer", "older"))
def test_a_conflict_is_kept_once_while_a_program_holds_the_file(pair, held, share):
    """Each new try made one more copy, and the background program tries again after every change."""
    from stowlock.windows import api
    a, b, s, _ = pair
    put_in(a, {"both.txt": "1"})
    s.run()
    for root, text, moment in ((a, "here", 2_000_000_000), (b, "there!", 1_900_000_000)):
        put_in(root, {"both.txt": text})
        os.utime(root / "both.txt", (moment, moment))
    with api.Device(str((a if held == "newer" else b) / "both.txt"), api.READ, share=share):
        for _ in range(4):
            s.run()
        for root in (a, b):
            assert len(fsops.scan(str(root), (sync.MARKER,)).files) <= 2, os.listdir(root)
    for _ in range(2):
        assert not s.run().problems
    assert every_file(a) == every_file(b) and len(every_file(a)) == 2
    assert every_file(a).pop("both.txt") == "here" and "there!" in every_file(a).values()


@pytest.mark.parametrize("letter", ("x", "ছ", "😀"))
def test_a_second_copy_of_a_very_long_name(tmp_path, pair, letter):
    """A name can have 255 letters on Windows and 255 bytes on Ubuntu, and StowLock makes some longer."""
    a, b, s, _ = pair
    room = 251 if os.name == "nt" and letter != "😀" else 251 // len(letter.encode())
    name = letter * (room // (2 if os.name == "nt" and letter == "😀" else 1)) + ".txt"
    put_in(a, {name: "1"})
    s.run()
    put_in(a, {name: "here"})
    put_in(b, {name: "there!"})
    result = s.run()
    assert not result.problems and len(result.conflicts) == 1 and result.conflicts[0].endswith(").txt")
    assert every_file(a) == every_file(b) and sorted(every_file(a).values()) == ["here", "there!"]
    store = BackupSet(str(tmp_path / "d"))
    store.run([str(a)])
    put_in(a, {name: "another one"})
    _, result = store.restore()
    assert not result.problems and len(result.conflicts) == 1
    assert sorted(every_file(a).values()) == ["another one", "here", "there!"]


@on_windows
def test_excluding_names_ignores_case(tmp_path):
    src, store = tmp_path / "s", BackupSet(str(tmp_path / "d"))
    put_in(src, {"Film.ISO": "1", "film2.iso": "2", "Cache/x": "3", "$Recycle.Bin/y": "4", "DESKTOP.INI": "5", "kept": "6"})
    assert store.run([str(src)], (*fsops.DEFAULT_EXCLUDES, "*.iso", "cache"))[1].copied == 1
    assert every_file(kept(tmp_path / "d", src)) == {"kept": "6"}


def test_patterns_mean_what_they_did():
    """All of them are looked for at once, which is ten times faster."""
    for pattern, yes, no in (("*.iso", "a/b.iso", "a/b.iso.txt"), ("a/*", "a/b/c", "b/a/c"), ("cache", "x/cache", "x/caches"),
                             ("[ab]?", "x/a1", "x/c1"), ("x|y", "x|y", "x"), ("[", "q/[", "q"), ("(a", "(a", "a"),
                             ("new\nline", "new\nline", "new"), ("a*b*c", "x/aabbc", "x/aabb"), ("?*d*e", "x/1de", "de")):
        assert fsops.excluded(yes, ["other", pattern]) and not fsops.excluded(no, ["other", pattern]), pattern
    assert not fsops.excluded("anything", []) and not fsops.excluded("anything", [""])
    assert fsops.excluded("a/.stowlock-tmp-1", [])


@on_windows
def test_dates_that_the_drive_cannot_hold(tmp_path, monkeypatch, pair):
    """FAT and exFAT know the years 1980 to 2107. Files out of a ZIP are often dated 1970 or 1601."""
    from stowlock.windows import api
    a, b, s, _ = pair
    real, low, high = api.set_date, 315_532_800, 4_354_819_200

    def set_date(path, changed):
        if not low <= changed / 10**9 < high:
            raise OSError(None, "The parameter is incorrect", path, 87)
        real(path, changed)
    for name, moment in (("zip", 0), ("older", -11_000_000_000), ("future", 7_000_000_000), ("usual", 1_500_000_000)):
        put_in(a, {name: name})
        real(str(a / name), moment * 10**9)
    monkeypatch.setattr(api, "set_date", set_date)
    store = BackupSet(str(tmp_path / "d"))
    for turn in range(2):
        for result in (s.run(), store.run([str(a)])[1]):
            assert not result.problems and result.copied == (0 if turn else 4)
    assert every_file(b) == every_file(a) == every_file(kept(tmp_path / "d", a))
    assert int((b / "usual").stat().st_mtime) == 1_500_000_000


def test_restored_files_get_their_exact_date_back(tmp_path, monkeypatch):
    """FAT and exFAT round it up to two seconds, and FAT moves it with the clock."""
    src, drive, real = tmp_path / "s", tmp_path / "d", fsops.set_date
    put_in(src, {"a": "1", "b": "2", "c": "3", "d": "4"})
    dates = {"a": 1_798_806_508_310_580_400, "b": 1_700_000_001 * 10**9, "c": -5_000_000_000, "d": 1_600_000_000 * 10**9}
    for name, date in dates.items():
        real(str(src / name), date)
    step = 2 * 10**9
    with monkeypatch.context() as patch:
        patch.setattr(fsops, "set_date", lambda path, date: real(path, -(-date // step) * step))
        store = BackupSet(str(drive))
        run, _ = store.run([str(src)])
    assert (kept(drive, src) / "a").stat().st_mtime_ns == 1_798_806_510 * 10**9
    real(str(kept(drive, src) / "b"), (1_700_000_002 + 5 * 3600 + 1800) * 10**9)  # the clock is now in another zone
    real(str(kept(drive, src) / "d"), 1_500_000_000 * 10**9)  # not the copy that the list means

    def restored(**forged):
        list_ = store.manifest(run)
        for name, date in forged.items():
            list_["files"][f"{backup.full_label(str(src))}/{name}"][3] = date
        store._save_manifest(run, list_)
        shutil.rmtree(tmp_path / "out", ignore_errors=True)
        result = store.restore(run, target=str(tmp_path / "out"))[1]
        assert result.copied == 4 and [p[0] for p in result.problems] == ["s/d"]
        return {name: (tmp_path / "out/s" / name).stat().st_mtime_ns for name in dates}
    assert restored() == {**dates, "d": 1_500_000_000 * 10**9}
    for other in (1 << 70, 0, None, 1_700_000_000 * 10**9):  # forged, or of an older version, after a run was cut off
        assert restored(a=other)["a"] == 1_798_806_510 * 10**9


@ubuntu
def test_a_file_too_large_for_fat32_is_not_even_begun(tmp_path, monkeypatch):
    src, store = tmp_path / "s", BackupSet(str(tmp_path / "d"))
    put_in(src, {"a large film": "", "b": "x"})
    os.truncate(src / "a large film", 4 << 30)
    assert not fsops._holds_less(str(tmp_path))
    monkeypatch.setattr(fsops, "_holds_less", lambda folder: True)
    _, result = store.run([str(src)])
    (name, why), = result.problems
    assert name.endswith("a large film") and "4 GB" in why and result.copied == 1


@pytest.mark.parametrize("room, fits", [(3 << 30, True), (50, False)])
def test_a_file_too_large_for_fat32_needs_no_room(tmp_path, monkeypatch, room, fits):
    """It is left out, so it must not stop the other files of a drive that has less free than its size."""
    monkeypatch.setattr(fsops, "_holds_less", lambda folder: True)
    monkeypatch.setattr(shutil, "disk_usage", lambda path: types.SimpleNamespace(free=room))
    src, seen = tmp_path / "s", []
    put_in(src, {"a large film": "", "b": "x" * 100})
    os.truncate(src / "a large film", 4 << 30)
    store, other = BackupSet(str(tmp_path / "d")), tmp_path / "other"
    sync.mark(str(tmp_path), str(other), "abcd1234")
    syncer = sync.Syncer("abcd1234", str(src), str(other), str(tmp_path / "Archive"), str(tmp_path / "base.json"))
    for run in (lambda: store.run([str(src)], meter=seen.append)[1], syncer.run):
        if not fits:
            with pytest.raises(OSError, match="not enough space"):
                run()
            continue
        result = run()
        (name, why), = result.problems
        assert name.endswith("a large film") and "4 GB" in why and result.copied == 1
    seen = [state for state in seen if state["phase"] == "copy"]
    assert all(state["done"] <= state["total"] == 100 for state in seen) and bool(seen) == fits


@on_windows
def test_a_large_file_does_not_stop_a_backup_to_a_fat32_stick(tmp_path, monkeypatch):
    """Windows says that such a drive is full when a file reaches 4 GB, and every backup would end there."""
    from stowlock.windows import api
    src, store = tmp_path / "s", BackupSet(str(tmp_path / "d"))
    put_in(src, {"a large film": "", "b": "x" * 100, "z": ""})
    with api.Device(str(src / "a large film"), api.READ | api.WRITE) as file:
        file.control(0x900C4)  # its empty part takes no room
    os.truncate(src / "a large film", 4 << 30)
    monkeypatch.setattr(api, "file_system", lambda path: "FAT32")
    _, result = store.run([str(src)])
    (name, why), = result.problems
    assert name.endswith("a large film") and "4 GB" in why and result.copied == 2
    monkeypatch.undo()
    assert api.file_system(str(tmp_path)) == "NTFS"


def test_a_changed_time_zone_copies_nothing_again(tmp_path, monkeypatch):
    """Windows keeps local time on FAT32, so all dates there move with summer time and on journeys."""
    src, store = tmp_path / "s", BackupSet(str(tmp_path / "d"))
    put_in(src, {"a": "1", "b": "2", "c": "3"})
    store.run([str(src)])
    for name, hours in (("a", 1), ("b", -5.5), ("c", 1)):
        path = kept(tmp_path / "d", src) / name
        os.utime(path, (path.stat().st_mtime + hours * 3600,) * 2)
    put_in(kept(tmp_path / "d", src), {"c": "?"})  # and this one is damaged
    moment = (src / "c").stat().st_mtime + 3600
    os.utime(kept(tmp_path / "d", src) / "c", (moment, moment))
    _, result = store.run([str(src)])
    assert result.copied == 1 and every_file(kept(tmp_path / "d", src)) == {"a": "1", "b": "2", "c": "3"}
    for name in "abc":  # and back, with nothing to copy this time
        path = kept(tmp_path / "d", src) / name
        os.utime(path, (path.stat().st_mtime - 3600,) * 2)
    assert not store.run([str(src)])[1].changed
    compared = []
    real = fsops.same_content
    monkeypatch.setattr(fsops, "same_content", lambda *paths: compared.append(paths) or real(*paths))
    for _ in range(2):
        assert not store.run([str(src)])[1].changed
    assert not compared, "a large backup would be read from the drive again each time"


# ---------- someone else who may change files in a shared folder ----------

WATCHED = {"open", "os.mkdir", "os.rename", "os.remove", "os.rmdir", "os.scandir", "os.listdir", "os.symlink", "os.utime",
           "os.chmod"}
on_event = []
sys.addaudithook(lambda name, _: on_event and name in WATCHED and on_event[0]())


def test_a_folder_of_ours_that_is_gone_does_not_come_back_by_itself(tmp_path):
    """Such as on a drive that was unplugged. Only what a backup makes in its own folder is new."""
    (tmp_path / "usb/StowLock").mkdir(parents=True)
    place = str(tmp_path / "usb/StowLock/set")
    with fsops.using(str(tmp_path / "usb")):
        for root in (place, os.path.join(place, "current")):
            with pytest.raises(OSError):
                fsops.Folder(root, "home/new", make=True)
        assert not os.listdir(tmp_path / "usb/StowLock")
        os.mkdir(place)
        fsops.Folder(place, "home/new", make=True).close()
    assert (tmp_path / "usb/StowLock/set/home/new").is_dir() and not fsops._ours


def test_a_drive_without_lasting_numbers(tmp_path, monkeypatch):
    """FAT and exFAT give their files new ones each time. By those, a file could be taken for another one."""
    write(tmp_path, "a", "x")
    monkeypatch.setattr(fsops, "_numbered", lambda path: False)
    assert fsops.scan(str(tmp_path)).files["a"].number is None


on_exfat = pytest.mark.skipif("BLIND_DRIVE" not in os.environ, reason="needs a folder on a real exFAT drive and Linux")


def stir(top, chance, text, date):
    """One change by a person who uses names that differ only in upper and lower case."""
    names = sorted(tree(top))
    folder, what = chance.choice(["Ab", "ab", "AB", "x", "x/Ab", "x/ab", "y/z"]), chance.random()
    target = top / folder / chance.choice("fFgh")
    if what < 0.45 or not names:
        write(top, str(target.relative_to(top)), text, date)
    elif what < 0.65:
        (top / chance.choice(names)).unlink()
    elif what < 0.85:
        one = chance.choice(names)
        if not target.exists():
            target.parent.mkdir(parents=True, exist_ok=True)
            (top / one).rename(target)
    else:
        one = (top / chance.choice(names)).parent
        if not (top / folder).exists() and one not in (top / folder).parents and one != top:
            (top / folder).parent.mkdir(parents=True, exist_ok=True)
            one.rename(top / folder)


def take_its_place(folder, other):
    """Put a link to another folder in place of this one, as anyone may who can change files there."""
    try:
        os.rename(folder, folder + "-was")
    except PermissionError:  # Windows, while the folder is in use
        return False
    if os.name == "nt":
        import _winapi
        _winapi.CreateJunction(other, folder)
    else:
        os.symlink(other, folder)
    return True


def give_it_back(folder):
    (os.rmdir if os.name == "nt" else os.unlink)(folder)
    os.rename(folder + "-was", folder)


@on_windows
def test_windows_renames_and_deletes_only_what_is_really_there(tmp_path):
    from stowlock.windows import api
    home, private = system.long(str(tmp_path / "home")), write(tmp_path, "private/a", "PRIVATE")
    for name in "a", "b", "c", "d":
        write(tmp_path, f"home/sub/{name}", name)
    with open(tmp_path / "home/sub/a"), api.Device(home + r"\sub\b", api.READ, share=7):
        with pytest.raises(PermissionError):  # Python's own way of reading does not let go of it
            api.rename(home + r"\sub\a", home + r"\sub\new")
        assert api.delete(home + r"\sub\b") and not os.path.exists(home + r"\sub\b"), "its name goes at once"
    with pytest.raises(FileExistsError):
        api.rename(home + r"\sub\a", home + r"\sub\c")
    assert api.rename(home + r"\sub\a", home + r"\sub" + "\\" + "n" * 200) and api.rename(home + r"\sub", home + r"\Süb ন")
    os.chmod(home + r"\Süb ন\c", stat.S_IREAD)
    with pytest.raises(PermissionError):
        api.delete(home + r"\Süb ন\c")
    fsops.remove(home + r"\Süb ন\c")
    assert sorted(os.listdir(home + r"\Süb ন")) == ["d", "n" * 200]
    with fsops.Folder(home, "Süb ন"), pytest.raises(PermissionError):
        os.rename(home + r"\Süb ন", home + r"\other")
    assert take_its_place(home + r"\Süb ন", str(tmp_path / "private"))
    assert not api.delete(home + r"\Süb ন\a") and not api.rename(home + r"\Süb ন\a", home + r"\a")
    with pytest.raises(fsops.FileProblem):
        fsops.Folder(home, "Süb ন")
    with fsops.Folder(home + r"\Süb ন") as chosen:  # a person may choose such a folder
        assert os.listdir(chosen.path) == ["a"] and api.rename(chosen.at("a"), chosen.at("b"))
        assert api.delete(chosen.at("b")) and not private.exists()


@on_windows
@pytest.mark.parametrize("rel", ["own/sub", "own/sub/new", "own/sub/new/deeper"])
def test_a_link_that_is_only_there_while_windows_opens_a_folder(tmp_path, monkeypatch, rel):
    """It is gone again when the folder is looked at, and could come back right after that."""
    from stowlock.windows import api
    for name in "home/own/sub/a", "private/sub/a":
        write(tmp_path, name, name)
    real, own, swaps = api.Device, str(tmp_path / "home/own"), []

    def device(path, *args, **more):
        if not path.endswith("sub") or swaps:
            return real(path, *args, **more)
        swaps.append(path)
        assert take_its_place(own, str(tmp_path / "private"))
        try:
            return real(path, *args, **more)
        finally:
            give_it_back(own)
    monkeypatch.setattr(api, "Device", device)
    with pytest.raises(fsops.FileProblem):
        fsops.Folder(str(tmp_path / "home"), rel, make=True)
    assert swaps and every_file(tmp_path / "private") == {"sub/a": "private/sub/a"}
    assert folders(tmp_path / "private") == ["sub"]
    with fsops.Folder(str(tmp_path / "home"), rel, make=True) as folder:  # and without it, all is well
        assert os.path.isdir(folder.path) and not (tmp_path / "private/sub/new").exists()


def test_folders_are_closed_again_and_messages_name_the_real_one(tmp_path):
    def free():
        number = os.open(os.devnull, os.O_RDONLY)
        os.close(number)
        return number
    for n in range(40):
        write(tmp_path, f"pc/{n % 7}/{n}", f"text {n}")
    store, before = BackupSet(str(tmp_path / "set")), free()
    for _ in range(3):
        store.run([str(tmp_path / "pc")], keep=1)
        write(tmp_path, "pc/1/1", str(time.time())), (tmp_path / "pc/3/3").unlink(missing_ok=True)
        store.restore(target=str(tmp_path / "out"))
        importer.run(str(tmp_path / "pc"), str(tmp_path / "photos"))
        with pytest.raises(fsops.FileProblem):
            fsops.put((str(tmp_path / "pc"), "gone/x"), str(tmp_path), "new/x")
        with pytest.raises(fsops.FileProblem):
            fsops.Folder(str(tmp_path / "pc"), "1/1/x", make=True)
        with pytest.raises(FileNotFoundError):
            fsops.Folder(str(tmp_path / "pc"), "1/gone")
        with pytest.raises(FileNotFoundError) as error, fsops.Folder(str(tmp_path), "pc/1") as folder:
            os.rmdir(folder.at("none"))
        assert fsops.tell(error.value).endswith(f": {tmp_path / 'pc' / '1' / 'none'}")
    assert free() == before


KEPT = "usb/StowLock/set/current/FULL/sub"  # FULL stands for the whole path of the folder
# StowLock's own folders on the drive, from the top
TOP, SET = "usb/StowLock", "usb/StowLock/set"
OWN = [TOP, SET, SET + "/current", SET + "/versions", SET + "/.manifests"]
PLACES = {"backup": ["pc/shared/sub", KEPT, *OWN], "restore": ["pc/shared/sub", KEPT, *OWN],
          "rename": ["pc/shared/new", KEPT, KEPT[:-3] + "new", *OWN], "damage": ["pc/shared/sub", KEPT, *OWN],
          "move": [SET + "/current/shared/sub", KEPT, SET + "/manifests", *OWN], "prune": [KEPT, *OWN],
          "sync": ["pc/shared/sub", TOP + "/s/sub", TOP, TOP + "/s", TOP + "/archive"],
          "import": ["pc/shared/sub", TOP + "/photos/day/sub", TOP, TOP + "/photos", TOP + "/photos/day"],
          "card": [TOP], "mark": [TOP, TOP + "/s"]}


@pytest.mark.parametrize("lasts", [1, 2, 1000])
@pytest.mark.parametrize("job, place", [(job, place) for job in PLACES for place in PLACES[job]])
def test_a_folder_that_turns_into_a_link_at_any_step(tmp_path, monkeypatch, job, place, lasts):
    """Each time, one step later. What the link leads to must neither be read nor changed."""
    private = {"a": "PRIVATE a", "gone": "PRIVATE gone", "other": "PRIVATE other", "Case": "PRIVATE Case"}
    for name, text in private.items():
        write(tmp_path / "private", name, text, 10**9)
    real_rename, real_lstat = fsops.rename, os.lstat
    for name in "fsync", "fdatasync":  # waiting for the disk hundreds of times proves nothing here
        monkeypatch.setattr(os, name, lambda _: None, raising=False)
    no_waiting(monkeypatch)
    # All steps would take half an hour on Windows, so these three take turns there, as they do for the many own folders.
    pace = 9 if os.name == "nt" and place in OWN else 3 if os.name == "nt" or place in OWN else 1
    step, reached = {1: 0, 2: -(pace // 3), 1000: -2 * (pace // 3)}[lasts], True
    while reached:
        step += pace
        here = tmp_path / str(step)
        shared, drive = here / "pc/shared", here / "usb/StowLock"
        folder = str(here / place.replace("FULL", backup.full_label(str(shared))))
        for name in "a", "gone", "same":
            write(shared, f"sub/{name}", f"ours {name}", 10**9 - 5000)
        drive.mkdir(parents=True)
        if job == "sync":
            other, archive = drive / "s", drive / "archive"
            sync.mark(str(here / "usb"), str(other), "job")
            work = sync.Syncer("job", str(shared), str(other), str(archive), str(here / "memory")).run
            work()
            write(other, "sub/a", "theirs a"), write(other, "sub/new", "theirs new"), (other / "sub/gone").unlink()
            write(shared, "sub/other", "ours other"), write(shared, "sub/same", "ours newer")
            (shared / "sub/other").rename(shared / "sub/Other")
        elif job == "import":
            def work():
                importer.run(str(shared), str(drive / "photos"), today="day")
            write(drive, "photos/day/sub/a", "earlier")
        elif job == "card":
            def work():
                config.leave_card(str(here / "usb"))
            with config.edit() as data:
                data["profile"] = {"name": "Me", "email": ""}
            write(drive, "profile.json", '{"name": "Me", "computers": ["Other"]}')
        elif job == "mark":
            def work():
                sync.claim(str(here / "usb"), str(drive / "s"), "0123abcd", False)
            if step % 2:
                (drive / "s").mkdir()
        else:
            store, can = BackupSet(str(drive / "set")), fsops.traits(str(drive))
            monkeypatch.setattr(fsops, "traits", lambda _: dataclasses.replace(can, links=False))  # the list keeps them
            if os.name != "nt":
                (shared / "sub/lead").symlink_to("somewhere")
            store.run([str(shared)])
            (shared / "sub/lead").unlink(missing_ok=True)
            if job == "rename":
                (shared / "sub").rename(shared / "new")
                (shared / "new/a").rename(shared / "new/other")
            elif job == "damage":  # size and date stay, the content does not
                for bad in kept(store.root, shared).glob("sub/a"):
                    date = bad.stat().st_mtime_ns
                    bad.write_text("ours A")
                    fsops.set_date(str(bad), date)
                (drive / "set/.manifests/checked.json").write_text('{"after": "", "when": 0}')
            elif job == "move":
                as_before(store, [str(shared)])
            elif job == "prune":
                for more in range(3):
                    write(shared, "sub/a", f"ours {more}"), store.run([str(shared)])
            if job not in ("rename", "damage"):
                write(shared, "sub/a", "ours newer"), write(shared, "sub/other", "ours other"), (shared / "sub/gone").unlink()

            def work():
                store.restore() if job == "restore" else store.run([str(shared)], keep=2 if job == "prune" else 0)
        count, state = 0, "before"

        def event():
            nonlocal count, state
            count += 1
            hook, on_event[:] = on_event[:], []  # what happens here is not part of it
            if state == "before" and count >= step:
                state = "link" if take_its_place(folder, str(tmp_path / "private")) else state
            elif state == "link" and count >= step + lasts:
                give_it_back(folder)
                state = "after"
            on_event[:] = hook

        def counted(action):
            def call(*args, **more):
                if on_event:
                    on_event[0]()
                return action(*args, **more)
            return call
        monkeypatch.setattr(fsops, "rename", counted(real_rename))
        monkeypatch.setattr(os, "lstat", counted(real_lstat))
        on_event[:] = [event]
        try:
            with fsops.using(str(here / "usb")):
                work()
        except (OSError, ValueError, fsops.FileProblem, sync.TooManyDeletions):
            pass  # it may give up, as long as it did no harm
        finally:
            on_event.clear()
            monkeypatch.setattr(fsops, "rename", real_rename)
            monkeypatch.setattr(os, "lstat", real_lstat)
        reached = count >= step
        assert sorted(os.listdir(tmp_path / "private")) == sorted(private), step
        assert {name: (tmp_path / "private" / name).read_text() for name in private} == private, step
        for above, folders, names in os.walk(here):
            if os.name == "nt":  # it would go through the link
                folders[:] = [name for name in folders if not os.path.isjunction(os.path.join(above, name))]
            for name in names:
                path = pathlib.Path(above, name)
                assert path.is_symlink() or b"PRIVATE" not in path.read_bytes(), (step, path)
        shutil.rmtree(here)
    assert step > (4 if job in ("card", "mark") else 50)



@pytest.fixture
def blind_store(tmp_path, monkeypatch):
    """A backup on a drive that ignores upper and lower case. On Ubuntu it only says so."""
    real = fsops.traits
    monkeypatch.setattr(fsops, "traits", lambda root: dataclasses.replace(real(root), case_blind=True))
    return BackupSet(str(tmp_path / "drive"))


def folders(root):
    return sorted(p.relative_to(root).as_posix() for p in root.rglob("*") if p.is_dir())


def back(store, tmp_path, run=None):
    """All files of a version, restored to an empty folder."""
    target = tmp_path / f"back {len(list(tmp_path.glob('back *')))}"
    assert not store.restore(run, target=str(target))[1].problems
    return tree(target)


@ubuntu
def test_folders_that_differ_only_in_case_share_one_on_the_drive(tmp_path, blind_store):
    src, files = tmp_path / "Docs", {"Others/a": "1", "Others/Sub/b": "2", "others/c": "3", "others/sub/d": "4", "x/TI/e": "5",
                                     "x/ti/f:1": "6"}
    put_in(src, files)
    run, result = blind_store.run([str(src)])
    assert result.copied == 6 and not result.problems
    found = folders(kept(tmp_path / "drive", src))
    assert len(found) == len({fsops.fold(name) for name in found}) == 4, "such a drive has room for only one of them"
    assert back(blind_store, tmp_path) == {f"Docs/{rel}": text for rel, text in files.items()}
    assert blind_store.run([str(src)])[0] == run and not blind_store.result.changed
    (src / "Others/a").write_text("new")
    (src / "others/c").unlink()
    second, result = blind_store.run([str(src)])
    assert (result.copied, result.removed) == (1, 1) and not result.problems
    del files["others/c"]
    assert back(blind_store, tmp_path) == {f"Docs/{rel}": text for rel, text in {**files, "Others/a": "new"}.items()}
    assert back(blind_store, tmp_path, run)["Docs/others/c"] == "3"


@ubuntu
def test_a_backup_of_an_older_version_goes_on_without_copying_again(tmp_path, blind_store):
    """Until 0.8.0, the list had the names of the computer, whatever the drive had made of them."""
    src = tmp_path / "Docs"
    put_in(src, {"Others/a": "1", "others/b": "2", "others/c": "3"})
    run, _ = blind_store.run([str(src)])
    there, list_, top = kept(tmp_path / "drive", src), blind_store.manifest(run), backup.full_label(str(src))
    one, = os.listdir(there)
    if one != "others":
        os.rename(there / one, there / "others")
    list_["files"] = {list_["names"].get(rel, rel): item for rel, item in list_["files"].items()}
    list_["names"] = {}
    assert set(list_["files"]) == {f"{top}/Others/a", f"{top}/others/b", f"{top}/others/c"}
    blind_store._save_manifest(run, list_)
    second, result = blind_store.run([str(src)])
    assert not result.changed and not result.problems and not (tmp_path / "drive/versions" / second).exists()
    assert back(blind_store, tmp_path) == {"Docs/Others/a": "1", "Docs/others/b": "2", "Docs/others/c": "3"}
    assert blind_store.run([str(src)])[0] == second


def test_new_upper_and_lower_case_copies_nothing_again(tmp_path, blind_store):
    src = tmp_path / "Docs"
    put_in(src, {"Photos/Old/a.jpg": "1", "Photos/b.jpg": "2", "Letter.txt": "3"})
    first, _ = blind_store.run([str(src)])
    os.rename(src / "Photos", src / "photos")
    os.rename(src / "Letter.txt", src / "LETTER.txt")
    second, result = blind_store.run([str(src)])
    assert second != first and not result.changed and not result.problems
    assert set(back(blind_store, tmp_path)) == {"Docs/photos/Old/a.jpg", "Docs/photos/b.jpg", "Docs/LETTER.txt"}
    assert set(back(blind_store, tmp_path, first)) == {"Docs/Photos/Old/a.jpg", "Docs/Photos/b.jpg", "Docs/Letter.txt"}
    assert blind_store.run([str(src)])[0] == second
    os.rename(src / "photos", src / "Photos")
    os.rename(src / "LETTER.txt", src / "Letter.txt")
    third, result = blind_store.run([str(src)])
    assert third != second and not result.changed
    assert set(back(blind_store, tmp_path)) == {"Docs/Photos/Old/a.jpg", "Docs/Photos/b.jpg", "Docs/Letter.txt"}


@ubuntu
def test_a_folder_that_cannot_be_read_keeps_its_copies_in_a_shared_folder(tmp_path, blind_store, monkeypatch):
    src = tmp_path / "Docs"
    put_in(src, {"Others/Private/a": "1", "Others/z": "2", "others/b": "3", "others/private too": "4"})
    blind_store.run([str(src)])
    real = fsops.scan

    def scan(root, *args):
        found = real(root, *args)
        if root == str(src):
            del found.files["Others/Private/a"]
            found.unreadable["Others/Private"] = "permission denied"
        return found
    monkeypatch.setattr(fsops, "scan", scan)
    (src / "others/b").unlink()
    _, result = blind_store.run([str(src)])
    assert (result.copied, result.removed, len(result.problems)) == (0, 1, 1)
    assert back(blind_store, tmp_path) == {"Docs/Others/Private/a": "1", "Docs/Others/z": "2", "Docs/others/private too": "4"}
