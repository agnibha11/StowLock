"""Backups that follow renamed folders, find damaged copies and spread their versions."""
import contextlib
import gzip
import json
import os
import pathlib
import random
import shutil
from datetime import datetime, timedelta, timezone

import pytest

from stowlock import backup, fsops, moves, system
from stowlock.backup import BackupSet, full_label, moment
from test_files import as_before, kept, lead_away, on_exfat, put_in, stir, tree, ubuntu, write

START = datetime(2027, 1, 1, tzinfo=timezone.utc)


@pytest.fixture
def made(tmp_path):
    """Everything that is copied to the drive, as the names of its files."""
    (tmp_path / "usb").mkdir()
    return tmp_path / "pc", BackupSet(str(tmp_path / "usb/set"))


def comes_back(store, run, out, name):
    assert not store.restore(run, target=str(out))[1].problems
    found = tree(out / name) if (out / name).exists() else {}
    shutil.rmtree(out, ignore_errors=True)
    return found


def never_copied(monkeypatch):
    monkeypatch.setattr(fsops, "_write_from", lambda *_: pytest.fail("this was copied again"))


PHOTOS = {"Photos/Trip/a.jpg": "sea", "Photos/Trip/b.jpg": "hills", "Photos/c.jpg": "home", "notes/n.txt": "note"}


@pytest.mark.parametrize("old, new", [
    ("Photos", "Pictures"), ("Photos/Trip", "Photos/Journey"), ("Photos/Trip", "Trip"), ("Photos/Trip", "notes/2026/Trip"),
    ("Photos/Trip/a.jpg", "Photos/Trip/sea.jpg"), ("Photos/c.jpg", "c.jpg"), ("notes", "Photos/notes"), ("Photos", "new/er/Photos")])
def test_what_was_renamed_is_renamed_on_the_drive(tmp_path, made, monkeypatch, old, new):
    src, store = made
    put_in(src, PHOTOS)
    first, _ = store.run([str(src)])
    (src / new).parent.mkdir(parents=True, exist_ok=True)
    os.rename(src / old, src / new)
    with monkeypatch.context() as patch:
        never_copied(patch)
        second, result = store.run([str(src)])
    assert not result.problems and result.copied == result.removed == 0 and result.moved and second != first
    assert tree(kept(store.root, src)) == tree(src)
    assert not list(pathlib.Path(store.versions).iterdir()), "nothing is stored twice"
    assert comes_back(store, second, tmp_path / "out", "pc") == tree(src)
    assert comes_back(store, first, tmp_path / "out", "pc") == PHOTOS
    assert store.run([str(src)])[0] == second and not store.result.changed


def test_a_whole_folder_takes_one_step(made, monkeypatch):
    src, store = made
    put_in(src, {f"Old/{n % 5}/{n}": f"text {n}" for n in range(200)})
    store.run([str(src)])
    os.rename(src / "Old", src / "New")
    steps, real = [], moves.move
    monkeypatch.setattr(moves, "move", lambda *args: (steps.append(args), real(*args)))
    for name in "content_sum", "same_content":
        monkeypatch.setattr(fsops, name, lambda *_: pytest.fail("a film would take minutes to read"))
    _, result = store.run([str(src)])
    assert len(steps) == 1 and result.moved == 200 and not result.copied


def test_a_renamed_folder_with_other_changes(tmp_path, made):
    src, store = made
    put_in(src, PHOTOS)
    first, _ = store.run([str(src)])
    before = tree(src)
    os.rename(src / "Photos", src / "Pictures")
    write(src, "Pictures/c.jpg", "garden", 2_000_000_000)
    (src / "Pictures/Trip/a.jpg").unlink()
    write(src, "Pictures/new.jpg", "new")
    write(src, "Photos/Trip/a.jpg", "another one in a new folder with the old name")
    second, result = store.run([str(src)])
    assert not result.problems and result.moved == 1 and tree(kept(store.root, src)) == tree(src)
    middle = tree(src)
    (src / "Pictures/Trip/b.jpg").unlink()
    os.rename(src / "Pictures", src / "Photos/Pictures")
    third, _ = store.run([str(src)])
    for run, files in ((first, before), (second, middle), (third, tree(src))):
        assert comes_back(store, run, tmp_path / "out", "pc") == files


def test_same_size_and_date_is_not_enough(tmp_path, made):
    """Files out of one archive often share both."""
    src, store = made
    put_in(src, {"a/one": "1111", "a/two": "2222", "keep": "x"})
    store.run([str(src)])
    shutil.rmtree(src / "a")
    put_in(src, {"b/three": "3333", "b/one": "2222"})  # all have the same date
    _, result = store.run([str(src)])
    assert not result.problems and tree(kept(store.root, src)) == tree(src) == {"b/three": "3333", "b/one": "2222", "keep": "x"}


