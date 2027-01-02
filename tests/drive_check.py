"""StowLock on a real drive, started by a person. Asks for the drive, and once to plug it in again.

    python tests/drive_check.py [--quick]

Backup, versions, restore, Mirror, sync, a run that is cut off, and speed are tested with StowLock's own
code; the automatic backup with the installed program. Writes only into a new StowLock folder on the
drive, which stays there for a look at it on another system. Settings are kept apart from the real ones.
"""
import argparse
import hashlib
import json
import os
import random
import shutil
import stat
import subprocess
import sys
import time
import traceback

WINDOWS, FROZEN = os.name == "nt", getattr(sys, "frozen", False)
if not FROZEN:
    sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "src"))
HOME = os.path.join(os.environ["LOCALAPPDATA"], "StowLock drive test") if WINDOWS else \
    os.path.expanduser("~/.cache/stowlock-drive-test")
os.environ.update(XDG_CONFIG_HOME=os.path.join(HOME, "config"), XDG_STATE_HOME=os.path.join(HOME, "state"))
import stowlock  # noqa: E402
from stowlock import config, drives, fsops, jobs, sync, system  # noqa: E402
from stowlock.backup import BackupSet, full_label  # noqa: E402

PROGRAM = os.environ.get("STOWLOCK_EXE") or (
    os.path.join(os.environ["ProgramFiles"], "StowLock", "StowLock.exe") if WINDOWS else "/usr/bin/stowlock")
DOCS, MIRROR, WORK = (os.path.join(HOME, name) for name in ("Test documents", "Mirror", "Project"))
LOG, rng = [], random.Random(7)
passed = failed = 0


def say(text=""):
    print(text, flush=True)
    LOG.append(text)


def check(what, good, seen=""):
    global passed, failed
    passed, failed = passed + bool(good), failed + (not good)
    say(f"  ok  {what}" if good else f"FAILED {what}: {str(seen)[:1500]}")


def until(find, seconds):
    end = time.monotonic() + seconds
    while time.monotonic() < end:
        try:
            found = find()
        except (OSError, drives.DriveError):
            found = None
        if found:
            return found
        time.sleep(0.3)
    return None


def write(path, data, when=None):
    path = system.long(path)
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "wb") as file:
        file.write(data)
    if when:
        os.utime(path, (when, when))


def remove(path):
    """Delete a folder that this test made, with the read-only files in it."""
    for folder, _, names in os.walk(system.long(path)):
        for name in names:
            os.chmod(os.path.join(folder, name), stat.S_IWRITE | stat.S_IREAD)
    shutil.rmtree(system.long(path), ignore_errors=True)


def tree(root):
    """{path: (fingerprint, date)} of every file."""
    root, found = system.long(root), {}
    for folder, _, names in os.walk(root):
        for name in names:
            path = os.path.join(folder, name)
            if not name.startswith(fsops.PREFIX) and not os.path.islink(path):
                with open(path, "rb") as file:
                    found[os.path.relpath(path, root).replace(os.sep, "/")] = (
                        hashlib.file_digest(file, "sha256").hexdigest(), os.lstat(path).st_mtime_ns)
    return found


def differ(one, two):
    """What is not the same. exFAT and NTFS store dates a little differently."""
    found = []
    for path in sorted(one.keys() | two.keys()):
        if path not in one or path not in two:
            found.append(f"{path}: missing")
        elif one[path][0] != two[path][0]:
            found.append(f"{path}: other content")
        elif abs(one[path][1] - two[path][1]) > fsops.TOLERANCE_NS:
            found.append(f"{path}: other date")
    return found and [f"{len(found)} files", *found[:5]]


def leftovers(top):
    return [n for _, _, names in os.walk(system.long(top)) for n in names if n.startswith(fsops.PREFIX + "tmp-")]


# ---------- the drive ----------

def choose():
    """(drive, volume) that the person wants to test with."""
    while True:
        found = [(d, v) for d in drives.external() for v in d.volumes if v.mount]
        if found:
            break
        input("No external drive found. Plug it in, then press Enter: ")
    for number, (drive, volume) in enumerate(found, 1):
        say(f"  {number}. {volume.label} ({volume.mount}), {drive.name}, {volume.fstype}, "
            f"{(volume.free or 0) / 1e9:,.0f} GB free of {volume.size / 1e9:,.0f} GB")
    while len(found) > 1:
        answer = input(f"Which drive? 1 to {len(found)}: ").strip()
        if answer.isdigit() and 0 < int(answer) <= len(found):
            found = [found[int(answer) - 1]]
    return found[0]


