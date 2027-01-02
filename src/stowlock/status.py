"""What StowLock's programs tell each other: how far a backup is, whether the window is on the screen, and its end.

Each note is kept by the program that wrote it. After a crash nobody holds it any more, and it counts for nothing.
"""
import contextlib
import json
import os
import time

from . import config, system

OFTEN = 0.25  # seconds between two notes about a backup


def _place(name=""):
    return os.path.join(config.state_dir(), "running", name)


def throttled(send, every=0.2):
    """Pass on at most a few reports a second, and always a change of phase."""
    last = [0.0, None]

    def report(state):
        now = time.monotonic()
        if state["phase"] != last[1] or now - last[0] >= every:
            last[:] = now, state["phase"]
            send(state)
    return report


class Note:
    def __init__(self, name):
        os.makedirs(_place(), mode=0o700, exist_ok=True)
        self.path, self.file = _place(name + ".json"), open(_place(name + ".lock"), "w")
        for last in (False,) * 20 + (True,):  # another program may be looking at it at this moment
            try:
                system.lock(self.file, wait=False)
                break
            except BlockingIOError:
                if last:
                    self.file.close()
                    raise
                time.sleep(0.01)

    def write(self, state):
        """Nothing that goes wrong here may stop a backup."""
        with contextlib.suppress(OSError):
            with open(self.path + ".new", "w", encoding="utf-8") as file:
                json.dump(state, file)
            system.patient(os.replace, self.path + ".new", self.path)

    def close(self):
        with contextlib.suppress(OSError):
            system.patient(os.unlink, self.path)
        self.file.close()


def _held(name, looks=1):
    """Whether a program holds this note. Two that look at the same moment are in each other's way, so look again."""
    for _ in range(looks):
        try:
            with open(_place(name + ".lock")) as file:
                system.lock(file, wait=False)
            return False
        except BlockingIOError:
            time.sleep(0.01 if looks > 1 else 0)
        except OSError:
            return False
    return True


@contextlib.contextmanager
def sharing(job, quiet=False, doing="Backing up"):
    """Gives a function that lets every program know how far this job is."""
    note = None
    with contextlib.suppress(OSError):
        note = Note(job["id"])
    try:
        yield throttled(lambda state: note.write({**state, "title": job["name"], "drive": job["drive_label"],
                                                  "quiet": quiet, "doing": doing}), OFTEN) if note else lambda state: None
    finally:
        if note:
            note.close()


def running():
    """{job: how far it is} for the backups of all programs."""
    found = {}
    try:
        names = [n[:-5] for n in os.listdir(_place()) if n.endswith(".json")]
    except OSError:
        return found
    for name in names:
        if _held(name):
            with contextlib.suppress(OSError, ValueError):
                with open(system.reading(_place(name + ".json")), encoding="utf-8") as file:
                    found[name] = json.load(file)
    return found


class Window:
    """Tells the other programs while the main window is on the screen, as it shows the progress then."""

    def __init__(self):
        self.note = None

    def show(self, on):
        if on and not self.note:
            with contextlib.suppress(OSError):
                self.note = Note("window")
        elif not on and self.note:
            self.note.close()
            self.note = None


def window_shown():
    return _held("window", 3)


def leave(drives):
    """The user has exited StowLock. Nothing starts by itself on these drives until they are connected again
    or the main window opens."""
    path = _place("closed")
    with contextlib.suppress(OSError):
        if not drives:
            with contextlib.suppress(FileNotFoundError):
                system.patient(os.unlink, path)
            return
        os.makedirs(_place(), mode=0o700, exist_ok=True)
        with open(path + ".new", "w", encoding="utf-8") as file:
            json.dump(sorted(drives), file)
        system.patient(os.replace, path + ".new", path)


def left():
    """The drives that were connected when the user exited StowLock."""
    try:
        with open(system.reading(_place("closed")), encoding="utf-8") as file:
            return set(json.load(file))
    except (OSError, ValueError, TypeError):
        return set()
