"""Sync and Mirror that follow renamed folders, and changes that keep the old date."""
import contextlib
import os
import pathlib
import random
import shutil

import pytest

from stowlock import fsops, sync
from stowlock.capitals import Capitals
from test_files import on_exfat, put_in, stir, tree, ubuntu, write

PHOTOS = {"Photos/Trip/a.jpg": "sea", "Photos/Trip/b.jpg": "hills", "Photos/c.jpg": "home", "notes/n.txt": "note"}


class Pair:
    def __init__(self, tmp_path):
        self.sides = self.pc, self.usb = tmp_path / "pc", tmp_path / "usb/s"
        self.archive, self.memory = tmp_path / "usb/archive", tmp_path / "memory"
        self.pc.mkdir(parents=True), (tmp_path / "usb").mkdir()
        sync.mark(str(tmp_path / "usb"), str(self.usb), "job")

    def run(self, **more):
        return sync.Syncer("job", str(self.pc), str(self.usb), str(self.archive), str(self.memory)).run(**more)

    def same(self):
        both = [tree(side) for side in self.sides]
        both[1].pop(sync.MARKER, None)
        assert both[0] == both[1]
        return both[0]

    def archived(self):
        return sorted(tree(self.archive).values()) if self.archive.exists() else []


@pytest.fixture
def pair(tmp_path):
    return Pair(tmp_path)


@pytest.fixture
def filled(pair):
    put_in(pair.pc, PHOTOS)
    assert pair.run().copied == 4
    return pair


def never_copied(patch):
    for name in "_write_from", "_write_temp":
        patch.setattr(fsops, name, lambda *_, **__: pytest.fail("this was copied again"))


@pytest.mark.parametrize("side", [0, 1])
@pytest.mark.parametrize("old, new", [
    ("Photos", "Pictures"), ("Photos/Trip", "Trip"), ("Photos/Trip", "notes/2026/Trip"), ("Photos/Trip/a.jpg", "Photos/Trip/sea.jpg"),
    ("Photos/c.jpg", "c.jpg"), ("notes", "Photos/notes"), ("Photos", "new/er/Photos")])
def test_what_was_renamed_on_one_side_is_renamed_on_the_other(filled, monkeypatch, side, old, new):
    here = filled.sides[side]
    (here / new).parent.mkdir(parents=True, exist_ok=True)
    os.rename(here / old, here / new)
    wanted = {k: v for k, v in tree(here).items() if k != sync.MARKER}
    with monkeypatch.context() as patch:
        never_copied(patch)
        result = filled.run()
    assert result.moved and not result.copied and not result.removed and not result.problems
    assert filled.same() == wanted and not filled.archived()
    for name in "content_sum", "same_content":
        monkeypatch.setattr(fsops, name, lambda *_: pytest.fail("this was read again"))
    assert not filled.run().changed


def test_most_files_in_one_folder_that_is_renamed(pair):
    """It looked as if nearly everything was deleted, and StowLock asked whether that was meant."""
    put_in(pair.pc, {f"Old/{n}": f"text {n}" for n in range(50)})
    pair.run()
    os.rename(pair.pc / "Old", pair.pc / "New")
    assert pair.run().moved == 50 and len(pair.same()) == 50


def test_a_renamed_folder_with_other_changes_on_both_sides(filled):
    os.rename(filled.pc / "Photos", filled.pc / "Pictures")
    write(filled.pc, "Pictures/c.jpg", "garden", 2_000_000_000)
    (filled.pc / "Pictures/Trip/a.jpg").unlink()
    write(filled.usb, "Photos/from drive", "new there")
    result = filled.run()
    assert not result.problems and not result.conflicts
    assert filled.same() == {"Pictures/c.jpg": "garden", "Pictures/Trip/b.jpg": "hills", "notes/n.txt": "note",
                             "Photos/from drive": "new there"}
    assert filled.archived() == ["home", "sea"]


