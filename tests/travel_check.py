"""One drive that goes from Windows to Ubuntu and back, as on a computer with both systems.

    python tests/travel_check.py windows-first    makes travel.tar.gz: a virtual drive and the user's files
    sudo python3 tests/travel_check.py ubuntu     carries on with it
    python tests/travel_check.py windows-again

Each system keeps its own settings, plans and backups. Needs administrator rights, and is
meant for a test machine.
"""
import contextlib
import hashlib
import os
import subprocess
import sys
import tarfile
import time

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "src"))
from stowlock import config, daemon, drives, jobs, prepare  # noqa: E402

STAGE = sys.argv[1]
WINDOWS = os.name == "nt"
HOME = "C:\\travel" if WINDOWS else "/tmp/travel"
DISK, OWN = os.path.join(HOME, "disk.vhd"), os.path.join(HOME, "windows" if WINDOWS else "ubuntu")
DOCS, MIRROR = os.path.join(OWN, "Documents"), os.path.join(OWN, "Mirror")
SIZE = 300 << 20
os.environ.update(STOWLOCK_ALLOW_LOOP="1", XDG_CONFIG_HOME=os.path.join(OWN, "config"),
                  XDG_STATE_HOME=os.path.join(OWN, "state"))
NAMES = {"plain.txt": "one", "Ünï çødé/हिन्दी.txt": "two", "deep/er/still/note.md": "three", "empty": ""}


def call(*args):
    done = subprocess.run(args, capture_output=True, text=True, timeout=120)
    assert not done.returncode, (args, done.stdout, done.stderr)
    return done.stdout.strip()


def diskpart(*lines):
    script = os.path.join(HOME, "disk.txt")
    with open(script, "w") as file:
        file.write("\n".join(lines))
    call("diskpart", "/s", script)


@contextlib.contextmanager
def connected(new=False):
    """The drive, plugged in. It is left cleanly, as after Eject."""
    if WINDOWS:
        before = {d.path for d in drives.external()}
        diskpart(*([f'create vdisk file="{DISK}" maximum={SIZE >> 20} type=fixed'] if new else
                   [f'select vdisk file="{DISK}"']), "attach vdisk")
        try:
            found, = [d for d in drives.external() if d.path not in before]
            if new:
                prepare.make_ready(found.path, {"number": int(found.path[17:])}, "One")
            yield ready()
        finally:
            diskpart(f'select vdisk file="{DISK}"', "detach vdisk")
    else:
        loop = call("losetup", "--find", "--show", "--partscan", "--sizelimit", str(SIZE), DISK)
        call("udevadm", "settle")
        part = next(p for p in (loop + "p2", loop + "p1") if os.path.exists(p))
        mount = os.path.join(HOME, "mount")
        os.makedirs(mount, exist_ok=True)
        call("mount", "-t", "exfat", part, mount)
        try:
            yield ready()
        finally:
            call("umount", mount)
            call("losetup", "--detach", loop)


def ready():
    for _ in range(50):
        found = [v for v in drives.volumes() if v.label == "One" and v.mount]
        if found:
            return found[0]
        time.sleep(0.2)
    raise AssertionError(f"no drive: {drives.external()}")


def write(root, files):
    for name, text in files.items():
        path = os.path.join(root, *name.split("/"))
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "w", encoding="utf-8") as file:
            file.write(text)


def read(root):
    found = {}
    for folder, _, names in os.walk(root):
        for name in names:
            path = os.path.join(folder, name)
            with open(path, "rb") as file:
                found[os.path.relpath(path, root).replace(os.sep, "/")] = file.read()
    return found


def texts(root):
    return {name: data.decode() for name, data in read(root).items()}


def fingerprint(mount, computer):
    """Everything that StowLock on one system keeps on the drive, with its times."""
    top = os.path.join(mount, "StowLock", computer)
    return {name: [hashlib.sha256(data).hexdigest(), os.stat(os.path.join(top, *name.split("/"))).st_mtime_ns]
            for name, data in read(top).items()}


class Popup:
    shown = []

    def __init__(self, name, *_, **__):
        self.shown.append(name)

    def report(self, state):
        pass

    def finish(self, ok, text):
        self.shown.append(ok)

    def close(self):
        pass


def connect():
    """What the background program does when the drive appears."""
    time.sleep(1.1)  # times are kept in whole seconds, and nobody plugs a drive in twice in one
    Popup.shown.clear()
    told = []
    service, real = daemon.Service(tell=lambda *a: told.append(a), popup=Popup, show=lambda: True), drives.volumes
    drives.volumes = list  # it runs already when the drive is plugged in
    service.step()
    drives.volumes = real
    service.step()
    service.close()
    return told


