"""StowLock with a password-protected USB drive, on a real Ubuntu or Windows system.

The drive is simulated by usb_drive.py, but the system attaches it like any other: its own USB,
disk and file system drivers, drive letters or udisks, and permission step are all in use.

    python tests/usb_check.py PART [--bridge scsi|ata] [--locked denied|unreadable|aborted] [--fast]

Parts: life, cable, backup, sync, drive-test, other-tools and health (Ubuntu), make-travel and use-travel (one drive, both systems).
Meant for a test machine: it needs administrator rights, and on Ubuntu the installed package.
"""
import argparse
import contextlib
import faulthandler
import hashlib
import os
import random
import shutil
import socket
import struct
import subprocess
import sys
import tempfile
import time

HERE = os.path.dirname(os.path.abspath(__file__))
WINDOWS = os.name == "nt"
if WINDOWS or os.environ.get("FROM_SOURCE"):
    sys.path.insert(0, os.path.join(HERE, "..", "src"))
    os.environ["PYTHONPATH"] = os.path.abspath(os.path.join(HERE, "..", "src"))  # for the helper
else:
    sys.path[:] = [p for p in sys.path if os.path.abspath(p or ".") != HERE] + ["/usr/lib/python3/dist-packages"]
import stowlock  # noqa: E402
from stowlock import config, drives, jobs, security  # noqa: E402
from stowlock.opal import recovery  # noqa: E402
from stowlock.opal.drive import SecurityError, drive_key  # noqa: E402

sys.path.append(HERE)
import usb_drive  # noqa: E402

PSID, SID = usb_drive.PSID.decode(), usb_drive.SID.decode()
PASSWORD, SECOND = "correct horse à 1", "battery staple 2"
USBIP = r"C:\Program Files\USBip\usbip.exe"
VHCI = "/sys/devices/platform/vhci_hcd.0/"
NAMES = {"plain.txt": b"one", "Ünï çødé/हिन्दी.txt": "दो".encode(), "deep/er/note.md": b"three" * 999, "empty": b""}
passed = 0


def check(what, good, seen=""):
    global passed
    if not good:
        raise AssertionError(f"{what}: {seen}")
    passed += 1
    print(f"  ok  {what}", flush=True)


def call(*args, ok=True, **how):
    done = subprocess.run(args, capture_output=True, text=True, timeout=180, **how)
    if ok and done.returncode:
        raise AssertionError(f"{args}: {done.stdout}{done.stderr}")
    return done.stdout + done.stderr


def until(what, find, seconds=40):
    end = time.monotonic() + seconds
    while time.monotonic() < end:
        with contextlib.suppress(OSError, drives.DriveError, subprocess.SubprocessError):
            found = find()
            if found:
                return found
        time.sleep(0.2)
    explain()
    raise AssertionError(f"waited in vain for {what}. Drives: {drives.external()}. Plug: {plug.error}")


def explain():
    """What the system itself says about the drive right now."""
    print("  commands so far:", disk.refused, "refused; the last ones:", [c.hex() for c in disk.seen])
    if WINDOWS:
        from stowlock.windows import api, volumes
        for number in range(8):
            try:
                with api.Device(f"\\\\.\\PhysicalDrive{number}") as device:
                    print("  disk", number, volumes.describe(device.control(0x2D1400, struct.pack("<III", 0, 0, 0), 4096)))
                    print("    size", struct.unpack_from("<q", device.control(0x700A0, room=256), 24)[0])
            except OSError as error:
                print("  disk", number, error)
        print(call(USBIP, "port", ok=False))
        print(call("powershell", "-NoProfile", "-Command",
                   "Get-PnpDevice -PresentOnly | Where-Object { $_.InstanceId -match 'USB|SCSI|DISK' } | "
                   "Format-Table Status, Problem, InstanceId -AutoSize | Out-String -Width 200", ok=False))