@ubuntu
def test_a_file_that_was_edited_and_renamed_with_its_old_date(tmp_path, made):
    src, store = made
    put_in(src, {"a": "1111"})
    store.run([str(src)])
    date = (src / "a").stat().st_mtime_ns
    with open(src / "a", "r+") as file:
        file.write("2222")
    os.utime(src / "a", ns=(date, date))
    os.rename(src / "a", src / "b")
    store.run([str(src)])
    assert tree(kept(store.root, src)) == {"b": "2222"}


def test_a_copy_is_no_rename(made):
    src, store = made
    put_in(src, {"a": "1111"})
    store.run([str(src)])
    shutil.copy2(src / "a", src / "b")
    _, result = store.run([str(src)])
    assert (result.copied, result.moved) == (1, 0) and tree(kept(store.root, src)) == {"a": "1111", "b": "1111"}


def test_a_moved_folder_on_another_disk_is_recognised_by_its_content(made, monkeypatch):
    """A copy with the old dates has other file numbers."""
    src, store = made
    put_in(src, PHOTOS)
    store.run([str(src)])
    shutil.copytree(src / "Photos", src / "Copy")
    shutil.rmtree(src / "Photos")
    never_copied(monkeypatch)
    _, result = store.run([str(src)])
    assert not result.problems and result.moved == 3 and tree(kept(store.root, src)) == tree(src)


def test_a_folder_moved_to_another_source(made, monkeypatch):
    src, store = made
    put_in(src, {"one/Trip/a": "1", "one/x": "2", "two/y": "3"})
    sources = [str(src / "one"), str(src / "two")]
    first, _ = store.run(sources)
    os.rename(src / "one/Trip", src / "two/Trip")
    never_copied(monkeypatch)
    second, result = store.run(sources)
    assert not result.problems and result.moved == 1
    assert list(store.contents(first)[0]) == ["one/Trip/a", "one/x", "two/y"]
    assert list(store.contents(second)[0]) == ["one/x", "two/Trip/a", "two/y"]


def test_an_unreadable_folder_is_not_taken_for_a_renamed_one(made, monkeypatch):
    src, store = made
    put_in(src, {"Photos/a": "1", "x": "2"})
    store.run([str(src)])
    shutil.copytree(src / "Photos", src / "Other")
    real = fsops.scan

    def scan(root, *args):
        found = real(root, *args)
        if "Photos/a" in found.files and root == system.long(str(src)):
            del found.files["Photos/a"]
            found.unreadable["Photos"] = "permission denied"
        return found
    monkeypatch.setattr(fsops, "scan", scan)
    _, result = store.run([str(src)])
    assert result.moved == 0 and result.copied == 1 and set(tree(kept(store.root, src))) == {"Photos/a", "Other/a", "x"}


def test_a_drive_that_ignores_case(tmp_path, made, monkeypatch):
    src, store = made
    real = fsops.traits
    monkeypatch.setattr(fsops, "traits", lambda root: fsops.replace(real(root), case_blind=True))
    put_in(src, {"Photos/Trip/a": "1", "Photos/b": "2"})
    first, _ = store.run([str(src)])
    os.rename(src / "Photos", src / "PICTURES")
    os.rename(src / "PICTURES/Trip", src / "PICTURES/trip")
    with monkeypatch.context() as patch:
        never_copied(patch)
        second, result = store.run([str(src)])
    assert not result.problems and not result.copied
    assert comes_back(store, second, tmp_path / "out", "pc") == {"PICTURES/trip/a": "1", "PICTURES/b": "2"}
    assert comes_back(store, first, tmp_path / "out", "pc") == {"Photos/Trip/a": "1", "Photos/b": "2"}


def test_what_a_file_was_called_on_a_drive_that_ignores_case():
    for blind in (True, False):
        renames = moves.Renames({"Photos": "Pictures"}, {"notes/A.txt": "b.txt"}, blind)
        assert renames.now("Photos/x") == "Pictures/x" and renames.now("notes/A.txt") == "b.txt"
        assert renames.now("photos/x") == ("Pictures/x" if blind else "photos/x")
        assert renames.now("Notes/a.txt") == ("b.txt" if blind else "Notes/a.txt")


