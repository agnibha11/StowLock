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

from .. import config, status, system
from . import api

RUNNING, SHOW, LEAVE = (f"Local\\StowLock-{name}" for name in ("background", "show", "leave"))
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
    ctypes.windll.user32.AllowSetForegroundWindow(w.DWORD(-1 & 0xFFFFFFFF))  # the other one may come to the front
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


def stop(seconds=10):
    """Close everything, only for now: the background program starts again with the next session."""
    signal(LEAVE)
    signal(RUNNING)
    _wait("inactive")
    end = time.monotonic() + seconds
    while window_open() and time.monotonic() < end:
        time.sleep(0.1)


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
    others = _others(path)
    signal(LEAVE)  # the main window, which would first ask when something is being copied
    for window in _windows_of(others):
        user32.PostMessageW(window, CLOSE, 0, 0)  # as if someone clicked on its X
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


def listen(name, run):
    """Call run() whenever another StowLock program signals this name. False if one listens already."""
    handle, second = _event(name)
    if second:
        api.kernel32.CloseHandle(handle)
        return False

    def wait():
        while api.kernel32.WaitForSingleObject(handle, 0xFFFFFFFF) == 0:
            run()
    threading.Thread(target=wait, daemon=True).start()
    return True


def when_shown(run):
    """Call run() whenever StowLock is started again while its window is open. False if one is open already."""
    return listen(SHOW, run) or not signal(SHOW)


def window_open():
    """Whether the main window is there, on the screen or next to the clock."""
    handle = _event(SHOW, existing=True)
    if handle:
        api.kernel32.CloseHandle(handle)
    return bool(handle)


def reveal():
    """Bring the main window back, or open it."""
    signal(SHOW) or start()


def _windows_of(programs):
    """The windows of these programs that are on the screen or the taskbar."""
    found = []

    def each(window, _):
        owner = w.DWORD()
        user32.GetWindowThreadProcessId(window, ctypes.byref(owner))
        if owner.value in programs and user32.IsWindowVisible(window):
            found.append(window)
        return True
    user32.EnumWindows(_Each(each), 0)
    return found


def lift():
    """Put StowLock's window above the others, without taking the keyboard from anyone."""
    for window in _windows_of([os.getpid()]):
        for place in (-1, -2):  # above everything, then an ordinary window again
            user32.SetWindowPos(window, place, 0, 0, 0, 0, 0x13)


def tuck_away():
    """Take this program's minimized windows off the taskbar. Returns what bring_back() needs."""
    found = [window for window in _windows_of([os.getpid()]) if user32.IsIconic(window)]
    for window in found:
        user32.ShowWindow(window, 0)
    return found


def bring_back(windows):
    for window in windows:
        user32.ShowWindow(window, 9)
        user32.SetForegroundWindow(window)
    lift()


# ---------- next to the clock ----------

_Procedure = ctypes.WINFUNCTYPE(ctypes.c_ssize_t, w.HWND, w.UINT, w.WPARAM, w.LPARAM)
_Each = ctypes.WINFUNCTYPE(w.BOOL, w.HWND, w.LPARAM)
ADD, CHANGE, REMOVE = 0, 1, 2
CALLBACK, LEFT, RIGHT, CLICKED, GONE = 0x8001, 0x202, 0x205, 0x405, (0x403, 0x404)
COMMAND, CLOSE, OPEN, EXIT = 0x111, 0x10, 1, 2


class _Class(ctypes.Structure):
    _fields_ = [("style", w.UINT), ("procedure", _Procedure), ("extra", ctypes.c_int), ("window_extra", ctypes.c_int),
                ("instance", w.HINSTANCE), ("icon", w.HANDLE), ("cursor", w.HANDLE), ("background", w.HANDLE),
                ("menu", w.LPCWSTR), ("name", w.LPCWSTR)]


class _Notice(ctypes.Structure):
    _fields_ = [("size", w.DWORD), ("window", w.HWND), ("number", w.UINT), ("flags", w.UINT), ("callback", w.UINT),
                ("icon", w.HICON), ("tip", w.WCHAR * 128), ("state", w.DWORD), ("state_mask", w.DWORD),
                ("text", w.WCHAR * 256), ("version", w.UINT), ("title", w.WCHAR * 64), ("info_flags", w.DWORD),
                ("guid", ctypes.c_ubyte * 16), ("balloon", w.HICON)]