def attach_here():
    """As root on Linux: hand the connection to the kernel, as `usbip attach` does."""
    with socket.create_connection(("127.0.0.1", 3240)) as link:
        link.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)  # otherwise each command waits for 40 ms
        link.sendall(struct.pack(">HHI", 0x111, 0x8003, 0) + b"1-1".ljust(32, b"\0"))
        answer = link.recv(320, socket.MSG_WAITALL)
        bus, number, speed = struct.unpack_from(">III", answer, 8 + 256 + 32)
        for _ in range(50):
            with open(VHCI + "status") as file:
                free = [line.split() for line in file if line.startswith("hs") and line.split()[2] == "004"]
            if free:
                break
            time.sleep(0.1)
        with open(VHCI + "attach", "w") as file:
            file.write(f"{int(free[0][1])} {link.fileno()} {bus << 16 | number} {speed}")


def mine():
    return next((d for d in drives.external() if d.serial == usb_drive.SERIAL), None)


def connect():
    if WINDOWS:
        call(USBIP, "attach", "-r", "127.0.0.1", "-b", "1-1")
    else:
        call("sudo", sys.executable, os.path.abspath(__file__), "attach")
    found = until("the drive to appear", mine)
    if not WINDOWS:
        call("udevadm", "settle")
    return found


def disconnect():
    plug.unplug()
    until("the drive to go away", lambda: not mine())


def replug():
    disconnect()
    return connect()


def volume():
    """The drive's files, opened as the desktop does it when a drive is connected."""
    def look():
        found = mine()
        for part in found.volumes if found else ():
            if part.label == "One":
                if not part.mount and not WINDOWS:
                    drives.mount(part)
                return next((v for v in mine().volumes if v.label == "One" and v.mount), None)
        return None
    return until("its files", look)


def prepare():
    """The layout of a new One Touch: a hidden start-up partition and one exFAT partition."""
    drive = connect()
    if WINDOWS:
        number = drive.path[17:]
        call("powershell", "-NoProfile", "-Command", "$ErrorActionPreference='Stop'; $ProgressPreference='SilentlyContinue';"
             f"Set-Disk -Number {number} -IsOffline $false -ErrorAction SilentlyContinue;"
             f"if ((Get-Disk {number}).PartitionStyle -eq 'RAW') {{ Initialize-Disk {number} -PartitionStyle GPT }};"
             f"$p = New-Partition -DiskNumber {number} -UseMaximumSize -AssignDriveLetter;"
             "$null = $p | Format-Volume -FileSystem exFAT -NewFileSystemLabel One -Confirm:$false")
    else:
        call("sudo", "sfdisk", "-q", drive.path, input="label: gpt\nsize=40MiB, type=U\ntype=EBD0A0A2-B9E5-4433-87C0-68B6B72699C7\n")
        call("sudo", "udevadm", "settle")
        call("sudo", "mkfs.vfat", drive.path + "1")
        call("sudo", "mkfs.exfat", "-L", "One", drive.path + "2")
        call("sudo", "udevadm", "trigger", "--settle", "--action=change", drive.path + "2")
    return volume()


def write(root, files):
    for name, data in files.items():
        path = os.path.join(root, *name.split("/"))
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "wb") as file:
            file.write(data)


def read(root):
    found = {}
    for folder, _, names in os.walk(root):
        for name in names:
            with open(os.path.join(folder, name), "rb") as file:
                found[os.path.relpath(os.path.join(folder, name), root).replace(os.sep, "/")] = file.read()
    return found


def same_files():
    return read(os.path.join(volume().mount, "Files")) == FILES


def reads():
    """Whether the system itself gets anything from the disk, past every cache."""
    before = disk.refused
    if WINDOWS:
        try:
            with open(mine().path, "rb", buffering=0) as raw:
                raw.seek(SECRET_AT)
                return bool(raw.read(4096))
        except OSError:
            return False
    done = subprocess.run(["sudo", "dd", f"if={mine().path}", "of=/dev/null", "bs=4096", "count=1", "iflag=direct",
                           f"skip={SECRET_AT // 4096}"], capture_output=True)
    assert done.returncode == 0 or disk.refused > before
    return done.returncode == 0


def ask(action, **extra):
    """What the window does: as an ordinary user, through the permission step and the helper."""
    if action in security.CHANGES_SETTINGS:
        extra.setdefault("has_copy", True)
    return security.request(action, mine().path, **extra)


def refused(text, action, **extra):
    try:
        ask(action, **extra)
    except SecurityError as error:
        return text in str(error) or f"said: {error}"
    return "it was accepted"


