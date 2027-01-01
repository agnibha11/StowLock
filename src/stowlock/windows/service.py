"""The background program on Windows: starts with the user's session, and can tell them things."""
import contextlib
import ctypes
import os
import subprocess
import sys
import threading
import time
import winreg
from ctypes import wintypes as w

from .. import config, system
from . import api

RUNNING, SHOW = "Local\\StowLock-background", "Local\\StowLock-show"
RUN = r"Software\Microsoft\Windows\CurrentVersion\Run"


def _event(name, existing=False):
    if existing:
        return api.kernel32.OpenEventW(0x100002, False, name)
    handle = api.kernel32.CreateEventW(None, name == RUNNING, False, name)
    return handle, ctypes.get_last_error() == 183  # it was there already


def signal(name):
    """Wake another StowLock program. False when there is none."""
    handle = _event(name, existing=True)
    if not handle:
        return False
    ctypes.windll.user32.AllowSetForegroundWindow(w.DWORD(-1 & 0xFFFFFFFF))
    api.kernel32.SetEvent(handle)
    api.kernel32.CloseHandle(handle)
    return True


def state():
    handle = _event(RUNNING, existing=True)
    if handle:
        api.kernel32.CloseHandle(handle)
    return "active" if handle else "inactive"


def start(*args):
    """Start StowLock again, on its own."""
    subprocess.Popen(system.command(*args), close_fds=True, creationflags=0x00000008 | 0x00000200,
                     stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)


def _wait(wanted, seconds=15):
    end = time.monotonic() + seconds
    while state() != wanted:
        if time.monotonic() > end:
            raise OSError("the background program did not " + ("start" if wanted == "active" else "stop"))
        time.sleep(0.1)


def switch(on):
    with winreg.CreateKey(winreg.HKEY_CURRENT_USER, RUN) as key:
        if on:
            winreg.SetValueEx(key, "StowLock", 0, winreg.REG_SZ,
                              subprocess.list2cmdline(system.command("--background")))
        else:
            with contextlib.suppress(FileNotFoundError):
                winreg.DeleteValue(key, "StowLock")
    if on and state() != "active":
        start("--background")
    elif not on:
        signal(RUNNING)
    _wait("active" if on else "inactive")


def stop():
    """Only for now: it starts again with the next session."""
    signal(RUNNING)
    _wait("inactive")