def test_a_file_edited_on_the_drive_while_its_folder_was_renamed_here(filled):
    os.rename(filled.pc / "Photos", filled.pc / "Pictures")
    write(filled.usb, "Photos/c.jpg", "edited there", 2_000_000_000)
    assert not filled.run().problems
    both = filled.same()
    assert "edited there" in both.values() and "home" in both.values(), "neither is lost"


def test_renamed_on_both_sides(filled):
    os.rename(filled.pc / "Photos", filled.pc / "Here")
    os.rename(filled.usb / "Photos", filled.usb / "There")
    assert not filled.run(allow_deletes=True).problems
    both = filled.same()
    assert both["Here/c.jpg"] == both["There/c.jpg"] == "home"


def test_same_size_and_date_is_not_enough(pair):
    put_in(pair.pc, {"a/one": "1111", "a/two": "2222", "keep": "x", "more": "y"})
    pair.run()
    shutil.rmtree(pair.pc / "a")
    put_in(pair.pc, {"b/three": "3333", "b/one": "2222"})
    assert not pair.run().problems
    assert pair.same() == {"b/three": "3333", "b/one": "2222", "keep": "x", "more": "y"}


def test_two_files_with_the_same_content(pair, monkeypatch):
    for name in "a/1", "a/2":
        write(pair.pc, name, "twin", 10**9)
    write(pair.pc, "x", "x")
    pair.run()
    shutil.rmtree(pair.pc / "a")
    for name in "b/3", "c/4":  # by a program that does not keep their numbers
        write(pair.pc, name, "twin", 10**9)
    never_copied(monkeypatch)
    assert pair.run().moved == 2 and pair.same() == {"b/3": "twin", "c/4": "twin", "x": "x"}


def test_numbers_of_a_drive_that_counts_anew(pair, monkeypatch):
    """exFAT gives a new file the number that another one had before the drive was pulled out."""
    put_in(pair.pc, {"a": "1111", "b": "x", "c": "y"})
    pair.run()
    real = fsops.entry

    def entry(path):
        found = real(path)
        return found and fsops.replace(found, number=7, changed=found.mtime_ns)
    monkeypatch.setattr(fsops, "entry", entry)
    monkeypatch.setattr(fsops, "_numbered", lambda _: False)
    write(pair.usb, "b", "z", 10**9 + 50), pair.run()
    (pair.usb / "a").unlink()
    write(pair.usb, "new", "2222")
    pair.run()
    assert pair.same() == {"new": "2222", "b": "z", "c": "y"}


def test_a_place_that_is_taken_meanwhile(filled, monkeypatch):
    """A program saves a file there after the folders were read."""
    os.rename(filled.usb / "Photos/c.jpg", filled.usb / "c.jpg")
    real = fsops.rename

    def rename(old, new):
        if new.endswith("c.jpg") and not (filled.pc / "c.jpg").exists():
            (filled.pc / "c.jpg").write_text("mine, just now")
        return real(old, new)
    monkeypatch.setattr(fsops, "rename", rename)
    filled.run()
    assert (filled.pc / "c.jpg").read_text() == "mine, just now"
    monkeypatch.setattr(fsops, "rename", real)
    filled.run()
    assert {"mine, just now", "home"} <= set(filled.same().values())


@ubuntu
@pytest.mark.parametrize("side", [0, 1])
def test_a_change_with_the_old_date_is_noticed(filled, side):
    path = filled.sides[side] / "Photos/c.jpg"
    date = path.stat().st_mtime_ns
    path.write_text("HOME")
    os.utime(path, ns=(date, date))
    assert filled.run().copied == 1 and filled.same()["Photos/c.jpg"] == "HOME"
    assert filled.archived() == ["home"] and not filled.run().changed


@ubuntu
@pytest.mark.parametrize("side", [0, 1])
def test_a_renamed_file_that_got_other_content_with_the_old_date(filled, side):
    """It has the number, size and date of the file on the other side, and yet that must not just be renamed."""
    path = filled.sides[side] / "Photos/c.jpg"
    date = path.stat().st_mtime_ns
    path.write_text("HOME")
    os.utime(path, ns=(date, date))
    path.rename(path.with_name("new.jpg"))
    assert not filled.run().problems
    assert filled.same()["Photos/new.jpg"] == "HOME" and "Photos/c.jpg" not in filled.same()
    assert filled.archived() == ["home"] and not filled.run().changed


