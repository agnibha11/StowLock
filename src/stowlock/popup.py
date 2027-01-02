"""Shows backup progress from the background service in a small window.

The window is a separate process, so the service itself never needs a display.
"""
import contextlib
import json
import os
import subprocess
import sys
from collections import deque

from . import status
from .system import WINDOWS, command

NO_WINDOW = 3  # exit code when GTK 4 or a display is missing
_SESSION = ("DISPLAY", "WAYLAND_DISPLAY", "XAUTHORITY", "XDG_SESSION_TYPE", "XDG_CURRENT_DESKTOP")


def files(number):
    return f"{number:,} file" + ("" if number == 1 else "s")


def result_text(result):
    if not result.changed and not result.problems:
        return "Everything was already up to date"
    size = result.bytes
    for unit in ("B", "kB", "MB", "GB", "TB"):
        if size < 1000 or unit == "TB":
            break
        size /= 1000
    parts = [f"{files(result.copied)} copied ({size:.{0 if unit == 'B' else 1}f} {unit})"] if result.copied else []
    if result.moved:
        parts.append(f"{files(result.moved)} renamed")
    if result.removed:
        parts.append(f"{files(result.removed)} deleted here and kept as an older version")
    text = ", ".join(parts) or "Done"
    if result.problems:
        text += f". {attention(result.problems)}"
    return text


def attention(problems):
    return f"{files(len(problems))} need{'s' if len(problems) == 1 else ''} attention. See Reports in StowLock"


class TimeLeft:
    """How long a backup still takes, judged by its last seconds.

    Small files are copied first and take about the same time each, however small. Large ones go by their size.
    """
    RECENT, USUAL = 15, 30e6  # seconds; bytes a second, until a large file shows how fast the drive is

    def __init__(self):
        self.began, self.seen = None, deque()

    def update(self, state, now):
        """Seconds, or None while it is too early to say."""
        self.began = now if self.began is None else self.began
        self.seen.append((now, state["number"], state["done"]))
        while len(self.seen) > 2 and self.seen[1][0] <= now - self.RECENT:
            self.seen.popleft()
        spent, files, size = (new - old for new, old in zip(self.seen[-1], self.seen[0]))
        if now - self.began < 5 or spent <= 0 or not (files or size):
            return None
        rest = state["total"] - state["done"]
        if size >= files * 4e6:
            return rest * spent / size
        more = state["count"] - state["number"] + 1
        return more * spent / files + max(0, rest - more * size / files) / max(self.USUAL, size / spent)


def _environment():
    # The service can start before the desktop, so ask systemd for today's display.
    env = {**os.environ, "PYTHONPATH": os.path.dirname(os.path.dirname(os.path.abspath(__file__)))}
    if env.get("DISPLAY") or env.get("WAYLAND_DISPLAY"):
        return env
    try:
        listing = subprocess.run(["systemctl", "--user", "show-environment"],
                                 capture_output=True, text=True, timeout=5).stdout
    except (OSError, subprocess.SubprocessError):
        listing = ""
    for line in listing.splitlines():
        name, _, value = line.partition("=")
        if name in _SESSION:
            env[name] = value
    return env


def open_window(token=None):
    """Open StowLock on the desktop. False when that is not possible.

    token comes from a click in another window, and lets the desktop put this one in front.
    """
    if WINDOWS:
        from .windows import service
        service.start("--arrived")
        return True
    try:
        import gi
        gi.require_version("Gtk", "4.0")
        gi.require_version("Adw", "1")
    except (ImportError, ValueError):
        return False
    env = _environment()
    if token:
        env.update(XDG_ACTIVATION_TOKEN=token, DESKTOP_STARTUP_ID=token)
    passed = [f"--setenv={name}={env[name]}" for name in (*_SESSION, "PYTHONPATH", "XDG_ACTIVATION_TOKEN", "DESKTOP_STARTUP_ID")
              if env.get(name)]
    try:
        # Its own unit: stopping the service must not close it, nor slow its work down.
        return not subprocess.run(
            ["systemd-run", "--user", "--collect", "--quiet", "--working-directory=/", *passed, sys.executable, "-m", "stowlock", "gui"],
            capture_output=True, timeout=10).returncode
    except (OSError, subprocess.SubprocessError):
        return False


class Popup:
    """Opens when first needed, unless the main window shows the progress. Closing it never disturbs the backup."""
    shown = None  # the newest one, which may still show its result

    def __init__(self, name, drive, eager=True, missing=lambda: None):
        self.name, self.drive, self.eager, self.missing = name, drive, eager, missing
        self.process, self.decided = None, False
        self.report = status.throttled(self._progress)

    def _progress(self, state):
        if not self.decided and (self.eager or state["phase"] == "copy"):
            self.decided = True
            if not status.window_shown():
                self._open()
        self._send(state)

    def _open(self):
        if Popup.shown:
            Popup.shown.dismiss()
        Popup.shown = self
        try:
            self.process = subprocess.Popen(
                command("--progress", self.name, self.drive) if WINDOWS else
                [sys.executable, "-m", "stowlock.gui.progress", self.name, self.drive],
                stdin=subprocess.PIPE, env=None if WINDOWS else _environment(), cwd=os.path.abspath(os.sep))
            os.set_blocking(self.process.stdin.fileno(), False)
        except OSError:
            self.process = None

    def _send(self, state):
        if self.process is None:
            return
        if self.missing and self.process.poll() == NO_WINDOW:
            self.missing()
            self.missing = None
        line = json.dumps({**state, "name": state.get("name", "")[-200:]}).encode() + b"\n"
        try:
            os.write(self.process.stdin.fileno(), line)  # below PIPE_BUF, so all or nothing
        except OSError:
            pass  # closed by the user, or too slow to keep up

    def dismiss(self):
        if self.process is not None and self.process.poll() is None:
            self.process.terminate()
            with contextlib.suppress(subprocess.TimeoutExpired):
                self.process.wait(5)

    def finish(self, ok, text):
        self._send({"phase": "done", "ok": ok, "text": text[:600]})
        self.close()

    def close(self):
        if self.process is not None:
            try:
                self.process.stdin.close()
            except OSError:
                pass