user32 = api._library("user32", {
    "EnumWindows": (w.BOOL, _Each, w.LPARAM),
    "GetWindowThreadProcessId": (w.DWORD, w.HWND, ctypes.c_void_p),
    "IsWindowVisible": (w.BOOL, w.HWND),
    "IsIconic": (w.BOOL, w.HWND),
    "ShowWindow": (w.BOOL, w.HWND, ctypes.c_int),
    "SetForegroundWindow": (w.BOOL, w.HWND),
    "SetWindowPos": (w.BOOL, w.HWND, w.HWND, *[ctypes.c_int] * 4, w.UINT),
    "PostMessageW": (w.BOOL, w.HWND, w.UINT, w.WPARAM, w.LPARAM),
    "DefWindowProcW": (ctypes.c_ssize_t, w.HWND, w.UINT, w.WPARAM, w.LPARAM),
    "RegisterClassW": (w.ATOM, ctypes.c_void_p),
    "UnregisterClassW": (w.BOOL, w.LPCWSTR, w.HINSTANCE),
    "RegisterWindowMessageW": (w.UINT, w.LPCWSTR),
    "CreateWindowExW": (w.HWND, w.DWORD, w.LPCWSTR, w.LPCWSTR, w.DWORD, *[ctypes.c_int] * 4, w.HWND, w.HMENU,
                        w.HINSTANCE, ctypes.c_void_p),
    "DestroyWindow": (w.BOOL, w.HWND),
    "LoadIconW": (w.HICON, w.HINSTANCE, ctypes.c_void_p),
    "GetMessageW": (w.BOOL, ctypes.c_void_p, w.HWND, w.UINT, w.UINT),
    "PeekMessageW": (w.BOOL, ctypes.c_void_p, w.HWND, w.UINT, w.UINT, w.UINT),
    "DispatchMessageW": (ctypes.c_ssize_t, ctypes.c_void_p),
    "PostQuitMessage": (None, ctypes.c_int),
    "CreatePopupMenu": (w.HMENU,),
    "AppendMenuW": (w.BOOL, w.HMENU, w.UINT, ctypes.c_size_t, w.LPCWSTR),
    "SetMenuDefaultItem": (w.BOOL, w.HMENU, w.UINT, w.UINT),
    "TrackPopupMenu": (w.BOOL, w.HMENU, w.UINT, *[ctypes.c_int] * 3, w.HWND, ctypes.c_void_p),
    "DestroyMenu": (w.BOOL, w.HMENU),
    "GetCursorPos": (w.BOOL, ctypes.c_void_p),
})
shell32 = api._library("shell32", {
    "ExtractIconW": (w.HICON, w.HINSTANCE, w.LPCWSTR, w.UINT),
    "Shell_NotifyIconW": (w.BOOL, w.DWORD, ctypes.c_void_p),
})


@contextlib.contextmanager
def _unseen(procedure):
    """A window nobody sees, for the messages about an icon. Gives the window and StowLock's icon."""
    instance, name = api.kernel32.GetModuleHandleW(None), f"StowLock{time.monotonic_ns()}"
    made = _Class(procedure=_Procedure(procedure), instance=instance, name=name)
    user32.RegisterClassW(ctypes.byref(made))
    window = user32.CreateWindowExW(0, name, "StowLock", 0, 0, 0, 0, 0, None, None, instance, None)
    icon = shell32.ExtractIconW(instance, sys.executable, 0) or user32.LoadIconW(None, 32512)
    try:
        yield window, icon
    finally:
        user32.DestroyWindow(window)
        user32.UnregisterClassW(name, instance)


def _icon(action, window, flags, icon=None, title="", text=""):
    return bool(shell32.Shell_NotifyIconW(action, ctypes.byref(_Notice(
        ctypes.sizeof(_Notice), window, 1, flags, CALLBACK, icon, "StowLock", 0, 0, _first(text, 255), 0,
        _first(title, 63), 0))))