class Talk:
    """Someone at the terminal: answers the program's questions as they come."""

    def __init__(self, *args, program=("stowlock",)):
        env = {k: v for k, v in os.environ.items() if k != "MSYSTEM"}  # only build tools set it
        self.run = subprocess.Popen([*program, *args], env=env, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                    stderr=subprocess.STDOUT, text=True, encoding="utf-8")
        self.seen = ""

    def wait(self, question):
        while question not in self.seen:
            letter = self.run.stdout.read(1)
            assert letter, f"ended before {question!r}: {self.seen}"
            self.seen += letter

    def say(self, *lines):
        self.run.stdin.write("".join(line + "\n" for line in lines))
        self.run.stdin.flush()

    def answer(self, question, text):
        self.wait(question)
        self.say(text)

    def end(self, code=0):
        self.seen += self.run.communicate(timeout=180)[0]
        assert self.run.returncode == code, self.seen
        return self.seen


# ---------- the parts ----------

def set_password():
    """The first password, on Ubuntu through the terminal as in the README."""
    if WINDOWS:
        code = recovery.new()
        ask("enable", sid=SID, password=PASSWORD, recovery_code=code)
        return code
    talk = Talk("security", "enable")
    talk.answer("Type I HAVE A COPY to go on", "I HAVE A COPY")
    talk.say(SID, PASSWORD, PASSWORD)
    talk.wait("Type the last five characters of the code you saved: ")
    code = talk.seen.split("Recovery code:\n\n")[1].split()[0]
    talk.say(code[-5:])
    talk.end()
    return code


def life():
    print("A new drive")
    found = mine()
    check("it is listed as a Seagate USB drive", found.usb and security.supported(found.name), found)
    info = ask("status")
    check("it can have a password and has none", info["supported"] and not info["locking_enabled"], info)
    check("commands reach it the expected way", info["wrapping"] == ("scsi-blocks" if OPTIONS.bridge == "scsi" else "ata16"), info)
    print("  health:", ask("health"))

    print("Setting a password")
    check("a wrong code from the label is refused", refused("did not accept this secure code", "enable", sid="Wr0ngSID",
                                                          password=PASSWORD) is True)
    code = set_password()
    check("the files are still there", same_files())
    check("neither password nor code was sent as typed",
          not any(word in sent for sent in disk.log for word in (PASSWORD.encode(), code.encode(), code.replace("-", "").encode())))
    check("what was sent is the key for this drive",
          any(drive_key(PASSWORD.encode(), disk.chip.msid) in sent for sent in disk.log))

    print("Plugging it in again")
    replug()
    info = ask("status")
    check("it is locked", info["locked"], info)
    check("the system cannot read it", not reads())
    check("it shows up without files", not mine().volumes, mine())
    check("a wrong password is refused", refused("did not accept this password", "unlock", password="wrong") is True)
    check("still locked", not reads())
    info = ask("unlock", password=PASSWORD)
    check("unlocked", not info["locked"], info)
    print("  needs to be plugged in again:", info.get("replug_hint"))
    check("the files are back, and the same", same_files())

    if not WINDOWS:  # Windows closes what is open; on Ubuntu an encrypted container could be
        part, kept = volume(), None
        try:
            drives.unmount(part.path, part.mount)
            kept = subprocess.Popen(["sudo", sys.executable, "-c", "import os, sys; os.open(sys.argv[1], os.O_EXCL);"
                                     "print(flush=True); sys.stdin.read()", part.path],
                                    stdin=subprocess.PIPE, stdout=subprocess.PIPE)
            kept.stdout.readline()
            check("nothing is locked while something still uses the drive", refused(
                "something is still using this drive", "lock", password=PASSWORD) is True and reads())
        finally:
            kept and kept.communicate()
        check("the files open again", same_files())

    print("Locking by hand")
    ask("lock", password=PASSWORD)
    check("locked at once", not reads())
    print("Forgotten password")
    check("another code is refused", refused("did not accept this recovery code", "recover", recovery_code=recovery.new(),
                                             new_password=SECOND) is True)
    ask("recover", recovery_code=code, new_password=SECOND)
    check("the code opens it", same_files())
    replug()
    check("the forgotten password is gone", refused("did not accept this password", "unlock", password=PASSWORD) is True)
    ask("unlock", password=SECOND)
    check("the new one works", same_files())
    new_code = recovery.new()
    ask("recovery-code", password=SECOND, recovery_code=new_code)
    ask("change", password=SECOND, new_password=PASSWORD)
    replug()
    check("the old code is gone", refused("did not accept this recovery code", "recover", recovery_code=code,
                                          new_password="x") is True)
    ask("unlock", password=PASSWORD)
    check("the changed password works", same_files())

    print("Guessing")
    replug()
    for _ in range(5):
        refused("", "unlock", password="guess")
    check("the drive stops guessing", refused("too many wrong passwords", "unlock", password=PASSWORD) is True)
    replug()
    ask("unlock", password=PASSWORD)
    check("plugging it in again is enough", same_files())

    print("Removing the password")
    ask("disable", password=PASSWORD)
    replug()
    check("open without a password", same_files())
    ask("enable", password=SECOND)
    replug()
    check("and it can be set again", not reads())
    ask("unlock", password=SECOND)
    check("with the files unchanged", same_files())

    print("Eject")
    drives.eject(mine())
    until("the system to let go of it", lambda: not mine())
    check("ejected", True)
    plug.unplug()
    connect()
    check("locked when it is connected again", not reads())

    print("Starting over with the code from the label")
    check("a wrong PSID erases nothing", refused("did not accept this PSID", "erase", psid="X" * 32, confirm="ERASE",
                                                label="One") is True and not disk.chip.readable)
    replug()
    ask("erase", psid=PSID, confirm="ERASE", label="One")
    check("empty and ready for files", not read(os.path.join(volume().mount, "Files")))
    write(os.path.join(volume().mount, "Files"), FILES)
    ask("enable", sid=SID, password=PASSWORD)
    replug()
    check("a password works on it again", not reads())
    ask("unlock", password=PASSWORD)
    check("new files are there", same_files())