@ubuntu
def test_new_permissions_are_read_once(filled, monkeypatch):
    for path in filled.pc.rglob("*.jpg"):
        path.chmod(0o600)
    read, real = [], fsops.content_sum
    monkeypatch.setattr(fsops, "content_sum", lambda path, *args: read.append(path) or real(path, *args))
    assert not filled.run().changed and len(read) == 3
    assert not filled.run().changed and len(read) == 3


@pytest.mark.skipif(os.name == "nt" or not hasattr(os, "geteuid") or os.geteuid() == 0, reason="reads everything")
def test_an_unreadable_change_is_not_forgotten(filled):
    path = filled.pc / "Photos/c.jpg"
    date = path.stat().st_mtime_ns
    path.write_text("HOME")
    os.utime(path, ns=(date, date))
    path.chmod(0)
    assert len(filled.run().problems) == 1
    path.chmod(0o600)
    assert filled.run().copied == 1 and filled.same()["Photos/c.jpg"] == "HOME"


def test_the_memory_of_an_earlier_version(filled):
    """Until 0.8.0 it had no numbers and checksums."""
    import json
    raw = json.loads(filled.memory.read_text())
    filled.memory.write_text(json.dumps({rel: [one[:3] for one in found] for rel, found in raw.items()}))
    os.rename(filled.pc / "Photos", filled.pc / "Pictures")
    result = filled.run()
    assert result.moved == 3 and not result.copied and "Pictures/c.jpg" in filled.same()
    assert len(json.loads(filled.memory.read_text())["Pictures/c.jpg"][0]) == 7


class PowerCut(BaseException):
    pass


@pytest.mark.parametrize("side", [0, 1])
@pytest.mark.parametrize("forgets", [False, True])
def test_a_power_cut_at_every_step(tmp_path, monkeypatch, side, forgets):
    """Also if the drive forgets what it was told after it was last saved."""
    step, finished = 0, False
    while not finished:
        step += 1
        here = tmp_path / str(step)
        here.mkdir()
        made = Pair(here)
        put_in(made.pc, PHOTOS)
        made.run()
        os.rename(made.sides[side] / "Photos", made.sides[side] / "Pictures")
        os.rename(made.sides[side] / "notes/n.txt", made.sides[side] / "n.txt")
        saved, left = tmp_path / "saved", [step]
        shutil.copytree(made.usb, saved)

        def counted(real, keeps=False):
            def call(*args):
                left[0] -= 1
                if not left[0]:
                    raise PowerCut
                done = real(*args)
                if keeps:
                    shutil.rmtree(saved), shutil.copytree(made.usb, saved)
                return done
            return call
        with monkeypatch.context() as patch:
            patch.setattr(fsops, "rename", counted(fsops.rename))
            patch.setattr(fsops, "save_all", counted(fsops.save_all, True))
            patch.setattr(sync, "save_baseline", counted(sync.save_baseline))
            try:
                made.run()
                finished = True
            except PowerCut:
                pass
        if forgets and not finished:
            shutil.rmtree(made.usb), shutil.copytree(saved, made.usb)
        shutil.rmtree(saved)
        assert not made.run().problems, step
        both = made.same()
        assert sorted(both.values()) == sorted(PHOTOS.values()), (step, both)
        assert set(both) == {"Pictures/Trip/a.jpg", "Pictures/Trip/b.jpg", "Pictures/c.jpg", "n.txt"}, (step, both)
    assert step > 4