@on_exfat
@pytest.mark.parametrize("seed", range(int(os.environ.get("SEEDS", 20))))
def test_random_names_on_a_drive_that_ignores_the_case(tmp_path, seed):
    """Every version comes back with the names of then, apart from files that the drive cannot have both."""
    chance, date, keep = random.Random(seed), 10**9, random.Random(seed).choice([0, 3])
    usb = pathlib.Path(os.environ["BLIND_DRIVE"], f"backup{seed}")
    shutil.rmtree(usb, ignore_errors=True), usb.mkdir()
    src, store, versions = tmp_path / "pc", BackupSet(str(usb / "StowLock/set")), {}
    src.mkdir(), (usb / "StowLock").mkdir()
    for turn in range(10):
        for _ in range(chance.randrange(1, 5)):
            date += 4
            stir(src, chance, f"{seed} {date}", date)
        with fsops.using(str(usb)):
            run, result = store.run([str(src)], keep=keep)
        there, left = tree(src), {os.path.relpath(path, src) for path, _ in result.problems}
        folded = [fsops.fold(name) for name in there]
        assert all(folded.count(fsops.fold(name)) > 1 for name in left), (turn, result)
        assert len(there) - len(left) == len(set(folded)), (turn, result)
        versions[run] = {name: text for name, text in there.items() if name not in left}
        assert not keep or len(store.runs()) <= keep
        for number, one in enumerate(store.runs()):
            assert not store.restore(one, target=str(tmp_path / f"out{number}"))[1].problems
            assert tree(tmp_path / f"out{number}/pc") == versions[one], (turn, one, run)
            shutil.rmtree(tmp_path / f"out{number}", ignore_errors=True)  # not there for a version without files
        with fsops.using(str(usb)):
            assert not store.run([str(src)], keep=keep)[1].changed, turn
    shutil.rmtree(usb)


# ---------- backups from before 0.8.1 ----------

def test_an_earlier_backup_gets_the_full_path(tmp_path, made, monkeypatch):
    src, store = made
    sources = [str(src)]
    put_in(src, PHOTOS)
    truth = {store.run(sources)[0]: tree(src)}
    write(src, "notes/n.txt", "edited", 2_000_000_000)
    truth[store.run(sources)[0]] = tree(src)
    as_before(store, sources)
    assert sorted(os.listdir(store.root)) == ["current", "manifests", "versions"]
    assert tree(pathlib.Path(store.current) / "pc") == tree(src)
    for run, files in truth.items():
        assert comes_back(store, run, tmp_path / "out", "pc") == files
    with monkeypatch.context() as patch:
        never_copied(patch)
        run, result = store.run(sources)
    assert not result.changed and not result.problems
    truth[run] = tree(src)
    assert sorted(os.listdir(store.root)) == [".manifests", "current", "versions"]
    assert tree(kept(store.root, src)) == tree(src) and not (pathlib.Path(store.current) / "pc").exists()
    write(src, "notes/n.txt", "again", 2_100_000_000)
    os.rename(src / "Photos", src / "Pictures")
    truth[store.run(sources)[0]] = tree(src)
    assert len(store.runs()) == 4
    for run, files in truth.items():
        assert comes_back(store, run, tmp_path / "out", "pc") == files, run


def test_an_earlier_backup_whose_names_are_in_the_way(tmp_path, made):
    """A source called like the first folder of its own path."""
    src, store = made
    top = full_label(str(src)).split("/")[0]
    put_in(src / top, {"a": "1"})
    first, _ = store.run([str(src / top)])
    as_before(store, [str(src / top)])
    second, result = store.run([str(src / top)])
    assert second == first and not result.changed and not result.problems
    assert tree(pathlib.Path(store.current)) == {f"{top}/a": "1"}
    write(src / top, "b", "2")
    assert comes_back(store, store.run([str(src / top)])[0], tmp_path / "out", top) == {"a": "1", "b": "2"}


def test_an_earlier_backup_with_an_unreadable_folder(tmp_path, made):
    src, store = made
    sources = [str(src / "one"), str(src / "two")]
    put_in(src, {"one/a": "1", "two/b": "2"})
    store.run(sources)
    as_before(store, sources)
    os.rename(src / "two", src / "away")
    run, result = store.run(sources)
    assert len(result.problems) == 1 and not result.removed
    assert tree(kept(store.root, src / "two")) == {"b": "2"}
    assert list(store.contents(run)[0]) == ["one/a", "two/b"]
    os.rename(src / "away", src / "two")
    assert not store.run(sources)[1].changed


# ---------- cut off in the middle ----------

class PowerCut(BaseException):
    pass


@pytest.mark.parametrize("old", [False, True])
def test_a_power_cut_at_every_step_of_a_rename(tmp_path, monkeypatch, old):
    """Whatever step is the last one, every version comes back, and the next run copies nothing again."""
    step = 0
    while True:
        step += 1
        here = tmp_path / str(step)
        src, usb = here / "pc", here / "usb"
        usb.mkdir(parents=True)
        store, sources = BackupSet(str(usb / "set")), [str(src)]
        put_in(src, PHOTOS)
        truth = {store.run(sources)[0]: tree(src)}
        if old:
            as_before(store, sources)
        os.rename(src / "Photos", src / "Pictures")
        os.rename(src / "notes/n.txt", src / "n.txt")
        left = [step]

        def counted(real):
            def call(*args):
                left[0] -= 1
                if not left[0]:
                    raise PowerCut
                return real(*args)
            return call
        with monkeypatch.context() as patch:
            for name in "save", "rename":
                patch.setattr(fsops, name, counted(getattr(fsops, name)))
            try:
                store.run(sources)
                finished = True
            except PowerCut:
                finished = False
        for run, files in truth.items():
            assert comes_back(BackupSet(store.root), run, here / "out", "pc") == files, step
        store = BackupSet(store.root)
        with monkeypatch.context() as patch:
            never_copied(patch)
            if not old:
                patch.setattr(fsops, "same_content", lambda *_: pytest.fail("the list knows these files"))
            run, result = store.run(sources)
        assert not result.problems and tree(kept(store.root, src)) == tree(src), step
        truth[run] = tree(src)
        for run, files in truth.items():
            assert comes_back(store, run, here / "out", "pc") == files, step
        shutil.rmtree(here)
        if finished:
            break
    assert step > 4