def cable():
    """Pull the cable at every single message of every change. The drive must always open again."""
    code, spare = recovery.new(), recovery.new()
    ask("enable", sid=SID, password=PASSWORD, recovery_code=code)
    steps = {
        "unlock": lambda: ask("unlock", password=PASSWORD),
        "change": lambda: ask("change", password=PASSWORD, new_password=SECOND),
        "recover": lambda: ask("recover", recovery_code=code, new_password=SECOND),
        "recovery code": lambda: ask("recovery-code", password=PASSWORD, recovery_code=spare),
        "remove": lambda: ask("disable", password=PASSWORD),
    }
    whole, keep = disk.chip, dict(pins=dict(disk.chip.pins), enabled=set(disk.chip.enabled), range=dict(disk.chip.range))
    before, total = image_of_files(), 0
    for name, step in steps.items():
        for at in range(1, 60):
            whole.pins, whole.enabled, whole.range = dict(keep["pins"]), set(keep["enabled"]), dict(keep["range"])
            replug()
            if name not in ("unlock", "recover"):
                ask("unlock", password=PASSWORD)
            whole.cable_out(at, after=bool(at % 2))
            with contextlib.suppress(SecurityError, drives.DriveError):
                step()
            done, whole.cut = not whole.unplugged, None
            replug()
            opened = whole.readable
            for password in (PASSWORD, SECOND):
                if not opened:
                    with contextlib.suppress(SecurityError):
                        ask("unlock", password=password)
                    opened = whole.readable
            if not opened:
                raise AssertionError(f"locked for good: {name}, message {at}")
            total += 1
            if done:
                break
        check(f"{name}: opens after the cable was pulled at each of {at - 1} moments", done)
    check("the files never changed", image_of_files() == before)
    check("and are all there", same_files())
    print(f"  pulled the cable {total} times")


def image_of_files():
    """The part of the image that holds data, without what the system notes about mounting."""
    if not disk.chip.readable:
        return None
    return sorted((k, hashlib.sha256(v).hexdigest()) for k, v in read(os.path.join(volume().mount, "Files")).items())