def sets():
    return {item["computer"]: item for item in jobs.backup_sets()}


def restored(item, name):
    out = os.path.join(OWN, name)
    result = jobs.restore(item, target=out)
    assert not result.problems, result.problems
    return texts(os.path.join(out, "Documents"))


def set_up(volume, files, mirrored):
    write(DOCS, files)
    jobs.add_backup("My backup", [DOCS], volume, jobs.schedule("connect"))
    jobs.add_sync("Mirror", MIRROR, volume)
    write(MIRROR, mirrored)
    told = connect()
    assert Popup.shown == ["My backup", True], (Popup.shown, told)
    assert not jobs.run("Mirror").problems


def windows_first():
    os.makedirs(HOME)
    with connected(new=True) as volume:
        config.set_profile("Asha", "asha@example.com")
        set_up(volume, NAMES, {"m.txt": "windows mirror"})
        own, = sets()
        assert own.endswith(" (Windows)"), own
        keep = {"uuid": volume.uuid, "own": own, "print": fingerprint(volume.mount, own)}
    return keep


def ubuntu(before):
    with connected() as volume:
        assert volume.uuid == before["uuid"], "both systems know the drive by the same ID"
        # first time here: no settings, but the drive knows its owner
        assert config.load()["profile"] is None and not config.load()["jobs"]
        card = config.read_card(volume.mount)
        assert (card["name"], card["computers"]) == ("Asha", [before["own"]])
        assert not connect(), "nothing starts that was not set up on this system"
        config.set_profile(card["name"], card["email"])
        mine = {**NAMES, "plain.txt": "ubuntu", "what?: yes.txt": "odd name"}
        set_up(volume, mine, {"m.txt": "ubuntu mirror", "u.txt": "only here"})
        found = sets()
        own, = set(found) - {before["own"]}
        assert own.endswith(" (Ubuntu)") and found[own]["name"] == found[before["own"]]["name"] == "My backup"
        assert restored(found[own], "mine") == mine
        assert restored(found[before["own"]], "from windows") == NAMES
        try:
            jobs.restore(found[before["own"]])
        except jobs.JobError:
            pass
        else:
            raise AssertionError("files of the other system must not land in this one by themselves")
        write(DOCS, {"later.txt": "second version"})
        assert connect() is not None and Popup.shown == ["My backup", True]
        assert len(sets()[own]["runs"]) == 2
        assert fingerprint(volume.mount, before["own"]) == before["print"], "the Windows side is untouched"
        return {**before, "ubuntu": own, "ubuntu print": fingerprint(volume.mount, own), "files": mine}


def windows_again(before):
    with connected() as volume:
        assert volume.uuid == before["uuid"] and config.load()["profile"]["name"] == "Asha"
        connect()  # the plan of this system goes on by itself
        assert Popup.shown == ["My backup", True], Popup.shown
        found = sets()
        assert set(found) == {before["own"], before["ubuntu"]}
        assert len(found[before["own"]]["runs"]) == 1, "nothing was new, so there is no new version"
        assert not jobs.run("Mirror").changed
        assert texts(MIRROR) == {"m.txt": "windows mirror"}
        write(DOCS, {"plain.txt": "changed on windows"})
        connect()
        assert len(sets()[before["own"]]["runs"]) == 2
        files = {**before["files"], "later.txt": "second version"}
        files["what%3F%3A yes.txt"] = files.pop("what?: yes.txt")  # Windows does not allow these signs
        assert restored(found[before["ubuntu"]], "from ubuntu") == files
        assert fingerprint(volume.mount, before["ubuntu"]) == before["ubuntu print"], "the Ubuntu side is untouched"
        assert config.read_card(volume.mount)["computers"] == sorted([before["own"], before["ubuntu"]])
    return before


if __name__ == "__main__":
    import json
    notes = os.path.join(HOME, "notes.json")
    if STAGE == "windows-first":
        result = windows_first()
    else:
        with tarfile.open("travel.tar.gz") as pack:
            pack.extractall(os.path.dirname(HOME), filter="fully_trusted")
        with open(notes, encoding="utf-8") as file:
            known = json.load(file)
        result = {"ubuntu": ubuntu, "windows-again": windows_again}[STAGE](known)
    with open(notes, "w", encoding="utf-8") as file:
        json.dump(result, file)
    with tarfile.open("travel.tar.gz", "w:gz", compresslevel=1) as pack:
        # each system has its own disk in real life, so Ubuntu's own files do not go to Windows
        pack.add(HOME, "travel", filter=lambda item: None if item.name.startswith("travel/ubuntu") else item)
    print(f"travel check passed: {STAGE}")
