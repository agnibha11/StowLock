"""Keeps the computer from going to sleep while files are copied."""
import contextlib
import ctypes
import glob
import os
import subprocess

from . import config
from .system import WINDOWS


def on_battery(folder="/sys/class/power_supply"):
    """True only for a laptop that is not plugged in."""
    if WINDOWS:
        from .windows import api
        state = (ctypes.c_ubyte * 12)()
        return bool(api.kernel32.GetSystemPowerStatus(state)) and state[0] == 0
    supplies = []
    for path in glob.glob(os.path.join(folder, "*")):
        try:
            with open(os.path.join(path, "type")) as file:
                kind = file.read().strip()
            if kind in ("Mains", "USB"):
                with open(os.path.join(path, "online")) as file:
                    supplies.append(file.read().strip())
        except OSError:
            continue
    return bool(supplies) and not any(s not in ("", "0") for s in supplies)


@contextlib.contextmanager
def awake(name):
    """Hold off sleep. On battery the computer's own settings decide."""
    guard = None
    wanted = config.load()["keep_awake"] and not on_battery()
    if WINDOWS:
        from .windows import api
        try:
            # Ends with this thread, so the hold is gone even if StowLock is killed.
            api.kernel32.SetThreadExecutionState(0x80000001 if wanted else 0x80000000)
            yield
        finally:
            api.kernel32.SetThreadExecutionState(0x80000000)
        return
    if wanted:
        try:
            # cat ends with its input, so the hold is gone even if StowLock is killed.
            guard = subprocess.Popen(
                ["systemd-inhibit", "--what=sleep:idle", "--who=StowLock", f"--why={name}",
                 "--mode=block", "cat"],
                stdin=subprocess.PIPE, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        except OSError:
            pass  # no systemd, for example in a container
    try:
        yield
    finally:
        if guard:
            guard.stdin.close()
            try:
                guard.wait(5)
            except subprocess.TimeoutExpired:
                guard.terminate()