def _first(text, room):
    """The start of a text. Windows counts many signs as two, such as 😀, and takes no longer one at all."""
    return text.encode("utf-16-le", "surrogatepass")[:room * 2].decode("utf-16-le", "ignore")


class Tray:
    """StowLock's icon. A click opens the window, and a right click shows a menu with Exit."""

    def __init__(self):
        self.window, self.thread = None, None
        self.leave = lambda: None  # what Exit does before the main window goes away

    def show(self, on):
        if on and not self.thread:
            ready = threading.Event()
            self.thread = threading.Thread(target=self._serve, args=(ready,), daemon=True)
            self.thread.start()
            ready.wait(5)
        elif not on and self.thread:
            user32.PostMessageW(self.window, CLOSE, 0, 0)
            self.thread.join(5)
            self.thread = None

    def tell(self, title, text):
        """Show a message at the icon. False while there is none."""
        return bool(self.thread and self.window) and _icon(CHANGE, self.window, 0x10, None, title, text)

    def _serve(self, ready):
        again = user32.RegisterWindowMessageW("TaskbarCreated")  # the taskbar was started again, without our icon

        def procedure(window, message, a, b):
            if message == CALLBACK and b & 0xFFFF in (LEFT, CLICKED):
                reveal()
            elif message == CALLBACK and b & 0xFFFF == RIGHT:
                self._menu(window)
            elif message == COMMAND and a & 0xFFFF == OPEN:
                reveal()
            elif message == COMMAND and a & 0xFFFF == EXIT:
                self.leave()
                signal(LEAVE)
            elif message == CLOSE:
                user32.PostQuitMessage(0)
                return 0
            elif message == again:
                _icon(ADD, window, 0x1 | 0x2 | 0x4, icon)
            return user32.DefWindowProcW(window, message, a, b)
        with _unseen(procedure) as (self.window, icon):
            _icon(ADD, self.window, 0x1 | 0x2 | 0x4, icon)
            ready.set()
            message = w.MSG()
            while user32.GetMessageW(ctypes.byref(message), None, 0, 0) > 0:
                user32.DispatchMessageW(ctypes.byref(message))
            _icon(REMOVE, self.window, 0)
            self.window = None

    def _menu(self, window):
        menu, place = user32.CreatePopupMenu(), w.POINT()
        user32.AppendMenuW(menu, 0, OPEN, "Open StowLock")
        user32.AppendMenuW(menu, 0, EXIT, "Stop copying and exit" if status.running() else "Exit")
        user32.SetMenuDefaultItem(menu, OPEN, 0)
        user32.GetCursorPos(ctypes.byref(place))
        user32.SetForegroundWindow(window)  # otherwise the menu would stay when someone clicks next to it
        user32.TrackPopupMenu(menu, 0x2, place.x, place.y, 0, window, None)
        user32.PostMessageW(window, 0, 0, 0)
        user32.DestroyMenu(menu)


tray = Tray()


def notify(title, text, seconds=12):
    """Show a message in the corner of the screen. Clicking it opens StowLock."""
    if tray.tell(title, text):
        return True
    shown = threading.Event()
    threading.Thread(target=_notice, args=(title, text, seconds, shown), daemon=True).start()
    return shown.wait(3)


def _notice(title, text, seconds, shown):
    """A message needs an icon, so this one only stays as long as its message."""
    over = []

    def procedure(window, message, a, b):
        if message == CALLBACK and b & 0xFFFF == CLICKED:
            over.append(1)
            reveal()
        elif message == CALLBACK and b & 0xFFFF in GONE:
            over.append(1)
        return user32.DefWindowProcW(window, message, a, b)
    with _unseen(procedure) as (window, icon):
        if _icon(ADD, window, 0x1 | 0x2 | 0x4 | 0x10, icon, title, text):
            shown.set()
        message, end = w.MSG(), time.monotonic() + seconds
        while not over and time.monotonic() < end:
            while user32.PeekMessageW(ctypes.byref(message), None, 0, 0, 1):
                user32.DispatchMessageW(ctypes.byref(message))
            time.sleep(0.05)
        _icon(REMOVE, window, 0)