def backup():
    """Backups and a live Mirror on the locked drive, with the cable pulled while files are written."""
    home = tempfile.mkdtemp(prefix="stowlock-")
    os.environ.update(XDG_CONFIG_HOME=os.path.join(home, "config"), XDG_STATE_HOME=os.path.join(home, "state"))
    docs, rng = os.path.join(home, "Documents"), random.Random(7)
    wanted = {f"folder {n % 9}/file {n}.bin": rng.randbytes(rng.randrange(0, 400_000)) for n in range(150)}
    wanted.update(NAMES)
    whole = set(wanted.values())
    write(docs, wanted)
    ask("enable", sid=SID, password=PASSWORD)
    config.set_profile("Asha", "")
    jobs.add_backup("My backup", [docs], volume(), jobs.schedule("connect"))
    pulled = 0
    for _ in range(6):
        disk.unplug_at = rng.randrange(2_000, 18_000)
        try:
            begin = time.monotonic()
            print(f"    the cable goes after {disk.unplug_at} sectors")
            result = jobs.run("My backup")
            print(f"    done: {result.copied} copied in {time.monotonic() - begin:.0f} s")
            if not WINDOWS:
                os.sync()
        except Exception as error:  # noqa: BLE001
            print(f"    {type(error).__name__} {str(error)[:110]} after {time.monotonic() - begin:.0f} s")
        gone = disk.unplug_at is not None and disk.unplug_at < 0
        disk.unplug_at = None
        pulled += gone
        if gone:
            clean_up()
            connect()
            ask("unlock", password=PASSWORD)
            volume()
            current = os.path.join(jobs.folder(jobs.get("My backup"), volume().mount), "current")
            there = {k: v for k, v in read(current).items() if not k.rsplit("/", 1)[-1].startswith(".stowlock-")}
            half = [(k, len(v)) for k, v in there.items() if v not in whole]
            check(f"all {len(there)} files that have their name are whole", not half, half[:3])
        check("no folders of the drive appeared on this computer", leftovers() == [], leftovers())
    check("the cable was pulled while it wrote", pulled >= 2, pulled)
    result = jobs.run("My backup")
    check("the backup finishes afterwards", not result.problems, result.problems)
    drives.eject(mine())
    plug.unplug()
    until("the system to let go of it", lambda: not mine())
    connect()
    ask("unlock", password=PASSWORD)
    volume()
    out = os.path.join(home, "out")
    result = jobs.restore(jobs.backup_sets()[0], target=out)
    check("every file comes back whole", read(os.path.join(out, "Documents")) == wanted and not result.problems, result.problems)
    check("the older files on the drive are unharmed", same_files())
    if not WINDOWS:
        automatic(docs)
    shutil.rmtree(home, ignore_errors=True)


def sync():
    """A synced folder whose cable is pulled in the middle of a run, and at the moment one is finished.

    The system may not have written everything by then. A name that the drive has lost must not look like
    a file that somebody deleted there.
    """
    home = tempfile.mkdtemp(prefix="stowlock-")
    os.environ.update(XDG_CONFIG_HOME=os.path.join(home, "config"), XDG_STATE_HOME=os.path.join(home, "state"))
    docs, rng, pulled = os.path.join(home, "Notes"), random.Random(11), 0
    write(docs, {f"folder {n % 7}/note {n}.bin": rng.randbytes(rng.randrange(1, 60_000)) for n in range(60)})
    config.set_profile("Asha", "")
    jobs.add_sync("Notes", docs, volume(), live=False)
    jobs.run("Notes")
    disk.unsaved = []  # the worst that a real drive may do
    for turn in range(10):
        names = sorted(read(docs))
        write(docs, {name: rng.randbytes(rng.randrange(1, 60_000)) for name in rng.sample(names, 8)})
        for name in rng.sample(names, 3):
            os.remove(os.path.join(docs, *name.split("/")))
        write(docs, {f"new {turn}/{n % 5}/{n}.bin": rng.randbytes(rng.randrange(1, 60_000)) for n in range(25)})
        wanted = read(docs)
        disk.unplug_at = rng.randrange(200, 5_000) if turn % 2 else None
        try:
            jobs.run("Notes")
            how = "right after the end"
        except Exception as error:  # noqa: BLE001
            how = f"in the middle ({type(error).__name__} {str(error)[:60]})"
            pulled += 1
        disk.unplug_at = None
        plug.unplug()
        clean_up()
        connect()
        place = jobs.folder(jobs.get("Notes"), volume().mount)
        there = {k: v for k, v in read(place).items() if ".stowlock-" not in k}
        print(f"    the cable went {how}: {sum(there.get(k) != v for k, v in wanted.items())} files not on the drive, "
              f"{len(set(there) - set(wanted))} too many")
        result = jobs.run("Notes")
        now = read(docs)
        check(f"{turn}: no file vanished from the computer or came back to it", now == wanted and not result.problems,
              (sorted(set(wanted) ^ set(now))[:5], result.problems))
        check(f"{turn}: the drive has the same files", {
            k: v for k, v in read(place).items() if ".stowlock-" not in k} == wanted)
    check("the cable was pulled while it wrote", pulled >= 3, pulled)
    disk.unsaved = None
    check("the older files on the drive are unharmed", same_files())
    shutil.rmtree(home, ignore_errors=True)


