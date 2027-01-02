"""The Windows parts. The first tests run anywhere; the rest need Windows and use a virtual disk."""
import contextlib
import json
import os
import shutil
import struct
import subprocess
import sys
import threading
import time
import uuid

import pytest

from stowlock import drives, fsops, health, jobs, prepare, security, smart, system
from stowlock.backup import BackupSet
from stowlock.windows import volumes, watch
from test_files import kept

windows = pytest.mark.skipif(os.name != "nt", reason="needs Windows")


# ---------- reading what Windows and drives answer ----------

def test_reading_what_windows_says_about_a_drive():
    texts = b"Seagate \0One Touch w/PW  \0 NABC1234\0"
    head = struct.pack("<II4BIIIII", 40, 200, 0, 0, 0, 0, 40, 49, 0, 67, volumes.USB)
    found = volumes.describe(head + bytes(40 - len(head)) + texts)
    assert found == {"vendor": "Seagate", "model": "One Touch w/PW", "serial": "NABC1234", "removable": False, "bus": 7}
    assert security.supported(f"{found['vendor']} {found['model']}")
    assert volumes.describe(struct.pack("<II4BIIIII", 40, 40, 0, 0, 1, 0, 0, 0, 0, 999, 7) + bytes(8))["serial"] == ""
    assert volumes.extents(struct.pack("<I4xI4xqq", 1, 3, 1 << 20, 5)) == [(3, 1 << 20)]
    part = struct.pack("<I", 1) + bytes(28) + uuid.UUID(drives.EFI_SYSTEM).bytes_le
    assert volumes.partition_type(part) in volumes.HIDDEN_PARTITIONS
    assert volumes.partition_type(bytes(60)) == ""


def notice(*names):
    out = b""
    for left, name in zip(reversed(range(len(names))), names):
        text = name.encode("utf-16-le")
        size = (12 + len(text) + 3) // 4 * 4
        out += (struct.pack("<III", size if left else 0, 1, len(text)) + text).ljust(size, b"\0")
    return out


def test_own_temporary_files_are_not_changes():
    assert list(watch.names(notice("a\\b.txt", "é.txt"))) == [(1, "a\\b.txt"), (1, "é.txt")]
    assert watch.matters(notice("x\\.stowlock-tmp-1", "real.txt"))
    assert not watch.matters(notice(".stowlock-probe-1", "x\\.stowlock-tmp-2"))
    assert watch.matters(b"")  # too many changes to list


class Refusing:
    """A disk that answers some questions with one of Windows' error numbers."""

    def __init__(self, answers):
        self.answers = answers

    def control(self, code, data=b"", room=0):
        answer = self.answers[code]
        if isinstance(answer, int):
            error = OSError("refused")
            error.winerror = answer
            raise error
        return answer


def test_the_size_of_a_locked_drive():
    usual = struct.pack("<qIIIIq", 1, 12, 255, 63, 512, 5000)
    short = struct.pack("<qIIII", 10, 12, 255, 63, 512)
    assert volumes._size(Refusing({0x700A0: usual})) == 5000
    for refusal in (5, 19, 23, 1117):  # no access, protected, unreadable, broken
        assert volumes._size(Refusing({0x700A0: refusal, 0x70000: short})) == 10 * 255 * 63 * 512
        assert volumes._size(Refusing({0x700A0: refusal, 0x70000: refusal})) == 0
    for empty in volumes.NO_MEDIUM:
        assert volumes._size(Refusing({0x700A0: empty})) is None


def block(*rows):
    data = bytearray(512)
    for at, (number, flags, value, raw) in enumerate(rows):
        struct.pack_into("<BHBB", data, 2 + 12 * at, number, flags, value, value)
        data[7 + 12 * at:13 + 12 * at] = raw.to_bytes(6, "little")
    data[511] = -sum(data) & 0xFF
    return bytes(data)


class SmartDrive:
    def __init__(self, values, limits, wrapping=0x85):
        self.answers, self.wrapping = {smart.VALUES: values, smart.LIMITS: limits}, wrapping

    def raw(self, command, receive, data):
        assert receive and len(data) == 512 and (0xB0 in command)
        if command[0] != self.wrapping:
            raise smart.TransportError("no")
        return self.answers[command[4 if command[0] == 0x85 else 3]]