@ubuntu
@pytest.mark.parametrize("seed", range(int(os.environ.get("SEEDS", 12))))
def test_every_version_comes_back_after_anything(tmp_path, monkeypatch, seed):
    """Files and folders are changed at random and runs cut off at random, and each kept version has to be right."""
    dice = random.Random(seed)
    for name in "fsync", "fdatasync":
        monkeypatch.setattr(os, name, lambda _: None)
    if seed % 3 == 1:
        real = fsops.traits
        monkeypatch.setattr(fsops, "traits", lambda root: fsops.Traits(False, True, False, real(root).modes))
    src, store, truth, now, clock = tmp_path / "pc", BackupSet(str(tmp_path / "usb/set")), {}, START, 10**9
    (tmp_path / "usb").mkdir()
    names = ["a", "b", "c", "d?", "e"]
    src.mkdir()

    def places(folders):
        return [src] * folders + [p for p in src.rglob("*") if p.is_dir() == folders and not p.is_symlink()]

    def change():
        nonlocal clock
        what, clock = dice.random(), clock + 10**7
        files, folders = places(False), places(True)
        target = dice.choice(folders) / dice.choice(names)
        if what < .45 or not files:
            if not target.is_dir():
                target.write_text("x" * dice.randrange(4))
                os.utime(target, ns=(clock, clock if what < .3 else 10**18))
        elif what < .55:
            target.mkdir(exist_ok=True) if not target.exists() else None
        elif what < .7:
            dice.choice(files).unlink()
        elif what < .75 and len(folders) > 1:
            shutil.rmtree(dice.choice(folders[1:]))
        else:
            old = dice.choice(files if what < .83 or len(folders) < 2 else folders[1:])
            if not target.exists() and not str(target).startswith(str(old)):
                os.rename(old, target)
    for turn in range(60):
        for _ in range(dice.choice((0, 1, 2, 9))):
            change()
        now += timedelta(minutes=dice.choice((1, 10, 600, 60 * 24 * 9)))
        cut = dice.randrange(60) if dice.random() < .3 else 10**9

        def counted(real):
            def call(*args):
                nonlocal cut
                cut -= 1
                if cut == 0:
                    raise PowerCut
                return real(*args)
            return call
        with monkeypatch.context() as patch:
            for name in "save", "rename", "remove":
                patch.setattr(fsops, name, counted(getattr(fsops, name)))
            with contextlib.suppress(PowerCut):
                run, result = store.run([str(src)], keep=5, now=now)
                assert not result.problems, (turn, result.problems)
                if run not in truth:
                    truth[run] = tree(src)
                assert truth[run] == tree(src), turn
                assert len(store.runs()) <= 5
        if cut > 0 or turn % 4 == 0:
            for run in store.runs():
                if run in truth:
                    assert comes_back(store, run, tmp_path / "out", "pc") == truth[run], (turn, run)
    store.run([str(src)], keep=1, now=now + timedelta(days=1))
    assert not os.listdir(store.versions) and len(store.runs()) == 1, "nothing is left over"
    assert [n for n in os.listdir(store.manifests) if n != "checked.json"] == [store.runs()[0] + ".json.gz"]


# ---------- versions ----------

def test_versions_are_spread_over_time(made):
    """15 versions of a backup every 10 minutes would otherwise cover two and a half hours."""
    runs, now = [], START
    for _ in range(144 * 500):
        now += timedelta(minutes=10)
        runs.append(now.strftime(backup.STAMP))
        if len(runs) > 15:
            runs.remove(backup.spare(runs))
    ages = [moment(runs[-1]) - moment(run) for run in reversed(runs)]
    assert ages[1] == timedelta(minutes=10) and ages[3] <= timedelta(hours=1)
    assert timedelta(days=90) < ages[-1] <= timedelta(days=366)
    assert all(later <= 5 * sooner for sooner, later in zip(ages[1:], ages[2:])), "no large gap"
    assert backup.spare(["2027-01-01T000000Z", "2027-01-02T000000Z"]) == "2027-01-01T000000Z"