def connected(uuid):
    """(drive, volume) while the drive is connected."""
    return next(((d, v) for d in drives.external() for v in d.volumes if v.uuid == uuid and v.mount), None)


def eject(uuid):
    while True:
        drive = connected(uuid)[0]
        try:
            drives.eject(drive)
            return
        except drives.DriveError as error:
            say(f"  The drive cannot be ejected yet: {error}")
            input("  Close everything that uses the drive, then press Enter: ")


def others_at_work():
    """Programs of Seagate Toolkit would write to the drive too."""
    if not WINDOWS:
        return []
    said = subprocess.run(["tasklist", "/fo", "csv", "/nh"], capture_output=True, text=True, errors="replace").stdout
    return sorted({line.split('"')[1] for line in said.splitlines() if line.lower().startswith('"toolkit')})


def again(*args):
    """This program once more, for one task that can be cut off."""
    return subprocess.Popen([sys.executable, *([] if FROZEN else [os.path.abspath(__file__)]), *args],
                            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)


# ---------- the tests ----------

def make_files(film):
    say("Making test files on this computer")
    for n in range(300):
        write(f"{DOCS}/Folder {n % 12}/File {n:03}.txt", rng.randbytes(rng.randrange(1, 90_000)), 1_500_000_000 + n * 86_411)
    for name in ("Résumé – 履歴書.pdf", "বাংলা ফাইল.txt", "😀 party.jpg", "empty", ".hidden", "a" * 200 + ".txt",
                 "/".join(["a very long folder name that goes on"] * 7) + "/deep.txt"):
        write(f"{DOCS}/Names/{name}", b"" if name == "empty" else name.encode() * 50, 1_650_000_001)
    write(f"{DOCS}/Names/read only.txt", b"locked")
    write(f"{DOCS}/Names/control.bin", b"\x1a" * 5000)  # Windows takes this byte for the end of a text
    os.chmod(system.long(f"{DOCS}/Names/read only.txt"), stat.S_IREAD)
    write(f"{DOCS}/Old.doc", b"1985", 481_000_000)
    write(f"{DOCS}/Big film.mkv", rng.randbytes(1 << 20) * film, 1_700_000_000)