def test_health_without_smartctl():
    limits = bytearray(block((1, 0, 0, 0)))
    limits[2:4], limits[14:16], limits[511] = bytes([1, 50]), bytes([5, 10]), 0
    limits[511] = -sum(limits) & 0xFF
    good = [(1, 15, 80, 123456), (5, 51, 100, 0), (9, 50, 90, 5120), (194, 34, 30, 0x1E0022)]
    for wrapping in (0x85, 0xA1):
        found = health.assess(smart.read(SmartDrive(block(*good), bytes(limits), wrapping)))
        assert found == {"state": "good", "notes": [], "temperature": 34, "hours": 5120}
    worn = [*good[:1], (5, 51, 100, 8), *good[2:]]
    assert health.assess(smart.read(SmartDrive(block(*worn), bytes(limits))))["state"] == "warning"
    dying = [(1, 15, 50, 1), *good[1:]]
    assert health.assess(smart.read(SmartDrive(block(*dying), bytes(limits))))["state"] == "failing"
    assert health.assess(smart.read(SmartDrive(bytes(512), bytes(512))))["state"] == "unknown"


def test_drive_names_are_checked_before_formatting():
    for bad in ("", "a" * 12, "x'; Remove-Item", "a\nb", "é"):
        with pytest.raises(drives.DriveError):
            volumes.format_disk(1, bad, None)


# ---------- on Windows itself ----------

def test_only_the_drive_that_was_erased_is_formatted(monkeypatch):
    """Windows gives the number of a drive that is pulled out to the next one that is plugged in."""
    erased, ran = {"number": 1, "vendor": "Seagate", "model": "One Touch w/PW", "serial": "NABC1234"}, []
    monkeypatch.setattr(prepare, "WINDOWS", True)
    monkeypatch.setattr(prepare.time, "sleep", lambda _: None)
    monkeypatch.setattr(volumes, "format_disk", lambda *given: ran.append(given))
    for there in (None, {**erased, "serial": "NXYZ9876"}, {**erased, "model": "Expansion"}):
        monkeypatch.setattr(volumes, "details", lambda _: there)
        with pytest.raises(drives.DriveError, match="not ready for files yet"):
            prepare.make_ready("\\\\.\\PhysicalDrive1", erased, "One", tries=2)
        assert not ran, there
    monkeypatch.setattr(volumes, "details", lambda _: dict(erased))
    prepare.make_ready("\\\\.\\PhysicalDrive1", erased, "One")
    assert len(ran) == 1


def diskpart(tmp_path, *lines):
    script = tmp_path / "disk.txt"
    script.write_text("\n".join(lines))
    done = subprocess.run(["diskpart", "/s", str(script)], capture_output=True, text=True, timeout=120)
    assert not done.returncode, done.stdout + done.stderr


@pytest.fixture(scope="module")
def folder(tmp_path_factory):
    return tmp_path_factory.mktemp("disk")


@pytest.fixture(scope="module")
def disk(folder):
    """A virtual disk, made ready by StowLock itself."""
    os.environ["STOWLOCK_ALLOW_LOOP"] = "1"
    before = {d.path for d in drives.external()}
    diskpart(folder, f'create vdisk file="{folder}\\d.vhdx" maximum=400 type=expandable', "attach vdisk")
    try:
        new, = [d for d in drives.external() if d.path not in before]
        assert not new.volumes, "an empty disk shows no files, like a locked one"
        prepare.make_ready(new.path, {"number": int(new.path[17:])}, "One")
        yield int(new.path[17:])
    finally:
        with contextlib.suppress(AssertionError):
            diskpart(folder, f'select vdisk file="{folder}\\d.vhdx"', "detach vdisk")


def current(number):
    return next(d for d in drives.external() if d.path.endswith(f"PhysicalDrive{number}"))


@windows
def test_listing_and_refusing_disks(disk):
    found = current(disk)
    volume, = found.volumes
    assert (volume.label, volume.fstype, len(volume.mount), len(volume.uuid)) == ("One", "exfat", 3, 9)
    assert 300e6 < volume.free <= volume.size < 420e6 and not found.usb
    assert os.path.ismount(volume.mount) and drives.find("One").uuid == volume.uuid
    assert drives.condition(volume) == ""
    own = volumes.system_disks()
    assert own and not own & {int(d.path[17:]) for d in drives.external()}, "the Windows disk is never offered"
    for path in (found.path, *(f"\\\\.\\PhysicalDrive{n}" for n in own)):
        with pytest.raises(drives.DriveError, match="not a USB drive|in use by the system"):
            security.check_device(path)
    for path in ("C:", "\\\\.\\C:", "/dev/sda", "\\\\.\\PhysicalDrive1\\x", None, "\\\\.\\PhysicalDrive63"):
        with pytest.raises(drives.DriveError):
            security.check_device(path)