def automatic(docs):
    """The background service, started by the system: unlock the drive, and the backup runs by itself."""
    own = os.path.expanduser("~/.config/stowlock")
    shutil.rmtree(own, ignore_errors=True)
    shutil.copytree(config.config_dir(), own)
    call("stowlock", "service", "on")
    try:
        runs = len(jobs.backup_sets()[0]["runs"])
        write(docs, {"brand new.txt": b"made while the drive was away"})
        clean_up(eject=True)
        connect()
        time.sleep(5)
        check("the service waits for a locked drive", "active" in call("stowlock", "service", "status"))
        ask("unlock", password=PASSWORD)
        volume()
        until("the backup to run by itself", lambda: len(jobs.backup_sets()[0]["runs"]) > runs, 60)
        check("the backup ran by itself after unlocking", True)
    finally:
        print(call("journalctl", "--user", "-u", "stowlock", "-n", "8", "--no-pager", ok=False))
        call("stowlock", "service", "off")


def leftovers():
    """Where Linux mounts drives, a copy that went on without the drive would leave folders."""
    if WINDOWS:
        return []
    base = f"/run/media/{os.environ.get('USER', '')}", f"/media/{os.environ.get('USER', '')}"
    return [os.path.join(b, n) for b in base if os.path.isdir(b) for n in os.listdir(b)
            if not os.path.ismount(os.path.join(b, n))]


def clean_up(eject=False):
    if eject:
        drives.eject(mine())
        plug.unplug()
    until("the system to let go of it", lambda: not mine())


def other_tools():
    """sedutil, the best known Opal program, must agree with what StowLock did, and the other way round."""
    path = mine().path
    print(call("sudo", "sedutil-cli", "--isValidSED", path, ok=False).strip())
    code = recovery.new()
    ask("enable", sid=SID, password=PASSWORD, recovery_code=code)
    key = drive_key(PASSWORD.encode(), disk.chip.msid).decode()
    replug()
    path = mine().path
    seen = call("sudo", "sedutil-cli", "--query", path, ok=False)
    check("sedutil sees a locked Opal 2 drive", "Locked = Y" in seen and "LockingEnabled = Y" in seen, seen)
    msid = call("sudo", "sedutil-cli", "--printDefaultPassword", path, ok=False)
    check("both read the same built-in ID", disk.chip.msid.decode() in msid, msid)
    call("sudo", "sedutil-cli", "-n", "--setLockingRange", "0", "RW", "not-the-key", path, ok=False)
    check("a wrong key opens nothing", not reads())
    said = call("sudo", "sedutil-cli", "-n", "--setLockingRange", "0", "RW", key, path, ok=False)
    check("sedutil opens it with StowLock's key", reads(), said)
    check("and it is unlocked for StowLock", not ask("status")["locked"])
    said = call("sudo", "sedutil-cli", "-n", "--setLockingRange", "0", "LK", key, path, ok=False)
    check("sedutil locks it", not reads(), said)
    ask("unlock", password=PASSWORD)
    check("StowLock opens what sedutil locked", same_files())
    said = call("sudo", "sedutil-cli", "-n", "--setSIDPassword", key, "an-owner-from-elsewhere", path, ok=False)
    print("   ", said.strip()[-200:])