def _others(path):
    """Other running programs that were started from this file: {number: open handle}."""
    numbers, size = (w.DWORD * 8192)(), w.DWORD()
    api.kernel32.K32EnumProcesses(numbers, ctypes.sizeof(numbers), ctypes.byref(size))
    found, name = {}, ctypes.create_unicode_buffer(32768)
    for number in set(numbers[:size.value // 4]) - {0, os.getpid()}:
        handle, room = api.kernel32.OpenProcess(0x101000, False, number), w.DWORD(len(name))  # its name, and its end
        if handle and api.kernel32.QueryFullProcessImageNameW(handle, 0, name, ctypes.byref(room)) and \
                os.path.normcase(name.value) == os.path.normcase(os.path.abspath(path)):
            found[number] = handle
        elif handle:
            api.kernel32.CloseHandle(handle)
    return found


def quit_all(path, seconds=15):
    """Close StowLock's windows and wait for all of its programs, as they keep its files in use.
    False when one is still there."""
    others, user32 = _others(path), ctypes.WinDLL("user32")
    user32.PostMessageW.argtypes = (w.HWND, w.UINT, w.WPARAM, w.LPARAM)

    def each(window, _):
        owner = w.DWORD()
        user32.GetWindowThreadProcessId(w.HWND(window), ctypes.byref(owner))
        if owner.value in others and user32.IsWindowVisible(w.HWND(window)):
            user32.PostMessageW(window, 0x10, 0, 0)  # as if someone clicked on its X
        return True
    user32.EnumWindows(ctypes.WINFUNCTYPE(w.BOOL, w.HWND, w.LPARAM)(each), 0)
    end, gone = time.monotonic() + seconds, True
    for handle in others.values():
        left = max(0, int((end - time.monotonic()) * 1000))
        gone = api.kernel32.WaitForSingleObject(handle, left) == 0 and gone
        api.kernel32.CloseHandle(handle)
    return gone


class Stop:
    """Becomes true when the background program should end. Also keeps a second one from running."""

    def __init__(self):
        self.handle, self.second = _event(RUNNING)
        api.kernel32.SetPriorityClass(api.kernel32.GetCurrentProcess(), 0x4000)  # below normal

    def wait(self, seconds):
        return api.kernel32.WaitForSingleObject(self.handle, int(seconds * 1000)) == 0

    def close(self):
        api.kernel32.CloseHandle(self.handle)


def log_to_file():
    """A program without a console has nowhere to write its problems."""
    os.makedirs(config.state_dir(), exist_ok=True)
    sys.stdout = sys.stderr = open(os.path.join(config.state_dir(), "background.log"), "w", encoding="utf-8",
                                   errors="backslashreplace", buffering=1)


def when_shown(run):
    """Call run() whenever StowLock is started again while its window is open. False if one is open already."""
    handle, second = _event(SHOW)
    if second:
        api.kernel32.CloseHandle(handle)
        return not signal(SHOW)

    def listen():
        while api.kernel32.WaitForSingleObject(handle, 0xFFFFFFFF) == 0:
            run()
    threading.Thread(target=listen, daemon=True).start()
    return True


def lift():
    """Put StowLock's window above the others, without taking the keyboard from anyone."""
    user32 = ctypes.WinDLL("user32")
    user32.SetWindowPos.argtypes = (w.HWND, w.HWND, *[ctypes.c_int] * 4, w.UINT)

    def each(window, _):
        owner = w.DWORD()
        user32.GetWindowThreadProcessId(w.HWND(window), ctypes.byref(owner))
        if owner.value == os.getpid() and user32.IsWindowVisible(w.HWND(window)):
            for place in (-1, -2):  # above everything, then an ordinary window again
                user32.SetWindowPos(window, w.HWND(place), 0, 0, 0, 0, 0x13)
        return True
    user32.EnumWindows(ctypes.WINFUNCTYPE(w.BOOL, w.HWND, w.LPARAM)(each), 0)


# ---------- messages in the corner of the screen ----------

_Procedure = ctypes.WINFUNCTYPE(ctypes.c_ssize_t, w.HWND, w.UINT, w.WPARAM, w.LPARAM)
CLICKED, GONE = 0x405, (0x403, 0x404)
CALLBACK = 0x8001


class _Class(ctypes.Structure):
    _fields_ = [("style", w.UINT), ("procedure", _Procedure), ("extra", ctypes.c_int), ("window_extra", ctypes.c_int),
                ("instance", w.HINSTANCE), ("icon", w.HANDLE), ("cursor", w.HANDLE), ("background", w.HANDLE),
                ("menu", w.LPCWSTR), ("name", w.LPCWSTR)]


class _Notice(ctypes.Structure):
    _fields_ = [("size", w.DWORD), ("window", w.HWND), ("number", w.UINT), ("flags", w.UINT), ("callback", w.UINT),
                ("icon", w.HICON), ("tip", w.WCHAR * 128), ("state", w.DWORD), ("state_mask", w.DWORD),
                ("text", w.WCHAR * 256), ("version", w.UINT), ("title", w.WCHAR * 64), ("info_flags", w.DWORD),
                ("guid", ctypes.c_ubyte * 16), ("balloon", w.HICON)]


def notify(title, text, seconds=12, clicked=None):
    """Show a message. Clicking it opens StowLock."""
    shown = threading.Event()
    threading.Thread(target=_notice, args=(title, text, seconds, clicked or start, shown), daemon=True).start()
    return shown.wait(3)


def _first(text, room):
    """The start of a text. Windows counts many signs as two, such as 😀, and takes no longer one at all."""
    return text.encode("utf-16-le", "surrogatepass")[:room * 2].decode("utf-16-le", "ignore")


def _notice(title, text, seconds, clicked, shown):
    user32, shell32 = ctypes.WinDLL("user32"), ctypes.WinDLL("shell32")
    user32.DefWindowProcW.argtypes = (w.HWND, w.UINT, w.WPARAM, w.LPARAM)
    user32.DefWindowProcW.restype = ctypes.c_ssize_t
    user32.CreateWindowExW.restype, user32.CreateWindowExW.argtypes = w.HWND, (
        w.DWORD, w.LPCWSTR, w.LPCWSTR, w.DWORD, *[ctypes.c_int] * 4, w.HWND, w.HMENU, w.HINSTANCE, ctypes.c_void_p)
    user32.DestroyWindow.argtypes, user32.UnregisterClassW.argtypes = (w.HWND,), (w.LPCWSTR, w.HINSTANCE)
    user32.LoadIconW.restype, user32.LoadIconW.argtypes = w.HICON, (w.HINSTANCE, ctypes.c_void_p)
    shell32.ExtractIconW.restype, shell32.ExtractIconW.argtypes = w.HICON, (w.HINSTANCE, w.LPCWSTR, w.UINT)
    over = []

    def procedure(window, message, a, b):
        if message == CALLBACK and b & 0xFFFF == CLICKED:
            over.append(1)
            clicked()
        elif message == CALLBACK and b & 0xFFFF in GONE:
            over.append(1)
        return user32.DefWindowProcW(window, message, a, b)
    instance, name = api.kernel32.GetModuleHandleW(None), f"StowLock{time.monotonic_ns()}"
    made = _Class(procedure=_Procedure(procedure), instance=instance, name=name)
    user32.RegisterClassW(ctypes.byref(made))
    window = user32.CreateWindowExW(0, name, "StowLock", 0, 0, 0, 0, 0, None, None, instance, None)
    icon = shell32.ExtractIconW(instance, sys.executable, 0) or user32.LoadIconW(None, 32512)
    notice = _Notice(ctypes.sizeof(_Notice), window, 1, 0x1 | 0x2 | 0x4 | 0x10, CALLBACK, icon, "StowLock", 0, 0,
                     _first(text, 255), 0, _first(title, 63), 0)
    if shell32.Shell_NotifyIconW(0, ctypes.byref(notice)):
        shown.set()
    message, end = w.MSG(), time.monotonic() + seconds
    while not over and time.monotonic() < end:
        while user32.PeekMessageW(ctypes.byref(message), None, 0, 0, 1):
            user32.DispatchMessageW(ctypes.byref(message))
        time.sleep(0.05)
    shell32.Shell_NotifyIconW(2, ctypes.byref(notice))
    user32.DestroyWindow(window)
    user32.UnregisterClassW(name, instance)