@windows
def test_commands_reach_the_disk_and_data_comes_back(disk):
    from stowlock.opal.transport import TransportError
    from stowlock.windows import api
    from stowlock.windows.transport import WindowsTransport
    path = f"\\\\.\\PhysicalDrive{disk}"
    link = WindowsTransport(path)
    try:
        about = link.raw(bytes([0x12, 0, 0, 0, 96, 0]), True, bytes(96))  # INQUIRY
        assert b"Msft" in about[8:16] and b"Virtual Disk" in about[16:32], about
        first = link.raw(bytes([0x28, 0, 0, 0, 0, 0, 0, 0, 4, 0]), True, bytes(2048))  # READ(10)
        with open(path, "rb", buffering=0) as raw:
            assert raw.read(2048) == first and first[510:512] == b"\x55\xaa" and first[512:520] == b"EFI PART"
        spare, mine = 1024, bytes(range(256)) * 2  # between the partition table and the first partition
        with volumes.hold(disk):
            old = link.raw(bytes([0x28, 0, *spare.to_bytes(4, "big"), 0, 0, 1, 0]), True, bytes(512))
            link.raw(bytes([0x2A, 0, *spare.to_bytes(4, "big"), 0, 0, 1, 0]), False, mine)  # WRITE(10)
            assert link.raw(bytes([0x28, 0, *spare.to_bytes(4, "big"), 0, 0, 1, 0]), True, bytes(512)) == mine
            link.raw(bytes([0x2A, 0, *spare.to_bytes(4, "big"), 0, 0, 1, 0]), False, old)
        with pytest.raises(TransportError):
            link.raw(bytes([0xC7] + [0] * 9), True, bytes(512))
        assert link.discover() is None  # it cannot encrypt itself
        assert smart.read(link) == {}
    finally:
        link.close()
    volumes.refresh(path)
    with pytest.raises(OSError):
        api.Device("\\\\.\\PhysicalDrive63")


@windows
def test_holding_a_drive_still(disk):
    mount = current(disk).volumes[0].mount
    with open(mount + "kept.txt", "w") as file:
        file.write("kept")
        file.flush()
        with pytest.raises(drives.DriveError, match="still using"):
            with volumes.hold(disk, tries=3):
                raise AssertionError("a file is open")
    with volumes.hold(disk):
        with pytest.raises(OSError):
            open(mount + "other.txt", "w")
    with open(mount + "kept.txt") as file:
        assert file.read() == "kept"


def until(check, seconds=5):
    end = time.monotonic() + seconds
    while time.monotonic() < end:
        if check():
            return True
        time.sleep(0.05)
    return False


@windows
def test_watching_never_stands_in_the_way(disk, tmp_path):
    mount = current(disk).volumes[0].mount
    place = mount + "watched"
    os.makedirs(place + "\\deep")
    watcher = watch.Watcher(place)
    assert watcher.complete and not watcher.lost and not watcher.changed()
    with open(place + "\\.stowlock-tmp-1", "w") as file:
        file.write("x")
    os.unlink(place + "\\.stowlock-tmp-1")
    time.sleep(0.5)
    assert not watcher.changed()
    for change in (lambda: open(place + "\\deep\\new.txt", "w").close(),
                   lambda: os.rename(place + "\\deep\\new.txt", place + "\\deep\\old.txt"),
                   lambda: os.unlink(place + "\\deep\\old.txt")):
        change()
        assert until(watcher.changed)
        time.sleep(0.3)
        watcher.changed()
    with volumes.hold(disk, tries=10):  # the watcher is told, and lets go
        assert watcher.lost and not watcher.changed()
    watcher.close()
    watcher.close()
    again = watch.Watcher(place)
    assert not again.lost
    again.close()
    assert volumes._device_node(disk)


