"""Start the installed StowLock.exe as a person would, and take a picture. Needs Windows:

    python tests/program_check.py SCREENSHOT_FOLDER
"""
import ctypes
import json
import os
import subprocess
import sys
import tempfile
import time
from ctypes import wintypes as w

exe, shots = os.environ["STOWLOCK_EXE"], os.path.abspath(sys.argv[1])
home = tempfile.mkdtemp(prefix="stowlock-program-")
env = {**os.environ, "XDG_CONFIG_HOME": home, "XDG_STATE_HOME": home}
for name in ("PYTHONPATH", "PYTHONHOME", "GI_TYPELIB_PATH", "XDG_DATA_DIRS", "MSYSTEM"):
    env.pop(name, None)
env["PATH"] = os.path.join(os.environ["SystemRoot"], "System32")  # nothing from the build tools
os.makedirs(shots, exist_ok=True)
user32 = ctypes.windll.user32


def windows(pid):
    found = []

    def each(window, _):
        owner, text = w.DWORD(), ctypes.create_unicode_buffer(200)
        user32.GetWindowThreadProcessId(w.HWND(window), ctypes.byref(owner))
        user32.GetWindowTextW(w.HWND(window), text, 200)
        if owner.value == pid and user32.IsWindowVisible(w.HWND(window)) and text.value:
            found.append((window, text.value))
        return True
    user32.EnumWindows(ctypes.WINFUNCTYPE(w.BOOL, w.HWND, w.LPARAM)(each), 0)
    return found


def until(check, seconds=40):
    end = time.monotonic() + seconds
    while time.monotonic() < end:
        found = check()
        if found:
            return found
        time.sleep(0.25)
    raise SystemExit(f"timed out: {check}")


def picture(name):
    subprocess.run(["powershell", "-NoProfile", "-Command", "Add-Type -AssemblyName System.Windows.Forms,System.Drawing;"
                    "$b=[System.Windows.Forms.Screen]::PrimaryScreen.Bounds;"
                    "$i=New-Object System.Drawing.Bitmap $b.Width,$b.Height;"
                    "[System.Drawing.Graphics]::FromImage($i).CopyFromScreen($b.Location,[System.Drawing.Point]::Empty,$b.Size);"
                    f"$i.Save('{shots}\\{name}.png')"], check=True)


began = time.monotonic()
window = subprocess.Popen([exe], env=env, cwd=home)
until(lambda: windows(window.pid))
print(f"window after {time.monotonic() - began:.1f} s: {windows(window.pid)}")
time.sleep(0.7)
picture("program-start")
time.sleep(2.5)
picture("program")
assert window.poll() is None
for more in ({}, {"MSYSTEM": "MINGW64"}):  # the second time as from Git Bash
    assert subprocess.run([exe], env={**env, **more}, cwd=home, timeout=40).returncode == 0
    # the window that is open is used instead
assert window.poll() is None and len(windows(window.pid)) == 1


def progress():
    program = subprocess.Popen([exe, "--progress", "My files", "One"], env=env, cwd=home, stdin=subprocess.PIPE)
    program.stdin.write(json.dumps({"phase": "look"}).encode() + b"\n")
    program.stdin.flush()
    return program


def close(program):
    user32.PostMessageW(w.HWND(windows(program.pid)[0][0]), 0x10, 0, 0)  # as with the X
    assert program.wait(20) == 0


assert progress().wait(20) == 0, "the main window shows the progress itself"
close(window)
bar = progress()
until(lambda: windows(bar.pid))
for done in (10, 35, 62):
    bar.stdin.write(json.dumps({"phase": "copy", "done": done * 10**7, "total": 10**9, "number": done, "count": 100,
                                "name": "Documents/report.pdf"}).encode() + b"\n")
    bar.stdin.flush()
    time.sleep(0.6)
picture("program-progress")
assert bar.poll() is None
window = subprocess.Popen([exe], env=env, cwd=home)
assert bar.wait(30) == 0 and until(lambda: windows(window.pid)), "it makes way for the main window"
close(window)
bar = progress()
until(lambda: windows(bar.pid))
time.sleep(1)
close(bar)
print("program check passed")