@ubuntu
@pytest.mark.parametrize("seed", range(int(os.environ.get("SEEDS", 12))))
def test_nothing_is_lost_after_anything(pair, monkeypatch, seed):
    """Random changes on both sides, with runs that are cut off. Afterwards both sides are the same, and every text
    that nobody deleted or replaced is still there."""
    dice, clock = random.Random(seed), 10**9
    for name in "fsync", "fdatasync":
        monkeypatch.setattr(os, name, lambda _: None)
    if seed % 3 == 1:
        real = fsops.traits
        monkeypatch.setattr(fsops, "traits", lambda root: fsops.replace(real(root), plain_names=True))
    if seed % 3 == 2:  # one that gives out no lasting numbers
        monkeypatch.setattr(fsops, "_numbered", lambda path: False)
    number, names = 0, ["a", "b", "c", "d", "e"]
    alive = set()

    def places(root, folders):
        return [root] * folders + [p for p in root.rglob("*") if p.is_dir() == folders and p.name != sync.MARKER]

    def change():
        nonlocal number, clock
        root, what, clock = dice.choice(pair.sides), dice.random(), clock + 10**7
        files, folders = places(root, False), places(root, True)
        target = dice.choice(folders) / dice.choice(names)
        if what < .45 or not files:
            if target.is_dir():
                return
            if target.exists():
                alive.discard(target.read_text())
            number += 1
            target.write_text(f"{number % 1000:03}")
            alive.add(target.read_text())
            os.utime(target, ns=(clock, clock if what < .3 or seed % 3 == 2 else 10**18))  # no number, no trace
        elif what < .6:
            old = dice.choice(files)
            alive.discard(old.read_text()), old.unlink()
        else:
            old = dice.choice(files if what < .75 or len(folders) < 2 else folders[1:])
            if not target.exists() and not str(target).startswith(str(old)):
                os.rename(old, target)
    for turn in range(50):
        for _ in range(dice.choice((0, 1, 2, 5))):
            change()
        cut = dice.randrange(1, 30) if dice.random() < .3 else 10**9

        def counted(real):
            def call(*args):
                nonlocal cut
                cut -= 1
                if cut == 0:
                    raise PowerCut
                return real(*args)
            return call
        with monkeypatch.context() as patch:
            for name in "rename", "save_all", "remove":
                patch.setattr(fsops, name, counted(getattr(fsops, name)))
            with contextlib.suppress(PowerCut):
                result = pair.run(allow_deletes=True)
                assert not [why for _, why in result.problems if "in the way" not in why], (turn, result.problems)
                if not result.problems:
                    assert alive <= set(pair.same().values()), turn
    for _ in range(4):
        pair.run(allow_deletes=True)
    assert alive <= set(pair.same().values())


@pytest.mark.parametrize("value", [5, "x", [], {"a": 1}])
def test_a_damaged_memory_deletes_nothing(filled, value):
    import json
    raw = json.loads(filled.memory.read_text())
    for found in raw.values():
        found[0][4:], found[1][4:] = [value] * 3, [value] * 3
    filled.memory.write_text(json.dumps(raw))
    os.rename(filled.pc / "Photos", filled.pc / "Pictures")
    filled.run(allow_deletes=True)
    assert set(PHOTOS.values()) <= {*filled.same().values(), *filled.archived()}


def test_a_link_in_place_of_the_other_folder(tmp_path, filled):
    """Someone lets a folder on the drive lead to private files, and renames one on the computer."""
    from test_files import lead_away
    write(tmp_path, "private/c.jpg", "PRIVATE")
    lead_away(filled.usb / "Away", tmp_path / "private")
    (filled.pc / "Away").mkdir()
    os.rename(filled.pc / "Photos/c.jpg", filled.pc / "Away/d.jpg")
    filled.run()
    assert sorted(p.name for p in pathlib.Path(tmp_path / "private").iterdir()) == ["c.jpg"]
    assert (filled.pc / "Away/d.jpg").read_text() == "home"