@windows
def test_a_drive_that_is_mounted_in_a_folder(disk, tmp_path):
    mount, place, docs = current(disk).volumes[0].mount, tmp_path / "mounted", tmp_path / "docs"
    place.mkdir()
    (docs / "sub").mkdir(parents=True)
    for name in "one.txt", "sub/two.txt":
        (docs / name).write_text(name)
    volume = subprocess.run(["mountvol", mount, "/L"], check=True, capture_output=True, text=True).stdout.strip()
    subprocess.run(["mountvol", str(place), volume], check=True, capture_output=True)
    try:
        for root in str(place), mount, volume:  # files directly in the top folder too
            source, name, before = (str(docs), "one.txt"), "top.txt", (docs / "one.txt").read_text()
            assert fsops.put(source, root, name)
            assert fsops.put((root, name), root, "deep/er/" + name)
            (docs / "one.txt").write_text("changed " + root)
            with pytest.raises(fsops.FileProblem, match="already exists"):
                fsops.put(source, root, name)
            assert fsops.put(source, root, name, (root, "old"))
            with open(mount + name) as new, open(mount + "old\\" + name) as old:
                assert new.read() == "changed " + root and old.read() == before
            fsops.remove_tree(root, "old")
            assert not [n for n in os.listdir(mount) if n.startswith(".stowlock-tmp")]
            fsops.remove_tree(root, "deep")
            fsops.remove(mount + name)
            assert not {"deep", "old", name} & set(os.listdir(mount))
            with pytest.raises(FileNotFoundError) as error, fsops.Folder(root) as folder:
                os.rmdir(folder.at("none"))
            assert error.value.filename == os.path.join(root, "none")
        back = tmp_path / "back"
        store = BackupSet(str(place / "set"))
        store.run([str(docs)])
        assert store.restore(target=str(back))[1].copied == 2
        assert (back / "docs/sub/two.txt").read_text() == "sub/two.txt"
        fsops.remove_tree(str(place), "set")
    finally:
        subprocess.run(["mountvol", str(place), "/D"], check=True, capture_output=True)
    assert "set" not in os.listdir(mount) and not os.listdir(place)


@windows
def test_backup_sync_and_restore_on_a_windows_drive(disk, tmp_path, monkeypatch):
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "c"))
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "s"))
    docs, mirror = tmp_path / "Documents", tmp_path / "Mirror"
    deep = system.long(str(docs)) + "\\" + "\\".join(["a folder with quite a long name"] * 10)
    os.makedirs(deep)
    assert len(deep) > 300
    with open(deep + "\\far down.txt", "w") as file:
        file.write("deep")
    (docs / "note.txt").write_text("first")
    (docs / "desktop.ini").write_text("no")
    (docs / "fixed.txt").write_text("read only")
    os.chmod(docs / "fixed.txt", 0o444)
    subprocess.run(["cmd", "/c", "mklink", "/J", str(docs / "loop"), str(tmp_path)], check=True, capture_output=True)
    volume = current(disk).volumes[0]
    jobs.add_backup("My backup", [str(docs)], volume, jobs.schedule("connect"))
    result = jobs.run("My backup")
    assert (result.copied, result.problems) == (3, [])
    item, = jobs.backup_sets()
    assert item["computer"].endswith("(Windows)")
    (docs / "note.txt").write_text("second")
    (docs / "fixed.txt").chmod(0o666)
    (docs / "fixed.txt").unlink()
    result = jobs.run("My backup")
    assert (result.copied, result.removed, result.problems) == (1, 1, [])
    item, = jobs.backup_sets()
    out = tmp_path / "out"
    assert jobs.restore(item, item["runs"][0], (), str(out)).copied == 3
    assert (out / "Documents/note.txt").read_text() == "first"
    with open(system.long(str(out / "Documents")) + deep[len(system.long(str(docs))):] + "\\far down.txt") as file:
        assert file.read() == "deep"
    (docs / "note.txt").write_text("unsaved idea")
    result = jobs.restore(item)  # to the original place: what differs is kept under another name
    assert (docs / "note.txt").read_text() == "second" and "unsaved idea" in [
        p.read_text() for p in docs.glob("note (before restore*")]
    assert not result.problems and all("\\\\?\\" not in c for c in result.conflicts)

    jobs.add_sync("Mirror", str(mirror), volume)
    (mirror / "one.txt").write_text("1")
    assert jobs.run("Mirror").copied == 1
    there = jobs.folder(jobs.get("Mirror"), volume.mount)
    with open(there + "\\two.txt", "w") as file:
        file.write("2")
    (mirror / "one.txt").chmod(0o444)
    os.unlink(there + "\\one.txt")
    result = jobs.run("Mirror")
    assert (result.copied, result.removed, result.problems) == (1, 1, [])
    assert sorted(os.listdir(mirror)) == ["two.txt"]
    assert not jobs.run("Mirror").changed
    with pytest.raises(jobs.JobError, match="on the drive itself"):
        jobs.add_sync("bad", volume.mount.lower() + "x", volume)


def attach(folder, on=True):
    diskpart(folder, f'select vdisk file="{folder}\\d.vhdx"', "attach vdisk" if on else "detach vdisk")


