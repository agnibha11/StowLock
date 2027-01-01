"""Recursive change notices for folders, using Linux inotify."""
import ctypes
import os
import select
import struct

_libc = ctypes.CDLL(None, use_errno=True)
# modify, attrib, close-write, moved from/to, create, delete, delete-self, move-self
_MASK = 0x2 | 0x4 | 0x8 | 0x40 | 0x80 | 0x100 | 0x200 | 0x400 | 0x800
_ONLYDIR, _DONT_FOLLOW, _ISDIR, _OVERFLOW = 0x01000000, 0x02000000, 0x40000000, 0x4000


class Watcher:
    """complete is False when the system limit was hit; then rely on periodic runs."""
    lost = False

    def __init__(self, root):
        self.fd = _libc.inotify_init1(os.O_NONBLOCK | os.O_CLOEXEC)
        if self.fd < 0:
            raise OSError(ctypes.get_errno(), "could not watch for changes")
        self.paths, self.complete = {}, True
        self._add(root)

    def _add(self, root):
        for folder, folders, _ in os.walk(root):
            wd = _libc.inotify_add_watch(self.fd, os.fsencode(folder),
                                         _MASK | _ONLYDIR | _DONT_FOLLOW)
            if wd < 0:
                self.complete = False
            else:
                self.paths[wd] = folder

    def changed(self):
        """True when anything happened since the last call. Never blocks."""
        seen = False
        while select.select([self.fd], [], [], 0)[0]:
            try:
                data = os.read(self.fd, 65536)
            except BlockingIOError:
                break
            at = 0
            while at < len(data):
                wd, mask, _, size = struct.unpack_from("iIII", data, at)
                name = os.fsdecode(data[at + 16:at + 16 + size].rstrip(b"\0"))
                at += 16 + size
                if mask & _OVERFLOW:
                    seen = True
                elif not name.startswith(".stowlock-"):
                    seen = True
                    if mask & _ISDIR and mask & (0x100 | 0x80) and wd in self.paths:
                        self._add(os.path.join(self.paths[wd], name))
        return seen

    def close(self):
        os.close(self.fd)
