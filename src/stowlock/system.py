"""The small differences between Ubuntu and Windows that several parts share."""
import os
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


def long(path):
    """Windows needs a special spelling for paths of more than 260 letters."""
    if not WINDOWS or path.startswith("\\\\?\\"):
        return path
    path = os.path.abspath(path).replace("/", "\\")
    return "\\\\?\\UNC\\" + path[2:] if path.startswith("\\\\") else "\\\\?\\" + path


def short(path):
    """The usual spelling of a path, for showing it."""
    if path.startswith("\\\\?\\UNC\\"):
        return "\\\\" + path[8:]
    return path[4:] if path.startswith("\\\\?\\") else path


def inside(path, folder):
    """Whether a path is a folder itself or somewhere in it."""
    path, folder = (os.path.normcase(p).rstrip(os.sep) + os.sep for p in (path, folder))
    return path.startswith(folder)


def command(*args):
    """How to start StowLock again as another program."""
    if getattr(sys, "frozen", False):
        return [sys.executable, *args]
    return [sys.executable, "-m", "stowlock.windows" if WINDOWS else "stowlock", *args]