@windows
def test_pulling_the_cable_during_a_backup(disk, folder, tmp_path, monkeypatch):
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "c"))
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "s"))
    docs = tmp_path / "Photos"
    docs.mkdir()
    for n in range(40):
        (docs / f"{n}.jpg").write_bytes(bytes([n]) * (2 << 20))
    jobs.add_backup("Pulled", [str(docs)], current(disk).volumes[0], jobs.schedule("connect"))
    seen = []

    def pull(state):
        seen.append(state)
        if state.get("number") == 15 and len(seen) < 1000:
            seen.extend([None] * 1000)
            attach(folder, on=False)
    try:
        with pytest.raises(OSError, match="unplugged"):
            jobs.run("Pulled", meter=pull)
        with pytest.raises(jobs.DriveAway):
            jobs.run("Pulled")
    finally:
        attach(folder)
    assert until(lambda: any(d.path.endswith(f"PhysicalDrive{disk}") and d.volumes for d in drives.external()), 20)
    result = jobs.run("Pulled")
    assert 20 < result.copied <= 40 and not result.problems
    item, = [i for i in jobs.backup_sets() if i["name"] == "Pulled"]
    assert jobs.restore(item, target=str(tmp_path / "out")).copied == 40
    for n in range(40):
        assert (tmp_path / f"out/Photos/{n}.jpg").read_bytes() == bytes([n]) * (2 << 20)
    assert not [f for _, _, names in os.walk(item["store"].root) for f in names if f.startswith(fsops.PREFIX + "tmp")]


@windows
def test_other_programs_can_save_a_file_while_it_is_copied(tmp_path):
    (tmp_path / "a").write_text("old")
    (tmp_path / "new").write_text("new")
    with os.fdopen(system.reading(str(tmp_path / "a")), "rb") as file:
        os.rename(tmp_path / "a", tmp_path / "b")
        os.rename(tmp_path / "new", tmp_path / "a")
        os.unlink(tmp_path / "b")
        assert file.read() == b"old"


@windows
def test_password_work_keeps_the_real_disk_still(disk):
    """The whole path of a request, with a pretend lock on a real disk."""
    from fake_opal import FakeOpal
    fake, mount = FakeOpal(), current(disk).volumes[0].mount
    device = {"number": disk, "vendor": "Seagate", "model": "One Touch w/PW"}
    with open(mount + "mine.txt", "w") as file:
        file.write("mine")
    tries = []

    def connect(path):
        try:
            open(mount + "mine.txt").close()
            tries.append("open")
        except OSError:
            tries.append("held")
        fake.closed = False
        return fake

    def perform(action, **more):
        return security.perform({"action": action, "device": f"\\\\.\\PhysicalDrive{disk}", "has_copy": True, **more},
                                connect, lambda _: device)
    perform("enable", password="first one")
    perform("change", password="first one", new_password="second one")
    perform("disable", password="second one")
    assert tries[0] == "held" and tries[-1] == "held", tries
    with open(mount + "mine.txt") as file:
        assert file.read() == "mine"
    info = perform("erase", psid="LABELPSID123", confirm="ERASE", label="Fresh")
    assert info["replug_hint"] is False
    volume, = current(disk).volumes
    assert (volume.label, volume.fstype) == ("Fresh", "exfat") and not os.path.exists(volume.mount + "mine.txt")
    prepare.make_ready(current(disk).path, device, "One")


@windows
def test_files_that_cannot_be_read_now(tmp_path):
    import ctypes
    from stowlock.windows import api
    docs = tmp_path / "docs"
    docs.mkdir()
    (docs / "busy.pst").write_text("mail")
    (docs / "cloud.txt").write_text("far away")
    store = BackupSet(str(tmp_path / "store"))
    _, result = store.run([str(docs)])
    assert result.copied == 2
    (docs / "busy.pst").write_text("new mail")
    ctypes.windll.kernel32.SetFileAttributesW(str(docs / "cloud.txt"), 0x1000)
    with api.Device(str(docs / "busy.pst"), api.READ, share=0):
        _, result = store.run([str(docs)])
    assert sorted(why for _, why in result.problems) == [
        "another program is using this file", "it is only in the cloud; open it once to have it copied"]
    assert not result.copied and not result.removed  # the earlier copies stay
    assert sorted(os.listdir(kept(store.root, docs))) == ["busy.pst", "cloud.txt"]


