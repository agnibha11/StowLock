"""The small differences between Ubuntu and Windows that several parts share."""
import os
import re
import sys
import time

WINDOWS = os.name == "nt"

if WINDOWS:
    import msvcrt
else:
    import fcntl


def lock(file, wait=True):
    """Hold an open file for this program only, until it is closed."""
    if not WINDOWS:
        fcntl.flock(file, fcntl.LOCK_EX | (0 if wait else fcntl.LOCK_NB))
        return
    while True:
        try:
            file.seek(0)
            msvcrt.locking(file.fileno(), msvcrt.LK_NBLCK, 1)
            return
        except OSError:
            if not wait:
                raise BlockingIOError("in use") from None
            time.sleep(0.05)


def patient(action, *args):
    """Windows refuses to touch a file while a virus scanner or another program reads it."""
    for pause in (0.02, 0.05, 0.1, 0.2, 0.4, 0.8) if WINDOWS else ():
        try:
            return action(*args)
        except PermissionError:
            time.sleep(pause)
    return action(*args)


def reading(path):
    """Open a file to read it, as a file descriptor."""
    if not WINDOWS:
        return os.open(path, os.O_RDONLY | os.O_NOFOLLOW)  # it must not turn into a link after we looked at it
    from .windows import api
    # Python's own way would keep other programs from saving or deleting the file meanwhile.
    file = api.Device(path, api.READ, share=7)
    number = msvcrt.open_osfhandle(file.handle, os.O_RDONLY | os.O_BINARY | os.O_NOINHERIT)
    file.handle = None  # closing the number closes it
    return number


def set_date(path, changed):
    """Set when a file was last changed, in nanoseconds since 1970."""
    if not WINDOWS:
        os.utime(path, ns=(changed, changed))
        return
    from .windows import api
    try:
        api.set_date(path, changed)
    except OSError as error:
        if error.winerror != 87:
            raise
        # FAT and exFAT know the years 1980 to 2107. Files out of a ZIP are often dated 1970.
        api.set_date(path, min(max(changed, 315_619_200 * 10**9), 4_354_732_800 * 10**9))


def long(path):
    """Windows needs a special spelling for paths of more than 260 letters."""
    if not WINDOWS or path.startswith("\\\\?\\"):
        return path
    path = os.path.abspath(path)
    return "\\\\?\\UNC\\" + path[2:] if path.startswith("\\\\") else "\\\\?\\" + path


def short(path):
    """The usual spelling of a path, for showing it."""
    if path.startswith("\\\\?\\UNC\\"):
        return "\\\\" + path[8:]
    return path[4:] if path.startswith("\\\\?\\") else path


def clean(text):
    """File names can hold bytes that are not text; windows and notifications only accept valid text. Some hidden
    characters turn the letters after them around, so that a program could look like a picture."""
    return re.sub("[\0\u202a-\u202e\u2066-\u2069]", "?", str(text).encode(errors="replace").decode())


def inside(path, folder):
    """Whether a path is a folder itself or somewhere in it."""
    path, folder = (os.path.normcase(p).rstrip(os.sep) + os.sep for p in (path, folder))
    return path.startswith(folder)


def command(*args):
    """How to start StowLock again as another program."""
    if getattr(sys, "frozen", False):
        return [sys.executable, *args]
    return [sys.executable, "-m", "stowlock.windows" if WINDOWS else "stowlock", *args]