def test_two_folders_that_are_one_on_the_drive():
    """Ubuntu has Others and others. An exFAT drive has one of them, with the files of both."""
    def told_apart(here, there, known, odd=(), bad=()):
        scan = fsops.Scan(files={name: fsops.Entry(1, 1) for name in there}, unreadable=dict.fromkeys(bad, "broken"))
        Capitals(here, there, known, odd).translate(scan)
        return sorted(scan.unreadable if bad else scan.files)
    both = ["Others/a", "others/b", "others/Deep/c"]
    assert told_apart(both, ["Others/a", "Others/b", "Others/Deep/c"], both) == sorted(both)
    assert told_apart(both, ["OTHERS/a", "OTHERS/b", "OTHERS/Deep/c"], both) == sorted(both), "renamed there, which says nothing"
    assert told_apart(both, ["Others/a", "Others/B", "Others/new", "Others/Deep/new"], both) == [
        "Others/a", "Others/new", "others/B", "others/Deep/new"], "what was renamed or added there still shows"
    assert told_apart(both, ["oTHERS/new"], both) == ["Others/new"], "never a third folder"
    assert told_apart(both, ["others/new"], both) == ["others/new"]
    assert told_apart(["Others/a", "others/b"], ["others/a"], ["Others/a"]) == ["Others/a"], "the second one is new"
    assert told_apart(["Others/a"], ["Others/a", "Others/b"], ["Others/a", "others/b"]) == ["Others/a", "others/b"], "deleted"
    assert told_apart(both, ["x"], both, bad=["Others/Deep"]) == ["Others/Deep", "others/Deep"], "not gone"
    # one folder, by another name
    assert told_apart(["photos/a"], ["Photos/a", "Photos/new"], ["Photos/a"]) == ["Photos/a", "Photos/new"], "renamed on the computer"
    assert told_apart(["Photos/a"], ["photos/a", "photos/new"], ["Photos/a"]) == ["photos/a", "photos/new"], "renamed on the drive"
    assert told_apart(["photos/a"], ["Photos/a", "Photos/new"], ["photos/a"], odd=["Photos"]) == ["photos/a", "photos/new"], "as before"
    assert told_apart(["photos/a"], ["Photos/b"], []) == ["photos/b"], "the first time"
    assert told_apart(["x/F", "x/f"], ["x/F"], ["x/f"]) == ["x/f"], "two files with one name"
    assert told_apart(["x/F"], ["x/F"], ["x/f"]) == ["x/F"] and told_apart(["x/F"], ["x/F"], ["x/f"], odd=["x/F"]) == ["x/f"]
    assert told_apart(["x/F", "x/f"], ["x/f"], []) == ["x/f"]
    assert told_apart(["x/Ab", "x/aB"], ["x/ab"], []) == ["x/Ab"]


@pytest.fixture
def exfat(tmp_path, request):
    usb = pathlib.Path(os.environ["BLIND_DRIVE"], request.node.name[:40])
    shutil.rmtree(usb, ignore_errors=True), usb.mkdir()
    pair = Pair.__new__(Pair)
    pair.sides = pair.pc, pair.usb = tmp_path / "pc", usb / "s"
    pair.archive, pair.memory = usb / "archive", tmp_path / "memory"
    pair.pc.mkdir(), sync.mark(str(usb), str(pair.usb), "job")
    yield pair
    shutil.rmtree(usb)


@on_exfat
def test_a_file_moved_between_two_folders_on_a_drive_that_ignores_the_case(exfat):
    """The folders are one there. Nothing else in them may be touched for it."""
    others = {f"Ab/{n}": f"text {n}" for n in range(9)}
    put_in(exfat.pc, {"Ab/f": "f", **others})
    exfat.run()
    (exfat.pc / "ab").mkdir(), (exfat.pc / "Ab/f").rename(exfat.pc / "ab/f")
    result = exfat.run()
    assert not result.problems and result.copied + result.removed <= 2
    assert tree(exfat.pc) == {"ab/f": "f", **others}
    assert len(tree(exfat.usb)) == 10 and exfat.archived() in ([], ["f"]) and not exfat.run().changed


@on_exfat
def test_a_folder_in_use_on_a_drive_that_ignores_the_case(exfat, monkeypatch):
    """It cannot get its name from the computer now. That must not look as if someone had renamed it on the drive."""
    put_in(exfat.pc, {"Ab/f": "f", "ab/g": "g"})
    exfat.run()
    assert set(tree(exfat.usb)) == {"Ab/f", "Ab/g"}
    shutil.rmtree(exfat.pc / "Ab")

    def in_use(*_):
        raise PermissionError("in use")
    with monkeypatch.context() as patch:
        patch.setattr(fsops, "respell", in_use)
        for _ in range(2):
            assert not exfat.run().problems and tree(exfat.pc) == {"ab/g": "g"} and tree(exfat.usb) == {"Ab/g": "g"}
    exfat.run()
    assert tree(exfat.pc) == tree(exfat.usb) == {"ab/g": "g"}