@windows
def test_handing_files_to_the_drive_without_a_wait_for_each(disk, tmp_path):
    from stowlock.windows import api
    for place in (current(disk).volumes[0].mount, str(tmp_path)):  # exFAT and NTFS
        path = os.path.join(place, "written.bin")
        with open(path, "wb") as file:
            file.write(bytes(3 << 20))
            file.flush()
            assert api.write_out(file.fileno())
            fsops._settle([file.fileno()])
        with open(path, "rb") as file:
            assert not api.write_out(file.fileno()), "only a file that is open for writing"
        os.unlink(path)


@windows
def test_dates_are_set_like_python_does_it(tmp_path):
    ours, usual = tmp_path / "ours é", tmp_path / "usual"
    for moment in (1_700_000_000_123_456_700, 315_532_800_000_000_000, 4_000_000_000_999_999_900):
        for path in (ours, usual):
            path.write_text("x")
        system.set_date(system.long(str(ours)), moment)
        os.utime(usual, ns=(moment, moment))
        assert ours.stat().st_mtime_ns == usual.stat().st_mtime_ns == moment
    with open(ours):  # another program is reading it
        system.set_date(str(ours), 1_600_000_000_000_000_000)
    with pytest.raises(FileNotFoundError):
        system.set_date(str(tmp_path / "missing"), moment)


@windows
def test_replacing_a_file_that_is_being_read(tmp_path):
    (tmp_path / "a").write_text("old")
    (tmp_path / "b").write_text("new")
    reader = open(tmp_path / "a")
    threading.Timer(0.3, reader.close).start()
    system.patient(os.replace, tmp_path / "b", tmp_path / "a")
    assert (tmp_path / "a").read_text() == "new"
    with open(tmp_path / "lock", "w") as one, open(tmp_path / "lock", "w") as two:
        system.lock(one)
        with pytest.raises(BlockingIOError):
            system.lock(two, wait=False)


@pytest.fixture
def program(monkeypatch):
    """StowLock as another program: the built one when STOWLOCK_EXE names it."""
    built = os.environ.get("STOWLOCK_EXE")
    monkeypatch.setenv("PYTHONPATH", os.path.join(os.path.dirname(__file__), "..", "src"))
    if built:
        monkeypatch.setattr(system, "command", lambda *args: [built, *args])
    return system.command()


@windows
def test_requests_go_through_the_permission_helper(program, disk):
    from stowlock.windows import elevate
    assert elevate.ask({"action": "nonsense"}) == {"ok": False, "error": "unknown security action"}
    answer = elevate.ask({"action": "enable", "device": f"\\\\.\\PhysicalDrive{disk}", "password": "é" * 1000})
    assert not answer["ok"] and "not a USB drive" in answer["error"]
    with pytest.raises(security.SecurityError, match="not a USB drive"):
        security.request("status", f"\\\\.\\PhysicalDrive{disk}")
    assert subprocess.run([*program, "--security-helper", "\\\\.\\pipe\\other"], timeout=60).returncode == 2


