"""Run one drive security action with administrator rights.

The window runs without them. It starts StowLock again through the Windows permission
prompt and passes the request over a private pipe, so that no password is ever part of
a command or stored in a file. Only an administrator's program can open the pipe, and
the request is sent only if that program is the one that was started.
"""
import ctypes
import io
import json
import os
import re
import secrets
import subprocess
from ctypes import wintypes as w

from .. import system
from ..opal.drive import SecurityError
from . import api

PIPE = r"\\.\pipe\StowLock-"
ROOM = 65536
PENDING, CANCELLED = 997, 1223


class _Security(ctypes.Structure):
    _fields_ = [("size", w.DWORD), ("descriptor", ctypes.c_void_p), ("inherit", w.BOOL)]


class _Execute(ctypes.Structure):
    _fields_ = [("size", w.DWORD), ("mask", w.ULONG), ("window", w.HWND), ("verb", w.LPCWSTR), ("file", w.LPCWSTR),
                ("parameters", w.LPCWSTR), ("folder", w.LPCWSTR), ("show", ctypes.c_int), ("instance", w.HINSTANCE),
                ("list", ctypes.c_void_p), ("kind", w.LPCWSTR), ("key", w.HKEY), ("hotkey", w.DWORD),
                ("icon", w.HANDLE), ("process", w.HANDLE)]


def is_administrator():
    return bool(ctypes.windll.shell32.IsUserAnAdmin())


def _pipe(name):
    """A pipe that only an elevated administrator on this computer can open."""
    advapi32 = ctypes.WinDLL("advapi32", use_last_error=True)
    convert = advapi32.ConvertStringSecurityDescriptorToSecurityDescriptorW
    convert.argtypes, convert.restype = (w.LPCWSTR, w.DWORD, ctypes.c_void_p, ctypes.c_void_p), w.BOOL
    security = _Security(ctypes.sizeof(_Security), None, False)
    if not convert("D:P(A;;GA;;;BA)", 1, ctypes.byref(security, _Security.descriptor.offset), None):
        raise api.error()
    try:
        # both ways, first of its name, overlapped; whole messages, this computer only
        pipe = api.kernel32.CreateNamedPipeW(name, 0x3 | 0x80000 | 0x40000000, 0x4 | 0x2 | 0x8, 1, ROOM, ROOM, 0,
                                             ctypes.byref(security))
    finally:
        api.kernel32.LocalFree(security.descriptor)
    if pipe == api.INVALID:
        raise api.error()
    return pipe


def _start(name):
    """Show the permission prompt and start the helper. Returns its process handle."""
    command = system.command("--security-helper", name)
    shell32, ole32, user32 = ctypes.WinDLL("shell32", use_last_error=True), ctypes.WinDLL("ole32"), ctypes.windll.user32
    shell32.ShellExecuteExW.argtypes, shell32.ShellExecuteExW.restype = (ctypes.c_void_p,), w.BOOL
    user32.GetForegroundWindow.restype = w.HWND
    ole32.CoInitializeEx(None, 0x2 | 0x4)
    try:
        # no window of its own, keep the process handle, no error boxes
        request = _Execute(ctypes.sizeof(_Execute), 0x40 | 0x100 | 0x400, user32.GetForegroundWindow(), "runas",
                           command[0], subprocess.list2cmdline(command[1:]), os.path.dirname(command[0]), 0)
        if not shell32.ShellExecuteExW(ctypes.byref(request)):
            if ctypes.get_last_error() == CANCELLED:
                raise SecurityError("administrator permission was not given")
            raise api.error()
        return request.process
    finally:
        ole32.CoUninitialize()


def _finish(pipe, process, begin, limit):
    """Wait for one pipe operation, or for the helper to end first."""
    event = api.kernel32.CreateEventW(None, True, False, None)
    state, size = api.Overlapped(event=event), w.DWORD()
    try:
        if not begin(ctypes.byref(state)) and ctypes.get_last_error() != PENDING:
            raise api.error()
        both = (w.HANDLE * 2)(event, process)
        if api.kernel32.WaitForMultipleObjects(2, both, False, limit) != 0 and \
                api.kernel32.WaitForSingleObject(event, 500) != 0:
            api.kernel32.CancelIoEx(pipe, ctypes.byref(state))
            api.kernel32.GetOverlappedResult(pipe, ctypes.byref(state), ctypes.byref(size), True)
            raise SecurityError("the security helper failed to start")
        if not api.kernel32.GetOverlappedResult(pipe, ctypes.byref(state), ctypes.byref(size), False):
            raise api.error()
        return size.value
    finally:
        api.kernel32.CloseHandle(event)


def ask(message):
    """Send one request to the helper and return its answer."""
    name, process = PIPE + secrets.token_hex(16), None
    kernel32, pipe = api.kernel32, _pipe(name)
    try:
        process = _start(name)
        _finish(pipe, process, lambda state: kernel32.ConnectNamedPipe(pipe, state) or _already(state), 60_000)
        client = w.DWORD()
        if not kernel32.GetNamedPipeClientProcessId(pipe, ctypes.byref(client)) or \
                client.value != kernel32.GetProcessId(process):
            raise SecurityError("another program answered instead of StowLock. Nothing was sent")
        data = json.dumps(message).encode()
        _finish(pipe, process, lambda state: kernel32.WriteFile(pipe, data, len(data), None, state), 10_000)
        answer = ctypes.create_string_buffer(ROOM)
        size = _finish(pipe, process, lambda state: kernel32.ReadFile(pipe, answer, ROOM, None, state), 1_800_000)
        return json.loads(answer.raw[:size])  # {"ok", and "info" or "error"}
    except (OSError, ValueError) as error:
        raise SecurityError(f"the security helper failed: {error}") from None
    finally:
        kernel32.CloseHandle(pipe)
        if process:
            kernel32.CloseHandle(process)


def _already(state):
    """The helper may connect before we wait for it; then there is nothing to wait for."""
    if ctypes.get_last_error() != 535:
        return False
    event = ctypes.cast(state, ctypes.POINTER(api.Overlapped)).contents.event
    return bool(api.kernel32.SetEvent(event))


def serve(name):
    """The helper: take one request from the pipe, carry it out and answer."""
    from .. import security
    if not re.fullmatch(re.escape(PIPE) + "[0-9a-f]{32}", name):
        return 2
    # The pipe's other end may learn who we are, but may not act with our rights.
    with api.Device(name, api.READ | api.WRITE, 0x100000 | 0x10000, share=0) as pipe:
        mode, room, size = w.DWORD(2), ctypes.create_string_buffer(ROOM), w.DWORD()
        api.kernel32.SetNamedPipeHandleState(pipe.handle, ctypes.byref(mode), None, None)
        if not api.kernel32.ReadFile(pipe.handle, room, ROOM, ctypes.byref(size), None):
            return 1
        answer = io.StringIO()
        code = security.helper_main(io.StringIO(room.raw[:size.value].decode()), answer)
        ctypes.memset(room, 0, ROOM)
        data = answer.getvalue().encode()[:ROOM]
        api.kernel32.WriteFile(pipe.handle, data, len(data), ctypes.byref(size), None)
        api.kernel32.FlushFileBuffers(pipe.handle)
    return code