def test_the_drive_is_not_filled_by_versions_that_are_gone(tmp_path, made):
    src, store = made
    truth = {}
    for day in range(40):
        write(src, "diary", f"day {day}", 10**9 + day)
        write(src, f"note {day}", "x")
        truth[store.run([str(src)], keep=4, now=START + timedelta(days=day))[0]] = tree(src)
    assert len(store.runs()) == 4
    stored = [p for p in pathlib.Path(store.versions).rglob("*") if p.is_file()]
    assert len(stored) == 3, "one diary for each of the earlier versions"
    for run in store.runs():
        assert comes_back(store, run, tmp_path / "out", "pc") == truth[run]


# ---------- changes and damage that size and date do not show ----------

@ubuntu
def test_a_change_with_the_old_date_is_noticed(tmp_path, made):
    """VeraCrypt sets the old date of a container again, so size and date never change."""
    src, store = made
    put_in(src, {"container": "secret 1", "other": "x"})
    first, _ = store.run([str(src)])
    date = (src / "container").stat().st_mtime_ns
    with open(src / "container", "r+") as file:
        file.write("secret 2")
    os.utime(src / "container", ns=(date, date))
    second, result = store.run([str(src)])
    assert result.copied == 1 and comes_back(store, second, tmp_path / "out", "pc")["container"] == "secret 2"
    assert comes_back(store, first, tmp_path / "out", "pc")["container"] == "secret 1"


@ubuntu
def test_new_permissions_copy_nothing_again(made, monkeypatch):
    src, store = made
    put_in(src, PHOTOS)
    store.run([str(src)])
    for path in src.rglob("*.jpg"):
        path.chmod(0o600)
    never_copied(monkeypatch)
    read, real = [], fsops.content_sum
    monkeypatch.setattr(fsops, "content_sum", lambda path, *args: read.append(path) or real(path, *args))
    assert not store.run([str(src)])[1].changed and len(read) == 3
    assert not store.run([str(src)])[1].changed and len(read) == 3, "they are not read again each time"


def later(monkeypatch, hours=24):
    real = backup.time.time
    monkeypatch.setattr(backup.time, "time", lambda: real() + hours * 3600)


def spoil(path):
    """Other content with the same size and date, as a failing disk returns it."""
    date = path.stat().st_mtime_ns
    data = bytearray(path.read_bytes())
    data[0] ^= 1
    path.write_bytes(data)
    fsops.set_date(str(path), date)


def test_a_damaged_copy_is_replaced(tmp_path, made, monkeypatch):
    src, store = made
    put_in(src, PHOTOS)
    first, _ = store.run([str(src)])
    bad = kept(store.root, src) / "Photos/c.jpg"
    spoil(bad)
    assert not store.run([str(src)])[1].problems, "it was copied a moment ago"
    later(monkeypatch)
    run, result = store.run([str(src)])
    (path, why), = result.problems
    assert pathlib.Path(path).name == "c.jpg" and why == backup.REPLACED and run == first
    assert tree(kept(store.root, src)) == tree(src) and not store._stamps("versions")
    later(monkeypatch)
    assert not store.run([str(src)])[1].problems
    assert comes_back(store, None, tmp_path / "out", "pc") == tree(src)


def test_a_bad_spot_under_a_copy(made, monkeypatch):
    src, store = made
    put_in(src, PHOTOS)
    store.run([str(src)])
    bad, real = str(kept(store.root, src) / "Photos/c.jpg"), fsops.content_sum

    def content_sum(path, *args):
        if path.endswith("c.jpg") and "usb" in path and not done:
            done.append(path)
            raise fsops.FileProblem(fsops.DAMAGED)
        return real(path, *args)
    done = []
    monkeypatch.setattr(fsops, "content_sum", content_sum)
    later(monkeypatch)
    _, result = store.run([str(src)])
    assert [why for _, why in result.problems] == [backup.REPLACED] and os.path.exists(bad)


def test_nothing_is_called_damaged_while_it_is_written(made, monkeypatch):
    """Both files get another content with the same size during the check, as if a program saved them."""
    src, store = made
    put_in(src, {"a": "good"})
    store.run([str(src)])
    later(monkeypatch)
    spoil(kept(store.root, src) / "a")
    real = fsops.content_sum

    def content_sum(path, *args):
        found = real(path, *args)
        if "usb" in path:  # the original also has the other content now, with another date
            write(src, "a", "GOOD", 1_999_999_999)
        return found
    monkeypatch.setattr(fsops, "content_sum", content_sum)
    _, result = store.run([str(src)])
    assert [why for _, why in result.problems] == [backup.DAMAGED] and tree(kept(store.root, src)) != {"a": "GOOD"}


def test_a_damaged_copy_whose_original_changed_without_a_trace(made, monkeypatch):
    src, store = made
    put_in(src, {"a": "good", "b": "fine"})
    store.run([str(src)])
    data = store.manifest(store.runs()[0])
    data["files"][full_label(str(src)) + "/a"][backup.SUM] = "0" * 32
    store._save_manifest(store.runs()[0], data)
    later(monkeypatch)
    _, result = store.run([str(src)])
    assert [why for _, why in result.problems] == [backup.DAMAGED] and tree(kept(store.root, src)) == tree(src)