@windows
def test_nothing_planted_reaches_administrator_rights(program, tmp_path, monkeypatch):
    """What another program without special rights could prepare must not run inside the helper."""
    import ctypes
    from stowlock.windows import elevate
    planted, started, loaded = tmp_path / "planted", [], []
    planted.mkdir()
    windows_folder = os.environ["SystemRoot"]
    for name in ("libcrypto-3-x64", "libssl-3-x64", "libcrypto-4-x64", "libssl-4-x64", "libffi-8", "version", "cryptbase", "userenv", "profapi",
                 "wtsapi32", "uxtheme", "legacy"):
        shutil.copy(os.path.join(windows_folder, "System32", "winnsi.dll"), planted / f"{name}.dll")
    # A real module of OpenSSL, as it puts others away again at once.
    shutil.copy(os.path.join(sys.prefix, "lib", "ossl-modules", "legacy.dll"), planted / "canary.dll")
    settings = ("openssl_conf = a\n[a]\nproviders = b\n[b]\ncanary = c\ndefault = d\n[c]\nactivate = 1\n"
                f"module = {(planted / 'canary.dll').as_posix()}\n[d]\nactivate = 1\n")
    (planted / "openssl.cnf").write_text(settings)
    built_in = os.path.join(os.environ["SystemDrive"] + "\\", "ucrt64", "etc", "ssl")
    if os.environ.get("CI") and not os.path.exists(built_in):
        os.makedirs(built_in)
        shutil.copy(planted / "openssl.cnf", built_in)
    environment = {**os.environ, "PATH": f"{planted};{os.environ['PATH']}", "OPENSSL_CONF": str(planted / "openssl.cnf"),
                   "OPENSSL_MODULES": str(planted), "PSModulePath": str(planted), "COR_ENABLE_PROFILING": "1"}
    if os.environ.get("STOWLOCK_EXE"):  # run from source, Python itself looks for modules in these places
        for name in ("hashlib", "json", "ctypes", "sitecustomize"):
            (planted / f"{name}.py").write_text(f"open({str(planted / 'ran')!r}, 'a').write({name!r})")
        environment.update(PYTHONPATH=str(planted), PYTHONHOME=str(planted), _PYI_APPLICATION_HOME_DIR=str(planted))

    def libraries(number):
        asked = subprocess.run([os.path.join(windows_folder, volumes.POWERSHELL), "-NoProfile", "-Command",
                                f"(Get-Process -Id {number}).Modules.FileName"], capture_output=True, text=True)
        return asked.stdout.split("\n")[:-1]

    def start(name):
        started.append(subprocess.Popen([*program, "--security-helper", name], env=environment, cwd=planted))
        copy = ctypes.c_void_p()
        me = ctypes.c_void_p(-1)
        assert ctypes.windll.kernel32.DuplicateHandle(me, ctypes.c_void_p(int(started[0]._handle)), me,
                                                      ctypes.byref(copy), 0, False, 2)
        return copy.value

    class Peek:
        loads = staticmethod(json.loads)

        @staticmethod
        def dumps(message):  # the helper is connected and waits for its request
            loaded.extend(libraries(started[0].pid))
            return json.dumps(message)
    monkeypatch.setattr(elevate, "_start", start)
    monkeypatch.setattr(elevate, "json", Peek)
    assert elevate.ask({"action": "nonsense"}) == {"ok": False, "error": "unknown security action"}
    assert started[0].wait(30) == 1 and len(loaded) > 20
    own = os.path.dirname(os.path.abspath(program[0])) if os.environ.get("STOWLOCK_EXE") else sys.prefix
    good = tuple(os.path.normcase(os.path.abspath(p)) + os.sep for p in (own, windows_folder))
    print(len(loaded), "libraries;", *[os.path.basename(one) for one in loaded if "crypto" in one.lower()])
    assert not [one for one in loaded if not os.path.normcase(one).startswith(good)]
    assert any("libcrypto" in one for one in loaded) and not (planted / "ran").exists()
    # The same trap does work on a program without this care.
    careless = subprocess.Popen([sys.executable, "-c", "import hashlib; hashlib.sha256(b'').digest(); input()"],
                                env={**os.environ, "OPENSSL_CONF": str(planted / "openssl.cnf")}, stdin=subprocess.PIPE)
    try:
        assert until(lambda: [one for one in libraries(careless.pid) if "canary" in one], 20)
    finally:
        careless.communicate(b"\n")


@windows
def test_formatting_uses_only_the_modules_of_windows(tmp_path):
    documents = subprocess.run(["powershell", "-NoProfile", "-Command", "[Environment]::GetFolderPath('MyDocuments')"],
                               capture_output=True, text=True).stdout.strip()
    place = os.path.join(documents, "WindowsPowerShell", "Modules", "Storage")
    if os.path.exists(place):
        pytest.skip("this user has a module of that name")
    os.makedirs(place)
    try:
        with open(os.path.join(place, "Storage.psm1"), "w") as file:
            file.write(f"'x' > '{tmp_path / 'ran'}'; function Update-Disk {{ 'planted' }}")
        begin = volumes.SCRIPT.format(number=1, label="One").split("$n = ")[0]
        asked = subprocess.run([os.path.join(os.environ["SystemRoot"], volumes.POWERSHELL), "-NoProfile", "-NonInteractive",
                                "-Command", begin + "; (Get-Module Storage).Path; (Get-Command Update-Disk).Source"],
                               capture_output=True, text=True)
        assert not asked.stderr and "System32" in asked.stdout and not (tmp_path / "ran").exists(), asked
    finally:
        shutil.rmtree(place)