def backups(volume, film):
    say("Backup and restore")
    jobs.add_backup("Test backup", [DOCS], volume, jobs.schedule("connect"), keep=3)
    began = time.monotonic()
    result = jobs.run("Test backup")
    took = time.monotonic() - began
    check(f"the first backup copies all {result.copied} files, {result.bytes / 1e6 / took:.0f} MB/s", not result.problems,
          result.problems)
    first = tree(DOCS)

    def on_drive():
        return next(i for i in jobs.backup_sets() if i["name"] == "Test backup" and i["uuid"] == volume.uuid
                    and i["computer"] == config.load()["computer"])

    def back(name, run=None, only=()):
        item = on_drive()
        target = os.path.join(HOME, "back", name)
        result = jobs.restore(item, run or item["runs"][-1], only, target)
        check(f"restoring ({name}) reports no problems", not result.problems, result.problems)
        found = tree(os.path.join(target, "Test documents"))
        remove(target)
        return found, item
    found, _ = back("everything")
    check("every file comes back whole, with its name and date", not differ(first, found), differ(first, found))
    result = jobs.run("Test backup")
    check("a second run finds nothing to do", not result.changed and not result.problems, result)
    write(f"{DOCS}/Folder 1/File 001.txt", b"version two")
    os.unlink(f"{DOCS}/Folder 2/File 002.txt")
    os.rename(f"{DOCS}/Folder 3", f"{DOCS}/Folder three")
    wanted = {on_drive()["runs"][-1]: first}
    for text in (b"version two", b"version three", b"version four"):
        write(f"{DOCS}/Folder 1/File 001.txt", text)
        time.sleep(1.1)
        jobs.run("Test backup")
        wanted[on_drive()["runs"][-1]] = tree(DOCS)
    _, item = back("one file", only=["Test documents/Old.doc"])
    check("only three of four versions are kept, with the newest", len(item["runs"]) == 3 and len(wanted) == 4
          and item["runs"][-1] == max(wanted), item["runs"])
    for run in item["runs"]:
        want = wanted[run]
        found, _ = back("version " + run.replace(":", "-"), run)
        check("an earlier version comes back as it was", not differ(want, found), differ(want, found))
    if WINDOWS:
        from stowlock.windows import api
        write(f"{DOCS}/In use.txt", b"open elsewhere")
        write(f"{DOCS}/Next to it.txt", b"fine")
        with api.Device(system.long(f"{DOCS}/In use.txt".replace("/", "\\")), api.READ, share=0):
            result = jobs.run("Test backup")
        check("a file that another program holds is reported, and the others are copied",
              [os.path.basename(p[0]) for p in result.problems] == ["In use.txt"] and result.copied == 1, result)

    say("StowLock is stopped in the middle of a big copy")
    write(f"{DOCS}/Second film.mkv", rng.randbytes(1 << 20) * film)
    top, run = system.long(jobs.folder(jobs.get("Test backup"), volume.mount)), again("--run", "Test backup")

    def half():
        for folder, _, names in os.walk(top):
            for name in names:
                found = fsops.entry(os.path.join(folder, name)) if name.startswith(fsops.PREFIX + "tmp-") else None
                if found and found.size > (film << 20) // 8:
                    return True
        return False
    while run.poll() is None and not half():
        time.sleep(0.01)
    run.kill()
    run.wait()
    there = os.path.lexists(os.path.join(top, "current", full_label(DOCS), "Second film.mkv"))
    check("it was stopped before the copy was finished", leftovers(top) and not there, (leftovers(top), there))
    result = jobs.run("Test backup")
    check("the next run finishes it, and no half-copied files stay", not result.problems and not leftovers(top), result)
    found = tree(os.path.join(top, "current", full_label(DOCS)))
    check("the backup on the drive is the same as the folder", not differ(tree(DOCS), found), differ(tree(DOCS), found))


def syncs(volume):
    say("Mirror and sync")
    jobs.add_sync("Mirror", MIRROR, volume)
    place = jobs.folder(jobs.get("Mirror"), volume.mount)
    write(f"{MIRROR}/from the computer.txt", b"pc")
    write(f"{place}/from the drive.txt", b"drive")
    jobs.run("Mirror")
    check("files go both ways", len(tree(MIRROR)) == 2 and not differ(tree(MIRROR), tree(place)), (tree(MIRROR), tree(place)))
    write(f"{MIRROR}/from the drive.txt", b"changed on the computer")
    write(f"{place}/from the drive.txt", b"changed on the drive too")
    jobs.run("Mirror")
    texts = {hashlib.sha256(t).hexdigest() for t in (b"changed on the computer", b"changed on the drive too")}
    check("when both sides change a file, both texts are kept", texts <= {v[0] for v in tree(place).values()}
          and not differ(tree(MIRROR), tree(place)), tree(place))
    os.unlink(f"{MIRROR}/from the computer.txt")
    jobs.run("Mirror")
    kept = [n for _, _, names in os.walk(os.path.join(volume.mount, "StowLock")) for n in names]
    check("a deleted file goes from the drive into the archive", "from the computer.txt" not in tree(place)
          and "from the computer.txt" in kept)
    for n in range(60):
        write(f"{WORK}/part {n % 5}/{n}.txt", rng.randbytes(3000))
    jobs.add_sync("Project", WORK, volume)
    jobs.run("Project")
    side = jobs.folder(jobs.get("Project"), volume.mount)
    check("a folder of your choice is synced", len(tree(side)) == 60 and not differ(tree(WORK), tree(side)))
    for top, old, new in ((side, "part 0", "Part 0"), (WORK, "part 1", "PART 1"), (side, "part 2/2.txt", "part 2/2.TXT")):
        os.rename(os.path.join(top, old), os.path.join(top, "between"))  # exFAT ignores it in one step
        os.rename(os.path.join(top, "between"), os.path.join(top, new))
    jobs.run("Project")
    names = {"Part 0/0.txt", "PART 1/1.txt", "part 2/2.TXT"}
    check("small letters that became capital ones are followed", names <= tree(side).keys() and len(tree(side)) == 60
          and not differ(tree(WORK), tree(side)), sorted(tree(WORK).keys() ^ tree(side).keys())[:9])
    for rel in [*tree(WORK)][:55]:
        os.unlink(os.path.join(WORK, rel))
    try:
        jobs.run("Project")
        check("deleting nearly everything is not copied without asking", False, "it was")
    except sync.TooManyDeletions as error:
        check("deleting nearly everything is not copied without asking", len(tree(side)) == 60, error)
    jobs.run("Project", allow_deletes=True)
    check("and is, once confirmed", len(tree(side)) == 5)