def test_a_restore_says_what_is_damaged(tmp_path, made):
    src, store = made
    put_in(src, PHOTOS)
    store.run([str(src)])
    spoil(kept(store.root, src) / "Photos/c.jpg")
    _, result = store.restore(target=str(tmp_path / "out"))
    assert result.problems == [["pc/Photos/c.jpg", backup.DAMAGED]] and result.copied == 4


def test_copies_from_before_get_their_checksums(made, monkeypatch):
    src, store = made
    put_in(src, PHOTOS)
    run, _ = store.run([str(src)])
    as_before(store, [str(src)])
    spoil(pathlib.Path(store.current) / "pc/Photos/c.jpg")
    run, result = store.run([str(src)])
    assert not result.problems and not any(item[backup.SUM] for item in store.manifest(run)["files"].values())
    later(monkeypatch)
    again, result = store.run([str(src)])
    assert [why for _, why in result.problems] == [backup.REPLACED] and again == run
    assert all(item[backup.SUM] for item in store.manifest(run)["files"].values())


def test_a_large_file_is_checked_in_several_goes(made, monkeypatch):
    src, store = made
    monkeypatch.setattr(fsops.Sum, "PIECE", 1 << 20)
    (src / "x").mkdir(parents=True)
    (src / "film").write_bytes(os.urandom(5 << 20) + b"end")
    write(src, "z", "last")
    store.run([str(src)])
    monkeypatch.setattr(backup, "CHECKING", 1e-9)
    read = []
    real = fsops.Sum.update
    monkeypatch.setattr(fsops.Sum, "update", lambda self, data: read.append(len(data)) or real(self, data))
    for turn in range(1, 20):
        later(monkeypatch)
        monkeypatch.setattr(backup, "CHECKING", 1.0)
        began = backup.time.monotonic()
        clock = iter([began, began] + [began + 9] * 1000)
        with monkeypatch.context() as patch:
            patch.setattr(backup.time, "monotonic", lambda: next(clock))
            assert not store.run([str(src)])[1].problems
        if json.loads((pathlib.Path(os.path.join(store.manifests, backup.CHECKED))).read_text())["after"].endswith("/film"):
            break
    assert 4 <= turn <= 7 and sum(read) < 7 << 20, (turn, sum(read))