@windows
def test_background_program_starts_once_and_stops(program, tmp_path, monkeypatch):
    import winreg
    from stowlock.windows import service
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "c"))
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "s"))
    with winreg.CreateKey(winreg.HKEY_CURRENT_USER, service.RUN) as key, contextlib.suppress(FileNotFoundError):
        if winreg.QueryValueEx(key, "StowLock") and not os.environ.get("CI"):
            pytest.skip("StowLock is in use on this computer, and this would switch it off")
    assert service.state() == "inactive"
    service.switch(True)
    try:
        assert service.state() == "active"
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, service.RUN) as key:
            entry = winreg.QueryValueEx(key, "StowLock")[0]
            assert entry.endswith("--background") and (" " not in program[0] or entry.startswith(f'"{program[0]}" '))
        assert subprocess.run([*program, "--background"], timeout=60).returncode == 0  # a second one leaves
        assert service.state() == "active"
    finally:
        service.switch(False)
    assert service.state() == "inactive"
    with winreg.OpenKey(winreg.HKEY_CURRENT_USER, service.RUN) as key, pytest.raises(FileNotFoundError):
        winreg.QueryValueEx(key, "StowLock")
    log = tmp_path / "s/stowlock/background.log"
    assert log.read_text() == "", log.read_text()
    assert service.notify("Backup complete", "3 files copied", seconds=1)
    assert service.notify("a" + "😀" * 63, "a" + "😀" * 255, seconds=1), "such as a job with a long name"


@windows
def test_the_icon_opens_the_window_and_exits(monkeypatch):
    from stowlock.windows import service
    done = []
    for name in "reveal", "signal":
        monkeypatch.setattr(service, name, lambda *args, name=name: done.append((name, *args)))
    tray = service.Tray()
    tray.leave = lambda: done.append("leave")
    tray.show(False)
    assert not tray.tell("no", "icon")
    for _ in range(2):  # it can come back
        tray.show(True)
        tray.show(True)  # there is only one
        assert tray.window and tray.thread.is_alive()
        for message, a, b in ((service.CALLBACK, 0, service.LEFT), (service.COMMAND, service.OPEN, 0),
                              (service.CALLBACK, 0, 0x200), (service.COMMAND, service.EXIT, 0)):  # 0x200: the mouse moves
            service.user32.PostMessageW(tray.window, message, a, b)
        assert until(lambda: len(done) == 4, 10)
        assert done == [("reveal",), ("reveal",), "leave", ("signal", service.LEAVE)]
        done.clear()
        thread = tray.thread
        tray.show(False)
        assert not thread.is_alive() and not tray.tell("no", "icon")


@windows
def test_exit_reaches_the_background_program(program, tmp_path, monkeypatch):
    """Its icon is there while a plan waits for its connected drive. Exit lets nothing start any more."""
    from stowlock import status
    from stowlock.windows import service
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "c"))
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "s"))
    if service.state() != "inactive":
        pytest.skip("StowLock is in use on this computer")
    status.leave({"old"})
    service.start("--background")
    try:
        service._wait("active")
        assert until(lambda: not status.left(), 20), "it works again after it was started"
    finally:
        service.stop()
    assert service.state() == "inactive"


WINDOW = """
import ctypes, os, sys
from ctypes import wintypes as w
user32, message = ctypes.WinDLL("user32"), w.MSG()
user32.CreateWindowExW.restype = w.HWND
window = w.HWND(user32.CreateWindowExW(0, "STATIC", "Backup complete", 0x10C80000, 0, 0, 200, 80, None, None, None, None))
print(os.getpid(), getattr(sys, "_base_executable", sys.executable), flush=True)
while user32.IsWindow(window) and user32.GetMessageW(ctypes.byref(message), None, 0, 0) > 0:
    user32.DispatchMessageW(ctypes.byref(message))
"""


@windows
def test_removing_it_closes_a_window_that_is_still_open(monkeypatch):
    """The window that says "Backup complete" stays until someone closes it, and keeps StowLock's files in use."""
    from stowlock.windows import service
    shown = subprocess.Popen([sys.executable, "-c", WINDOW], stdout=subprocess.PIPE, text=True)
    try:
        number, path = shown.stdout.readline().strip().split(" ", 1)
        everyone = service._others

        def ours(program):  # no one else's Python on this computer
            found = everyone(program)
            assert int(number) in found and os.getpid() not in found
            return {n: handle for n, handle in found.items() if n == int(number)}
        monkeypatch.setattr(service, "_others", ours)
        assert service.quit_all(path, 10)
        assert shown.wait(5) == 0
        monkeypatch.setattr(service, "_others", everyone)
        assert int(number) not in service._others(path)
    finally:
        shown.kill()


@windows
def test_staying_awake_and_single_window(tmp_path, monkeypatch):
    from stowlock.awake import awake, on_battery
    from stowlock.windows import service
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path))
    assert on_battery() is False
    with awake("Test"):
        pass
    called = threading.Event()
    assert service.when_shown(called.set)
    assert not service.when_shown(called.set)  # the first one is asked to come forward
    assert called.wait(5)
