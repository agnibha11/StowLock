"""Recursive change notices for folders on Windows.

An open folder would stop "Safely remove hardware", so each watcher also asks Windows
to be told when a drive is about to go, and lets go of it at that moment.
"""
import ctypes
import os
import struct
import threading
from ctypes import wintypes as w

from .. import system
from . import api

ROOM = 65536
CHANGES = 0x1 | 0x2 | 0x8 | 0x10  # names of files, names of folders, size, last write
MODIFIED = 3
LEAVING = 2                       # the drive is about to be removed
CUSTOM = 6                        # or its volume is about to be locked or dismounted:
VOLUME_EVENTS = ("50708874-c9af-11d1-8fef-00a0c9a06d32", "d16a55e8-1059-11d2-8ffd-00a0c9a06d32")


class _Filter(ctypes.Structure):
    _fields_ = [("size", w.DWORD), ("flags", w.DWORD), ("kind", w.DWORD), ("reserved", w.DWORD),
                ("handle", w.HANDLE), ("rest", ctypes.c_ubyte * 392)]


_Callback = getattr(ctypes, "WINFUNCTYPE", ctypes.CFUNCTYPE)(
    w.DWORD, w.HANDLE, ctypes.c_void_p, ctypes.c_int, ctypes.c_void_p, w.DWORD)


def names(data):
    """What happened and the file's name, for each in a block of FILE_NOTIFY_INFORMATION."""
    at = 0
    while len(data) >= at + 12:
        step, what, size = struct.unpack_from("<III", data, at)
        yield what, data[at + 12:at + 12 + size].decode("utf-16-le", "replace")
        if not step:
            return
        at += step


def matters(data, root=""):
    """Whether a block tells of anything but StowLock's own temporary files.

    Those also change the date of their folder. Anything else that changes in a folder is told by itself.
    """
    return not data or any(
        not name.rsplit("\\", 1)[-1].startswith(".stowlock-")
        and not (what == MODIFIED and os.path.isdir(os.path.join(root, name))) for what, name in names(data))


class Watcher:
    complete = True

    def __init__(self, root):
        self.lost, self.guard, self.notice, self.event = False, threading.Lock(), None, None
        self.folder, self.root = None, system.long(root)
        self.folder = api.Device(root, 0x1, 0x02000000 | api.OVERLAPPED, share=7)
        self.event = api.kernel32.CreateEventW(None, True, False, None)
        self.buffer = (w.DWORD * (ROOM // 4))()
        self._listen()
        self._tell = _Callback(self._told)  # kept here, or Python would free it
        wish, notice = _Filter(ctypes.sizeof(_Filter), 0, 1, 0, self.folder.handle), w.HANDLE()
        if api.cfgmgr32.CM_Register_Notification(ctypes.byref(wish), None, self._tell, ctypes.byref(notice)):
            self._let_go()  # never stand in the way of ejecting; the regular full check still runs
            self.complete = False
        self.notice = notice.value

    def _listen(self):
        self.state = api.Overlapped(event=self.event)
        if not api.kernel32.ReadDirectoryChangesW(self.folder.handle, self.buffer, ROOM, True, CHANGES, None,
                                                  ctypes.byref(self.state), None):
            self._let_go()

    def _told(self, _, __, action, data, size):
        event = ctypes.string_at(data + 8, 16) if action == CUSTOM and size >= 24 else b""
        if action == LEAVING or event in [bytes(api.Guid.of(e)) for e in VOLUME_EVENTS]:
            with self.guard:
                self._let_go()
        return 0

    def _let_go(self):
        self.lost = True
        if self.folder and self.folder.handle is not None:
            size = w.DWORD()
            if api.kernel32.CancelIoEx(self.folder.handle, None):
                api.kernel32.GetOverlappedResult(self.folder.handle, ctypes.byref(self.state), ctypes.byref(size), True)
            self.folder.close()

    def changed(self):
        """True when anything happened since the last call. Never blocks."""
        seen = False
        with self.guard:
            while not self.lost and api.kernel32.WaitForSingleObject(self.event, 0) == 0:
                size = w.DWORD()
                if not api.kernel32.GetOverlappedResult(self.folder.handle, ctypes.byref(self.state),
                                                        ctypes.byref(size), False):
                    self._let_go()
                    break
                seen = matters(bytes(self.buffer)[:size.value], self.root) or seen  # nothing at all: too much to list
                self._listen()
        return seen

    def __del__(self):
        self.close()  # Windows would go on writing into the buffer after Python freed it

    def close(self):
        with self.guard:
            self._let_go()
        if self.notice:
            api.cfgmgr32.CM_Unregister_Notification(self.notice)
            self.notice = None
        if self.event:
            api.kernel32.CloseHandle(self.event)
            self.event = None
