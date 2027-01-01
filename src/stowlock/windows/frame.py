"""Gives StowLock's windows the animations of Windows for minimizing, maximizing and restoring.

Windows only animates windows that have a title bar of its own. GTK draws the title bar itself and
tells Windows that there is none. So the window gets one for the moment in which its state changes.
It never becomes visible, as the contents keep covering the whole window. To leave it on does not
work: GTK would take it into account and compute wrong sizes.
"""
import atexit
import ctypes
from ctypes import wintypes as w

from . import api

CAPTION, STYLE = 0xC00000, -16
MIN_MAX, CALCULATE, DESTROYED = 1, 0x83, 0x82
PAINT = (0x85, 0xAE, 0xAF)  # messages that ask for a frame or title bar to be painted
NUMBER, SIGNED = ctypes.c_size_t, ctypes.c_ssize_t

if hasattr(ctypes, "WINFUNCTYPE"):
    _Hook = ctypes.WINFUNCTYPE(SIGNED, ctypes.c_int, NUMBER, SIGNED)
    _Messages = ctypes.WINFUNCTYPE(SIGNED, w.HWND, w.UINT, NUMBER, SIGNED, NUMBER, NUMBER)
    user32 = api._library("user32", {
        "SetWindowsHookExW": (w.HANDLE, ctypes.c_int, _Hook, w.HANDLE, w.DWORD),
        "UnhookWindowsHookEx": (w.BOOL, w.HANDLE),
        "CallNextHookEx": (SIGNED, w.HANDLE, ctypes.c_int, NUMBER, SIGNED),
        "GetWindowLongW": (w.LONG, w.HWND, ctypes.c_int),
        "SetWindowLongW": (w.LONG, w.HWND, ctypes.c_int, w.LONG),
        "GetClassNameW": (ctypes.c_int, w.HWND, w.LPWSTR, ctypes.c_int),
        "IsWindow": (w.BOOL, w.HWND),
    })
    comctl32 = api._library("comctl32", {
        "SetWindowSubclass": (w.BOOL, w.HWND, _Messages, NUMBER, NUMBER),
        "RemoveWindowSubclass": (w.BOOL, w.HWND, _Messages, NUMBER),
        "DefSubclassProc": (SIGNED, w.HWND, w.UINT, NUMBER, SIGNED),
    })
    dwmapi = api._library("dwmapi", {"DwmSetWindowAttribute": (w.LONG, w.HWND, w.DWORD, ctypes.c_void_p, w.DWORD)})


def caption(hwnd, on):
    style = user32.GetWindowLongW(hwnd, STYLE)
    user32.SetWindowLongW(hwnd, STYLE, style | CAPTION if on else style & ~CAPTION)


def _is_ours(hwnd):
    name = ctypes.create_unicode_buffer(40)
    user32.GetClassNameW(hwnd, name, 40)
    return name.value == "gdkSurfaceToplevel" and not user32.GetWindowLongW(hwnd, STYLE) & CAPTION


def _answer(hwnd, message, one, two, *_):
    if message == CALCULATE and one or message in PAINT:
        return 0  # the contents cover the whole window, so there is nothing around them to paint
    if message == DESTROYED:
        comctl32.RemoveWindowSubclass(hwnd, _messages, 1)
    return comctl32.DefSubclassProc(hwnd, message, one, two)


def _changed(hwnd):
    if user32.IsWindow(hwnd):
        caption(hwnd, False)
        comctl32.RemoveWindowSubclass(hwnd, _messages, 1)


def animate(soon):
    """For all windows of this thread. soon(run) runs something once the window has changed."""
    if animate.hook:
        return

    def changing(code, one, two):
        if code == MIN_MAX and _is_ours(one) and comctl32.SetWindowSubclass(one, _messages, 1, 0):
            for attribute in (2, 33):  # no shadow and no round corners from Windows, as GTK draws them
                dwmapi.DwmSetWindowAttribute(one, attribute, ctypes.byref(w.DWORD(1)), 4)
            caption(one, True)
            soon(lambda: _changed(one))
        return user32.CallNextHookEx(None, code, one, two)
    animate.changing = _Hook(changing)  # Windows keeps only the address, so Python must keep the rest
    animate.hook = user32.SetWindowsHookExW(5, animate.changing, None, api.kernel32.GetCurrentThreadId())
    atexit.register(user32.UnhookWindowsHookEx, animate.hook)


animate.hook = None
if hasattr(ctypes, "WINFUNCTYPE"):
    _messages = _Messages(_answer)