def speed(volume, count):
    """Many small files are the slow case: a hard drive needs up to a tenth of a second for every wait."""
    say("Speed with small files")
    photos, place = os.path.join(HOME, "Photos"), os.path.join(volume.mount, "StowLock", "Speed test")
    for n in range(count):
        write(f"{photos}/{n}.jpg", rng.randbytes(20_000 + n * 7 % 50_000))
    usual, room = fsops.SMALL, (volume.free or 0) > 20e9
    try:
        for name, limit, film in (("in groups", usual, False), ("one by one", -1, False),
                                  ("in groups, while a film is copied", usual, True),
                                  ("one by one, while a film is copied", -1, True)):
            if film and not room:
                continue
            fsops.SMALL, store = limit, os.path.join(place, name)
            os.makedirs(store)
            other = again("--film", os.path.join(place, "film.mkv")) if film else None
            time.sleep(4 if film else 0)
            began, last = time.monotonic(), [0]

            def meter(state):
                last[0] = state.get("number", last[0])
                if time.monotonic() - began > 30:
                    raise InterruptedError
            try:
                BackupSet(store).run([photos], meter=meter)
                last[0] = count
            except InterruptedError:
                pass
            took = time.monotonic() - began
            say(f"      {name}: {last[0]} of {count} files in {took:.1f} s, {took / max(1, last[0]) * 1000:.0f} ms a file")
            if other:
                other.kill()
                other.wait()
                os.unlink(os.path.join(place, "film.mkv"))
    finally:
        fsops.SMALL = usual
        remove(photos)
        for _ in range(20):
            remove(place)
            if not os.path.lexists(place):
                break
            time.sleep(0.5)
    check("the speed test left nothing on the drive", not os.path.lexists(place))