def test_a_sum_in_pieces_is_the_same(tmp_path, monkeypatch):
    monkeypatch.setattr(fsops.Sum, "PIECE", 1000)
    for size in (0, 1, 999, 1000, 1001, 2000, 5432):
        path, data = tmp_path / str(size), os.urandom(size)
        path.write_bytes(data)
        whole = fsops.content_sum(str(path))
        for steps in (1, 7, 1000, 4000):
            found = fsops.Sum()
            for at in range(0, size, steps):
                found.update(data[at:at + steps])
            assert found.hexdigest() == whole
        for known in range(size // 1000 + 1):
            first = fsops.Sum()
            first.update(data[:known * 1000])
            assert fsops.content_sum(str(path), None, False, fsops.Sum(first.pieces)) == whole


def test_a_damaged_copy_is_only_replaced_by_the_same_file(made, monkeypatch):
    """The original is edited after the folders were read. The next run copies it, and until then this is no damage."""
    src, store = made
    put_in(src, {"a": "good", "b": "fine"})
    store.run([str(src)])
    later(monkeypatch)
    spoil(kept(store.root, src) / "a")
    real, place = fsops.content_sum, kept(store.root, src) / "a"
    before = place.read_bytes()

    def content_sum(path, *args):
        if os.path.basename(path) == "a" and "usb" in path:
            write(src, "a", "newer", 2_000_000_000)
        return real(path, *args)
    monkeypatch.setattr(fsops, "content_sum", content_sum)
    _, result = store.run([str(src)])
    assert [why for _, why in result.problems] == [backup.DAMAGED] and place.read_bytes() == before
    monkeypatch.setattr(fsops, "content_sum", real)
    _, result = store.run([str(src)])
    assert result.copied == 1 and place.read_text() == "newer"


def test_a_copy_without_a_checksum_is_not_compared_with_an_edited_file(made, monkeypatch):
    """Without one, a copy counts as damaged if it differs from the original, unless that was edited just now."""
    src, store = made
    put_in(src, {"a": "good"})
    store.run([str(src)])
    as_before(store, [str(src)])
    store.run([str(src)])
    later(monkeypatch)
    real = fsops.content_sum

    def content_sum(path, *args):
        if "usb" in path:
            write(src, "a", "newer", 2_000_000_000)
        return real(path, *args)
    monkeypatch.setattr(fsops, "content_sum", content_sum)
    _, result = store.run([str(src)])
    assert not result.problems and tree(kept(store.root, src)) == {"a": "good"}
    monkeypatch.setattr(fsops, "content_sum", real)
    first = store.runs()[-1]
    second, result = store.run([str(src)])
    assert result.copied == 1 and second != first and tree(kept(store.root, src)) == {"a": "newer"}
    assert "good" in tree(pathlib.Path(store.versions)).values()


# ---------- which renames are made ----------

def plan(pairs, stored, staying=(), blind=False):
    made = moves.plan(pairs, stored, staying, blind)
    return made.folders, made.files


def test_plans():
    assert plan({"new/a": "old/a", "new/b": "old/b"}, ["old/a", "old/b"]) == ({"old": "new"}, {})
    assert plan({"new/a": "old/a"}, ["old/a", "old/b"], ["new/a", "old/b"]) == ({}, {"old/a": "new/a"})
    assert plan({"x/new/a": "old/a"}, ["old/a", "x/new/b"]) == ({}, {"old/a": "x/new/a"}), "the folder is there already"
    assert plan({"old/in/a": "old/a"}, ["old/a"]) == ({}, {"old/a": "old/in/a"}), "not into itself"
    assert plan({"b": "a", "c": "b"}, ["a", "b"]) == ({}, {"b": "c"}), "b is still taken"
    assert plan({"x": "a"}, ["a", "x/inner"]) == ({}, {}), "a folder is there"
    assert plan({"New/a": "old/a"}, ["old/a", "NEW/b"], blind=True) == ({}, {"old/a": "New/a"})
    assert plan({"New/a": "old/a"}, ["old/a", "new/a"], blind=True) == ({}, {})
    assert plan({"OLD/a": "old/a"}, ["old/a"], blind=True) == ({}, {}), "the drive keeps its spelling"


def test_notes_keep_only_paths_below_the_backup():
    data = {"folders": {"../a": "b", "c": "d"}, "files": {"e": "../f", "/g": "h", "i": "j/../k", "l": "m"}}
    made = moves.Renames.read(data)
    assert (made.folders, made.files) == ({"c": "d"}, {"l": "m"})


@pytest.mark.parametrize("bad", ["..", "a/../..", ".", "a/."])
def test_no_folder_is_opened_outside(tmp_path, bad):
    (tmp_path / "in/a").mkdir(parents=True)
    with pytest.raises(fsops.FileProblem, match="not the path"):
        fsops.Folder(str(tmp_path / "in"), bad)
    with pytest.raises(fsops.FileProblem, match="not the path"):
        fsops.Folder(str(tmp_path / "in"), bad, make=True)


@pytest.mark.parametrize("label, source", [("../../private", "/home/x/Docs"), ("pc", "../../../private"), ("..", "/home/x"), ("pc", ".."),
                                           ("/etc", "/home/x/Docs"), ("", "/home/x/Docs"), ("pc", "")])
def test_forged_sources_of_an_earlier_backup(tmp_path, made, label, source):
    """The folders that an earlier backup has on the drive get another name, which the list decides."""
    src, store = made
    put_in(src, {"a": "mine"})
    write(tmp_path, "private/a", "PRIVATE"), write(tmp_path, "usb/private/a", "PRIVATE")
    run, _ = store.run([str(src)])
    as_before(store, [str(src)])
    data = store.manifest(run)
    data["sources"] = {label: source}
    with gzip.open(os.path.join(store.root, "manifests", run + ".json.gz"), "wt") as file:
        json.dump(data, file)
    before = sorted(str(p) for p in tmp_path.rglob("*") if "set" not in p.parts)
    store.run([str(src)])
    assert tree(kept(store.root, src)) == {"a": "mine"}
    assert sorted(str(p) for p in tmp_path.rglob("*") if "set" not in p.parts) == before
    assert (tmp_path / "private/a").read_text() == (tmp_path / "usb/private/a").read_text() == "PRIVATE"


def test_an_earlier_backup_whose_new_place_is_taken(tmp_path, made):
    """Such as by a run of 0.8.0 on a drive that 0.8.1 had changed already."""
    src, store = made
    put_in(src, {"a": "1"})
    first, _ = store.run([str(src)])
    as_before(store, [str(src)])
    write(kept(store.root, src), "other", "x")
    _, result = store.run([str(src)])
    assert not result.problems and tree(pathlib.Path(store.current)) == {"pc/a": "1"}
    assert comes_back(store, first, tmp_path / "out", "pc") == {"a": "1"}


# ---------- a drive that someone else had in their hands ----------

BAD = ["../../private", "/etc", "a/../../x", "", "a//b", ".", "a/\0", *(["C:/x", "a\\..\\..\\x", "a:b"] if os.name == "nt" else [])]


@pytest.mark.parametrize("bad", BAD)
@pytest.mark.parametrize("part", ["folders", "files"])
@pytest.mark.parametrize("finished", [True, False])
def test_a_forged_note_of_renames_leads_nowhere(tmp_path, made, bad, part, finished):
    src, store = made
    put_in(src, {"Photos/a": "mine"})
    write(tmp_path, "private/a", "PRIVATE"), write(tmp_path, "usb/private/a", "PRIVATE")
    run, _ = store.run([str(src)])
    top = full_label(str(src))
    old, new = (f"{top}/Photos", bad) if part == "folders" else (f"{top}/Photos/a", bad)
    for pair in ({old: new}, {new: old}):
        data = {"folders": {}, "files": {}, "blind": False, "finished": finished, part: pair}
        store._pack("2040-01-01T000000Z" + backup.MOVED, data)
        store.restore(run, target=str(tmp_path / "out"))
        assert "PRIVATE" not in tree(tmp_path / "out").values()
        store.run([str(src)], now=START)
        assert tree(kept(store.root, src)) == {"Photos/a": "mine"}
        assert (tmp_path / "private/a").read_text() == (tmp_path / "usb/private/a").read_text() == "PRIVATE"
        shutil.rmtree(tmp_path / "out")


@pytest.mark.parametrize("note", [[], None, {}, {"folders": [], "files": {}}, {"folders": {"a": 5}, "files": {}}, {"folders": {"a": None}, "files": {}},
                                  {"files": {"a": "b"}}, "x", 7])
def test_a_damaged_note_of_renames_stops_nothing(tmp_path, made, note):
    src, store = made
    put_in(src, {"a": "1"})
    store.run([str(src)])
    name = "2030-01-01T000000Z" + backup.MOVED
    path = os.path.join(store.manifests, name)
    store._pack(name, note)
    assert comes_back(store, None, tmp_path / "out", "pc") == {"a": "1"}
    write(src, "b", "2")
    assert not store.run([str(src)])[1].problems
    with open(path, "wb") as file:
        file.write(b"\0" * 99)
    assert comes_back(store, None, tmp_path / "out", "pc") == {"a": "1", "b": "2"}
    assert not store.run([str(src)])[1].problems


def test_a_note_of_renames_through_a_link(tmp_path, made):
    """The note is harmless itself, but a folder on the drive leads to private files."""
    src, store = made
    put_in(src, {"Photos/a": "mine"})
    write(tmp_path, "private/a", "PRIVATE")
    run, _ = store.run([str(src)])
    lead_away(pathlib.Path(store.current) / "away", tmp_path / "private")
    store._note("2040-01-01T000000Z", moves.Renames({f"{full_label(str(src))}/Photos": "away"}))
    _, result = store.restore(run, target=str(tmp_path / "out"))
    assert result.problems and not (tmp_path / "out/pc/Photos/a").exists()


@pytest.mark.parametrize("value", ["x" * 99, 5, "", "../../x"])
def test_forged_checksums_and_numbers_change_no_file(tmp_path, made, monkeypatch, value):
    src, store = made
    put_in(src, PHOTOS)
    run, _ = store.run([str(src)])
    data = store.manifest(run)
    for item in data["files"].values():
        item[backup.SUM] = value
    store._save_manifest(run, data)
    later(monkeypatch)
    store.run([str(src)])
    assert tree(src) == PHOTOS and tree(kept(store.root, src)) == PHOTOS


@pytest.mark.parametrize("text", [b"", b"[]", b"{}", b'{"after": 5, "when": "x"}', b'{"after": "", "when": 1e999}', b'{"after": "", "when": NaN}',
                                  b'{"after": "", "when": 0, "half": {"pieces": 5}}', b'{"after": "", "when": 0, "half": []}',
                                  b'{"after": "", "when": 0, "half": {"name": "x", "of": [], "pieces": [1, {}]}}', b"[" * 9999, b"\xff"])
def test_a_damaged_note_of_what_was_checked_stops_nothing(made, text):
    src, store = made
    put_in(src, PHOTOS)
    store.run([str(src)])
    pathlib.Path(os.path.join(store.manifests, backup.CHECKED)).write_bytes(text)
    _, result = store.run([str(src)])
    assert not result.problems and not result.changed
    assert json.loads(pathlib.Path(os.path.join(store.manifests, backup.CHECKED)).read_text())["when"] > 1e9


def test_a_number_of_a_file_cannot_bring_in_another_one(tmp_path, made):
    """A forged list says that a copy on the drive is a file of this computer, which then would not be backed up."""
    src, store = made
    put_in(src, {"a": "real"})
    run, _ = store.run([str(src)])
    data, top = store.manifest(run), full_label(str(src))
    (pathlib.Path(kept(store.root, src)) / "b").write_text("fake")
    os.utime(kept(store.root, src) / "b", ns=(5, 10**18))
    os.rename(src / "a", src / "c")
    there = fsops.entry(str(src / "c"))
    data["files"] = {top + "/b": [4, 10**18, None, there.mtime_ns, None, there.number, None, None]}
    store._save_manifest(run, data)
    store.run([str(src)])
    assert tree(kept(store.root, src)) == {"c": "real"}