def ask_directly():
    """Linux keeps the health of Seagate drives in the fast mode to itself. StowLock asks in the plain one."""
    from stowlock import health, usb
    usual, root = {"state": "good", "notes": [], "temperature": 31, "hours": 1234}, volume().mount
    answer = "Health: good\nTemperature: 31 \u00b0C\nIn use for 1,234 hours\n"

    def back(name, start):
        """The drive is as it was before."""
        place = usb.Place(until("the drive", mine).path)
        check(f"{name}: the system has the drive back in the fast mode", place.driver == "uas" and plug.setting == 1)
        check(f"{name}: its files are open at the same place", volume().mount == root and same_files())
        writes = [c.hex() for c in plug.plain[start:] if c[0] not in (0x00, 0x03, 0x85, 0xA1)
                  or c[0] == 0x85 and (c[14], c[4] & 0xFE) != (0xB0, 0xD0) or c[0] == 0xA1 and (c[9], c[3] & 0xFE) != (0xB0, 0xD0)]
        check(f"{name}: only questions were sent in the plain mode", not writes, writes)

    place = usb.Place(mine().path)
    check("the system uses the fast mode", place.driver == "uas" and plug.setting == 1, place.driver)
    said = call("sudo", "smartctl", "-d", "sat", "-H", "-A", mine().path, ok=False)
    check("and keeps its health to itself", "1234" not in said and health.blocked(mine().path), said)
    start = len(plug.plain)
    for turn in range(3):
        write(os.path.join(volume().mount, "Files"), FILES)  # some of this is still in the computer and the drive's cache
        disk.unsaved = []
        found = ask("health")
        check("the health is there", found == usual, found)
        check("the drive had saved everything before", plug.risked[-1] == 0, plug.risked)
        disk.unsaved = None
        back(f"round {turn + 1}", start)
    check("at the terminal", call("stowlock", "health", "--device", mine().path) == answer)
    back("at the terminal", start)
    said = call("sudo", "stowlock", "health", "--device", mine().path)
    check("with sudo, the files stay open", "without sudo" in said and volume().mount == root, said)

    count = len(plug.settings)
    with open(os.path.join(root, "Files", "plain.txt"), "rb"):
        check("files in use are not disturbed", refused("", "health") != "it was accepted" and len(plug.settings) == count)
    back("after a refusal", start)

    print("  a drive that does not answer")
    for silent in (0x85, 0x00):
        disk.silent, began = silent, time.monotonic()
        with contextlib.suppress(SecurityError):
            found = ask("health")
            check("it is not taken for good", found["state"] == "unknown", found)
        check("it does not take forever", time.monotonic() - began < 40, time.monotonic() - began)
        disk.silent = None
        back("a silent drive", start)
    disk.bridge = "none"
    check("a case that cannot pass it on", ask("health")["state"] == "unknown")
    disk.bridge = OPTIONS.bridge
    back("such a case", start)

    print("  someone ends it in the middle")
    for name in ("INT", "TERM", "HUP"):
        disk.slow, count = 0x85, len(plug.settings)
        run = subprocess.Popen(["stowlock", "health", "--device", mine().path], stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
        until("the plain mode", lambda: len(plug.settings) > count and plug.setting == 0)
        call("sudo", "pkill", "-" + name, "-f", "^/usr/bin/python3 -IS /usr/libexec/stowlock/security-helper")
        said = run.communicate(timeout=30)[0].decode()
        check("it ends after that", "Traceback" not in said and said.strip(), said)
        disk.slow = None
        back("ended by " + name, start)

    print("  the cable is pulled out in the middle")
    disk.slow, count = 0x85, len(plug.settings)
    run = subprocess.Popen(["stowlock", "health", "--device", mine().path], stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
    until("the plain mode", lambda: len(plug.settings) > count and plug.setting == 0)
    plug.unplug()
    said = run.communicate(timeout=90)[0]
    check("it ends with a message", run.returncode and "Traceback" not in said and said.strip(), said)
    disk.slow = None
    until("the drive to go away", lambda: not mine())
    connect()
    back("connected again", start)

    print("  with a password")
    ask("enable", sid=SID, password=PASSWORD)
    check("the health is there", ask("health") == usual)
    check("it stays open", reads() and same_files())
    replug()
    check("it is locked", not reads())
    check("its health can be read all the same", ask("health") == usual)
    check("it is still locked", not reads() and not mine().volumes)
    ask("unlock", password=PASSWORD)
    check("it opens", same_files())
    check("and is asked again", ask("health") == usual)
    back("unlocked", start)


def drive_test():
    """drive_check.py, as a person runs it with a real drive. DRIVE_CHECK is the packed program."""
    packed = os.environ.get("DRIVE_CHECK")
    talk = Talk("--quick", program=[packed] if packed else [sys.executable, "-u", os.path.join(HERE, "drive_check.py")])
    try:
        talk.answer("Type yes to start: ", "yes")
        talk.wait("plug it in again. <<<")
        disconnect()
        connect()
        volume()
        if packed:
            talk.answer("yes or no: ", "yes")
        talk.seen += talk.run.stdout.read()
    finally:
        talk.run.kill()
        print(talk.seen.replace("\r", ""))
    check("the drive test passed", "\nPASSED: " in talk.seen.replace("\r", ""))
    plug.unplug()
    until("the system to let go of it", lambda: not mine())
    connect()
    check("the older files on the drive are unharmed", same_files())


def make_travel():
    """First stop: set a password, and write files."""
    ask("enable", sid=SID, password=PASSWORD)
    write(os.path.join(volume().mount, "From " + sys.platform), NAMES)
    drives.eject(mine())
    plug.unplug()


def use_travel():
    """Next stop: the same password on the other system. Read, write, change the password, go back."""
    check("locked on this system too", not reads())
    for password, new in ((PASSWORD, SECOND), (SECOND, PASSWORD)):
        try:
            ask("unlock", password=password)
        except SecurityError:
            continue
        break
    else:
        raise AssertionError("neither password opens it")
    check(f"opens with the password set on the other system ({'first' if password == PASSWORD else 'second'})", True)
    root = volume().mount
    others = [n for n in os.listdir(root) if n.startswith("From ")]
    check("its files are there", others and all(read(os.path.join(root, n)) == NAMES for n in others), others)
    write(os.path.join(root, f"From {sys.platform} {len(others)}"), NAMES)
    ask("change", password=password, new_password=new)
    drives.eject(mine())
    plug.unplug()


if __name__ == "__main__":
    if sys.argv[1:] == ["attach"]:
        attach_here()
        raise SystemExit
    options = argparse.ArgumentParser()
    options.add_argument("part")
    options.add_argument("--folder", default=os.path.join(tempfile.gettempdir(), "stowlock-usb"))
    options.add_argument("--bridge", default="scsi")
    options.add_argument("--locked", default="denied")
    options.add_argument("--fast", action="store_true", help="the drive also has the fast USB mode, like a real one")
    OPTIONS = options.parse_args()
    began, travels = time.monotonic(), OPTIONS.part == "use-travel"
    sys.stdout.reconfigure(line_buffering=True)
    faulthandler.dump_traceback_later(900, exit=True)  # shows where it is, should it ever hang
    print(f"StowLock {stowlock.__version__} from {os.path.dirname(stowlock.__file__)}: {OPTIONS.part}, "
          f"{OPTIONS.bridge} adapter, a locked drive answers {OPTIONS.locked!r}")
    if not travels:
        shutil.rmtree(OPTIONS.folder, ignore_errors=True)
    disk = usb_drive.Disk(OPTIONS.folder, None if travels else 640 << 20, OPTIONS.bridge, OPTIONS.locked)
    plug = usb_drive.Server(disk, fast=OPTIONS.fast)
    SECRET_AT = 60 << 20
    FILES = {**NAMES, "big.bin": random.Random(1).randbytes(9_000_000)}
    try:
        if travels:
            connect()
        else:
            write(os.path.join(prepare().mount, "Files"), FILES)
        {"life": life, "cable": cable, "backup": backup, "sync": sync, "other-tools": other_tools, "health": ask_directly, "make-travel": make_travel, "drive-test": drive_test,
         "use-travel": use_travel}[OPTIONS.part]()
        if plug.error:
            raise plug.error
    finally:
        plug.close()
    print(f"PASSED: {passed} checks in {time.monotonic() - began:.0f} s")