def plugged_in(volume):
    """The installed program, with the settings of this test: it must do everything by itself."""
    say("Automatic backup when the drive is plugged in")
    if not os.path.exists(PROGRAM):
        check("StowLock is installed", False, PROGRAM)
        return
    eject(volume.uuid)
    until(lambda: not connected(volume.uuid), 30)
    check("the drive was ejected", not connected(volume.uuid))
    write(f"{DOCS}/Added while it was away/New film.mkv", rng.randbytes(1 << 20) * 200)
    for n in range(200):
        write(f"{DOCS}/Added while it was away/Photo {n}.jpg", rng.randbytes(40_000))
    env, runs = {**os.environ, "PYINSTALLER_RESET_ENVIRONMENT": "1"}, len(config.history(500))
    if WINDOWS:
        import ctypes
        from stowlock.windows import service
        if service.state() == "active":
            say("  StowLock was already running in the background. It is stopped for now.")
            service.stop()
        ctypes.windll.kernel32.SetDllDirectoryW(None)  # a packed program hands its own to what it starts
    run = subprocess.Popen([PROGRAM, "--background" if WINDOWS else "daemon"], env=env, cwd=HOME,
                           stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    try:
        time.sleep(5)
        say()
        say(">>> Unplug the cable of the drive, wait five seconds, and plug it in again. <<<")
        say("    Then wait. A progress window should appear by itself.")
        found = until(lambda: connected(volume.uuid), 1800)
        check("the drive is back", found)
        if not found:
            return
        volume, seen = found[1], time.time()

        def finished():  # the run that brought the files made after the ejection
            newer = config.history(500)
            return next((r for r in newer[:len(newer) - runs] if r["name"] == "Test backup"), None)
        done = until(finished, 600)
        check(f"the backup ran by itself and was done {time.time() - seen:.0f} s after the drive was back",
              done and done["ok"] and done["copied"] == 201 and not done["problems"], config.history(3))
        place = os.path.join(jobs.folder(jobs.get("Test backup"), volume.mount), "current", full_label(DOCS))
        check("everything on the drive is whole, also what was copied before", not differ(tree(DOCS), tree(place)),
              differ(tree(DOCS), tree(place)))
        write(f"{MIRROR}/live.txt", b"copied by itself")
        side, began = os.path.join(jobs.folder(jobs.get("Mirror"), volume.mount), "live.txt"), time.monotonic()
        check("a new file in the Mirror folder is copied by itself", until(lambda: os.path.exists(side), 60))
        say(f"      after {time.monotonic() - began:.0f} s")
        if sys.stdin.isatty() or FROZEN:
            answer = input("Did a progress window appear by itself after you plugged the drive in? yes or no: ")
            check("the progress window was seen", answer.strip().lower().startswith("y"), answer)
    finally:
        if WINDOWS:
            service.stop()
        else:
            run.terminate()
        run.wait(30)


def report(volume):
    """For the other system: what should be in the backup, and this log."""
    found = connected(volume.uuid)
    say(f"{'PASSED' if not failed else 'NOT ALL PASSED'}: {passed} checks, {failed} failed")
    places = [HOME] + ([os.path.join(found[1].mount, "StowLock")] if found else [])
    for place in places:
        if os.path.isdir(place):
            write(os.path.join(place, "drive test log.txt"), "\n".join(LOG).encode())
            write(os.path.join(place, "drive test files.json"), json.dumps(tree(DOCS)).encode())


def main(quick):
    global failed
    say(f"StowLock {stowlock.__version__} drive test, {time.strftime('%d %b %Y %H:%M')}")
    say(f"{'Windows ' + str(sys.getwindowsversion().build) if WINDOWS else os.uname().release}, packed: {FROZEN}")
    say()
    drive, volume = choose()
    top = os.path.join(volume.mount, "StowLock")
    while others_at_work():
        say(f"Seagate Toolkit is still running: {', '.join(others_at_work())}")
        say("Right-click its symbol near the clock and choose Quit. Its service goes on after that: press the Windows")
        say('key, type Services, open it, right-click "Toolkit Service" and choose Stop. It is back after a restart.')
        input("Then press Enter: ")
    if os.path.lexists(top):
        say(f"{top} is there already, and this test only uses a new one. Nothing was done.")
        return
    say()
    say(f"This test makes a new folder, {top}, and writes only into it.")
    say("Your other files on the drive are not opened, changed or deleted.")
    say("It takes about 10 minutes, and needs 10 GB free on the drive and 3 GB on this computer.")
    if input("Type yes to start: ").strip().lower() != "yes":
        say("Nothing was done.")
        return
    say()
    remove(HOME)
    os.makedirs(HOME)
    config.set_profile("Test", "")

    def main_folder(mount):  # Windows gives every drive a folder for its own notes
        return sorted({*os.listdir(mount)} - {"System Volume Information", "StowLock"})
    before = main_folder(volume.mount)
    try:
        make_files(40 if quick else 400)
        backups(volume, 80 if quick else 500)
        syncs(volume)
        speed(volume, 100 if quick else 1000)
        plugged_in(volume)
        found = connected(volume.uuid)
        if found:
            after = main_folder(found[1].mount)
            check("nothing else appeared or went in the drive's main folder", after == before, set(before) ^ set(after))
    except Exception:
        failed += 1
        say(traceback.format_exc())
    report(volume)
    for folder in (DOCS, MIRROR, WORK, os.path.join(HOME, "back")):
        remove(folder)
    if connected(volume.uuid):
        eject(volume.uuid)
        say("The drive is ejected. You can unplug it. Leave its StowLock folder there for the next step.")


if __name__ == "__main__":
    options = argparse.ArgumentParser()
    options.add_argument("--quick", action="store_true")
    options.add_argument("--run")
    options.add_argument("--film")
    OPTIONS = options.parse_args()
    if OPTIONS.run:
        jobs.run(OPTIONS.run)
    elif OPTIONS.film:
        with open(OPTIONS.film, "xb") as output:
            for _ in range(700):
                output.write(os.urandom(1 << 20) * 8)
    else:
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
        try:
            main(OPTIONS.quick)
        except (KeyboardInterrupt, EOFError):
            say("Stopped.")
        if FROZEN and sys.stdin.isatty():
            input("Press Enter to close this window.")
        sys.exit(bool(failed))