@on_exfat
def test_the_same_file_on_both_sides_and_one_more_on_a_drive_that_ignores_the_case(exfat):
    put_in(exfat.pc, {"x/f": "same", "x/F": "other"}), put_in(exfat.usb, {"x/f": "same"})
    for _ in range(2):
        result = exfat.run()
        assert [name for name, _ in result.problems] == ["x/F"] and not result.changed
        assert tree(exfat.pc) == {"x/f": "same", "x/F": "other"}
    (exfat.pc / "x/f").unlink()
    exfat.run()
    assert tree(exfat.pc) == {"x/F": "other"} and exfat.archived() == ["same"]


@on_exfat
def test_a_deleted_file_leaves_its_name_to_another_on_a_drive_that_ignores_the_case(exfat):
    """The drive calls it F too. That name must not go back to f once f is gone."""
    put_in(exfat.pc, {"x/f": "one"})
    exfat.run()
    write(exfat.pc, "x/F", "other"), fsops.respell(str(exfat.usb), "x/f", "x/F")
    for _ in range(2):
        assert [name for name, _ in exfat.run().problems] == ["x/F"]
        assert tree(exfat.pc) == {"x/f": "one", "x/F": "other"} and tree(exfat.usb) == {"x/F": "one"}
    (exfat.pc / "x/f").unlink()
    for _ in range(3):
        assert not exfat.run().problems
        assert tree(exfat.pc) == tree(exfat.usb) == {"x/F": "other"} and exfat.archived() == ["one"]


@on_exfat
@pytest.mark.parametrize("seed", range(int(os.environ.get("SEEDS", 20))))
def test_random_names_on_a_drive_that_ignores_the_case(tmp_path, seed):
    chance, date = random.Random(seed), 10**9
    usb = pathlib.Path(os.environ["BLIND_DRIVE"], f"seed{seed}")
    shutil.rmtree(usb, ignore_errors=True), usb.mkdir()
    pc, other = tmp_path / "pc", usb / "StowLock/s"
    pc.mkdir(), sync.mark(str(usb), str(other), "0123abcd")

    def files(top):
        return {name: text for name, text in tree(top).items() if not name.startswith(sync.MARKER)}

    def change(top):
        nonlocal date
        date += 4
        stir(top, chance, f"{seed} {date}", date)

    def run():
        with fsops.using(str(usb)):
            return sync.Syncer("0123abcd", str(pc), str(other), str(usb / "StowLock/archive"), str(tmp_path / "memory")).run(True)
    for turn in range(12):
        on_drive = turn % 3 == 2
        for _ in range(chance.randrange(1, 5)):
            change(other if on_drive else pc)
        mine, theirs = files(pc), files(other)
        result = run()
        now, there = files(pc), files(other)
        if not on_drive:
            assert now == mine, (turn, result)
        again = run()
        assert not again.changed, (turn, result, again)
        assert (files(pc), files(other)) == (now, there), (turn, mine, theirs, result)
        assert {fsops.fold(n) for n in now} == {fsops.fold(n) for n in there}, (turn, result)
        folded = {fsops.fold(name): text for name, text in there.items()}
        for name, text in now.items():
            twins = [n for n in now if fsops.fold(n) == fsops.fold(name)]
            assert folded[fsops.fold(name)] in [now[n] for n in twins], (turn, name, result)
            assert len(twins) == 1 or any(name in p[0] or p[0] in twins for p in again.problems), (turn, twins, again)
        kept = {*now.values(), *there.values(), *tree(usb / "StowLock/archive").values()}
        assert {*mine.values(), *theirs.values()} <= kept, (turn, result)
    shutil.rmtree(usb)
