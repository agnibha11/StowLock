"""Careful file operations shared by backup, sync, restore and import.

Nothing here overwrites or deletes user data directly: old content is always
moved to an archive path first, and new content appears by atomic rename.
"""
from __future__ import annotations

import contextlib
import ctypes
import errno
import fnmatch
import functools
import hashlib
import os
import re
import secrets
import shutil
import stat
import time
from dataclasses import dataclass, field, replace
from typing import NamedTuple

from . import system
from .system import WINDOWS, patient, reading, set_date

PREFIX = ".stowlock-"
TOLERANCE_NS = 2_000_000_000  # FAT stores times to two seconds
DEFAULT_EXCLUDES = (
    "lost+found", ".Trash-*", "System Volume Information", "$RECYCLE.BIN",
    ".~lock.*#", ".fuse_hidden*",
    *(("desktop.ini", "thumbs.db", "~$*") if WINDOWS else ()),
)
# Windows' own numbers for a drive that is full, missing, broken or write-protected.
DRIVE_TROUBLE = (19, 21, 39, 112, 433, 483, 1006, 1117, 1167)
BAD_SPOT = (23, 27, 30, 1117)
IN_USE = (32, 33)
BLOCKED = (225, 226)  # by the virus protection of Windows
UNPLUGGED = "the drive was unplugged"
DAMAGED = "a part of it could not be read, so its disk may be failing"
GONE = "the file disappeared or is not a regular file"
IN_THE_WAY = "a folder with the same name is in the way"
CHANGED = "the destination changed meanwhile; it will be retried"
SMALL, GROUP, GROUP_BYTES, QUIET = 16 << 20, 256, 128 << 20, 64 << 20  # see put_all()
NOT_ON_WINDOWS = re.compile(r'[<>:"/\\|?*\x00-\x1f]')  # a ":" would lead into a hidden part of another file
NO_LOG = "vfat", "msdos", "exfat", "ntfs3", "ntfs", "fuseblk", "hfs", "hfsplus"  # a power cut loses any part there
# ext4, XFS, Btrfs, F2FS, ZFS, tmpfs, bcachefs, NTFS and overlay, as statfs() calls them.
NUMBERED = {0xEF53, 0x58465342, 0x9123683E, 0xF2F52010, 0x2FC12FC1, 0x01021994, 0xCA451A4E, 0x7366746E, 0x794C7630}
CLOUD_ONLY = 0x1000 | 0x40000 | 0x400000  # such as OneDrive files that are not on this computer


class FileProblem(Exception):
    """One file could not be handled; the rest of the job can continue."""


@dataclass(frozen=True)
class Entry:
    size: int
    mtime_ns: int
    link: str | None = None
    mode: int | None = field(default=None, compare=False)
    number: int | None = field(default=None, compare=False)   # stays the same when a file is renamed
    changed: int | None = field(default=None, compare=False)  # also moves when a program sets the old date again
    sum: str | None = field(default=None, compare=False)


@dataclass
class Scan:
    files: dict = field(default_factory=dict)
    # Paths we could not read. Anything at or below them is "unknown", not "gone".
    unreadable: dict = field(default_factory=dict)
    folders: set = field(default_factory=set)  # also those without a file

    def unknown(self, rel):
        return any(bad == "" or rel == bad or rel.startswith(bad + "/")
                   for bad in self.unreadable)


@dataclass
class Result:
    copied: int = 0
    removed: int = 0
    moved: int = 0  # renamed on the drive, as on the computer
    bytes: int = 0
    conflicts: list = field(default_factory=list)
    problems: list = field(default_factory=list)

    @property
    def changed(self):
        return bool(self.copied or self.removed or self.moved or self.conflicts)

    def as_dict(self):
        return dict(copied=self.copied, removed=self.removed, moved=self.moved, bytes=self.bytes,
                    conflicts=self.conflicts, problems=self.problems)


def at(root, rel):
    """Where root/rel is on this computer. rel always has forward slashes."""
    if not WINDOWS:
        return os.path.join(root, rel)
    return root.rstrip("\\") + "\\" + rel.replace("/", "\\") if rel else root


def explain(error):
    if isinstance(error, OSError) and error.strerror:
        if getattr(error, "winerror", None) in IN_USE:
            return "another program is using this file"
        if getattr(error, "winerror", None) in BLOCKED:
            return "the virus protection of Windows blocked this file"
        if getattr(error, "winerror", None) in DRIVE_TROUBLE[:2] + DRIVE_TROUBLE[4:]:
            return error.strerror
        if error.errno == errno.ENOSPC:
            return "the drive is full"
        if is_damage(error):
            return "the drive did not answer. Check its cable, and the drive for errors"
        if error.errno == errno.EROFS:
            return "the drive can only be read now. It may be write-protected or have errors"
        if error.errno == errno.EINVAL:
            return "this name or file type is not allowed on that drive"
        return error.strerror
    return str(error)


def tell(error):
    """explain(), with the file that it is about."""
    name = getattr(error, "filename", None)
    return explain(error) + (f": {system.short(name)}" if isinstance(name, str) and error.strerror else "")


def is_fatal(error):
    """Errors about the whole drive rather than about one file."""
    return isinstance(error, OSError) and (getattr(error, "winerror", None) in DRIVE_TROUBLE or error.errno in (
        errno.ENOSPC, errno.EIO, errno.EROFS, errno.ENODEV, errno.ENXIO, errno.ESHUTDOWN))


def is_damage(error):
    """A bad spot on a disk, or a drive that is about to fail."""
    return isinstance(error, OSError) and (
        error.errno == errno.EIO or getattr(error, "winerror", None) in BAD_SPOT)


def _exact(error):
    """Python on Windows says "Invalid argument" for most of what can go wrong while it reads or writes a file."""
    if WINDOWS and isinstance(error, OSError) and not error.winerror:
        from .windows import api
        error.winerror = api.file_error() or None


def _reading(action, *args):
    """Read what a copy is made from. A bad spot there ends this file and not the whole job: the others may be fine."""
    try:
        return action(*args)
    except OSError as error:
        _exact(error)
        if is_damage(error):
            raise FileProblem(DAMAGED) from None
        raise


def stop_if_fatal(error, drive):
    """Called inside except: go on after a problem with one file, but not with the whole drive."""
    if is_fatal(error):
        raise error
    if not os.path.isdir(drive):
        raise OSError(errno.ENODEV, UNPLUGGED) from error


@functools.lru_cache(maxsize=8)
def _any_of(patterns):
    """One expression for all patterns. On Windows, Film.ISO is a *.iso too."""
    return re.compile("|".join(map(fnmatch.translate, patterns)) or "(?!)", re.IGNORECASE if WINDOWS else 0).match


def excluded(rel, patterns):
    name, match = rel.rsplit("/", 1)[-1], _any_of(tuple(patterns))
    return name.startswith(PREFIX) or bool(match(name) or match(rel))


def entry(path):
    """Entry for a path, or None when it is missing or not a file or link."""
    try:
        info = os.lstat(path)
    except (FileNotFoundError, NotADirectoryError):
        return None
    if stat.S_ISLNK(info.st_mode):
        return Entry(0, 0, os.readlink(path), None)
    if stat.S_ISREG(info.st_mode):
        return Entry(info.st_size, info.st_mtime_ns, None, info.st_mode & 0o777, info.st_ino or None,
                     None if WINDOWS else info.st_ctime_ns)  # which is when it was made, on Windows
    return None


def exists(path):
    """Whether something has this name. os.path.lexists() would also say no when the drive did not answer,
    and a new file would then take the place of an old one that was never kept."""
    try:
        os.lstat(path)
    except (FileNotFoundError, NotADirectoryError):
        return False
    return True


def above(rel):
    """The folder that root/rel is in, again as a path below root."""
    return rel.rpartition("/")[0]


_ours = []  # the drives that are in use now


@contextlib.contextmanager
def using(mount):
    """Meanwhile, not only what is in StowLock's folders on this drive must be no link, but these folders too."""
    _ours.append(os.path.join(system.long(mount), ""))
    try:
        yield
    finally:
        _ours.remove(os.path.join(system.long(mount), ""))


class Folder:
    """The folder root/rel, which stays the same one while it is open. What is in it is reached with at().

    Someone else who may change files there could put a link in its place at any moment. A copy would then read,
    replace or delete files of another folder. So no link is followed below root, on Ubuntu all paths start at
    the open folder itself, and Windows does not let go of a folder that is open.
    """
    def __init__(self, root, rel="", make=False):
        self.real = self.path = at(root, rel)
        parts = rel.split("/") if rel else []
        if "." in parts or ".." in parts:
            raise FileProblem(f"this is not the path of a file: {rel!r}")
        top, fixed = root, []
        for mount in _ours:
            if system.long(root).startswith(mount + "StowLock"):
                top, fixed = mount, system.long(root)[len(mount):].split(os.sep)
                break
        if not WINDOWS:
            self._walk(top, fixed, parts, make)
            return
        try:
            self._hold(top, fixed + parts)
        except FileNotFoundError:
            if not make or not parts:
                raise
            with Folder(root, above(rel), make=True) as folder:  # nobody can exchange it while the new one is made
                with contextlib.suppress(FileExistsError):
                    os.mkdir(folder.at(rel))
                self._hold(top, fixed + parts)

    def _walk(self, root, fixed, parts, make):
        flags = os.O_PATH | os.O_DIRECTORY | os.O_CLOEXEC
        self.number = os.open(root, flags)
        try:
            for depth, part in enumerate(fixed + parts):
                path = f"/proc/self/fd/{self.number}/{part}"
                try:
                    number = os.open(path, flags | os.O_NOFOLLOW)
                except FileNotFoundError:
                    if not make or depth < len(fixed):
                        raise
                    with contextlib.suppress(FileExistsError):
                        os.mkdir(path)
                    number = os.open(path, flags | os.O_NOFOLLOW)
                os.close(self.number)
                self.number = number
        except OSError as error:
            os.close(self.number)
            if error.errno in (errno.ENOTDIR, errno.ELOOP):
                raise FileProblem(f"a file is in the way of the folder {part!r}") from None
            error.filename = self.real
            raise
        self.path = f"/proc/self/fd/{self.number}"

    def _hold(self, root, parts):
        from .windows import api
        if not parts and not _own(os.lstat(root)):
            self.path = api.leads_to(root)  # someone keeps the whole folder in another place, which is fine
        try:  # the right to list it, without sharing the right to rename or delete it
            self.device = api.Device(self.path, 1, 0x02200000, share=3)
        except OSError as error:
            if error.winerror not in IN_USE:
                error.filename = self.real
                raise
            self.device = patient(api.Device, self.path, 1, 0x02200000, 3)
        try:
            for end in range(1, len(parts) + 1):  # from now on, none of them can change
                if not _own(os.lstat(at(root, "/".join(parts[:end])))):
                    raise FileProblem(f"a file is in the way of the folder {parts[end - 1]!r}")
            if parts and not api.is_below(self.device.handle, root, parts):  # a link was there for a moment
                raise FileProblem(f"a file is in the way of the folder {parts[-1]!r}")
        except BaseException:
            self.device.close()
            raise

    def at(self, rel):
        """The path of what has the last name of rel in this folder."""
        return at(self.path, rel.rpartition("/")[2])

    def __enter__(self):
        return self

    def __exit__(self, _, error, __):
        self.close()
        ours = self.path.rstrip(os.sep) + os.sep
        for name in ("filename", "filename2") if isinstance(error, OSError) else ():
            path = getattr(error, name, None)
            if isinstance(path, str) and path.startswith(ours):
                setattr(error, name, os.path.join(self.real, path[len(ours):]))  # for the message

    def close(self):
        if WINDOWS:
            self.device.close()
        else:
            os.close(self.number)


def _folder_of(source):
    """The open folder of a file, which is named by (root, rel) or by one path if its folder can be trusted."""
    if isinstance(source, tuple):
        return Folder(source[0], above(source[1]))
    return Folder(os.path.dirname(source))


def scan(root, patterns=DEFAULT_EXCLUDES):
    result = Scan()
    pending, numbered = [""], WINDOWS and _numbered(root)
    while pending:
        base = pending.pop()
        try:
            # Windows would report every folder that a program is about to rename. Only the copies matter there.
            with contextlib.nullcontext() if WINDOWS else Folder(root, base) as folder, \
                    os.scandir(folder.path if folder else at(root, base)) as items:
                changes = _changes(at(root, base)) if numbered else {}
                lasting = bool(changes) if WINDOWS else _numbered(folder.path)
                for item in items:
                    rel = f"{base}/{item.name}" if base else item.name
                    if excluded(rel, patterns):
                        continue
                    try:
                        if WINDOWS and NOT_ON_WINDOWS.search(item.name):
                            raise FileProblem("Windows does not allow this name")
                        if WINDOWS and item.is_junction():
                            continue  # leads to a folder that is stored somewhere else
                        if item.is_dir(follow_symlinks=False):
                            pending.append(rel)
                            result.folders.add(rel)
                            continue
                        if WINDOWS and item.stat(follow_symlinks=False).st_file_attributes & CLOUD_ONLY:
                            raise FileProblem("it is only in the cloud; open it once to have it copied")
                        found = entry(item.path)
                    except (OSError, FileProblem) as error:
                        result.unreadable[rel] = explain(error)
                        continue
                    if found and not (lasting and not WINDOWS):
                        found = replace(found, number=found.number if lasting else None, changed=changes.get(item.name))
                    if found:
                        result.files[rel] = found
        except (OSError, FileProblem) as error:
            result.unreadable[base] = explain(error)
    return result


def _numbered(folder):
    """Whether the files on that drive keep their numbers. FAT and exFAT count them anew when they are connected."""
    if WINDOWS:
        from .windows import api
        return api.file_system(folder) in ("NTFS", "ReFS")
    room = ctypes.create_string_buffer(512)
    libc = ctypes.CDLL(None, use_errno=True)
    return not libc.statfs(os.fsencode(folder), room) and ctypes.c_long.from_buffer(room).value & 0xFFFFFFFF in NUMBERED


def _changes(folder):
    """When each file in a folder on Windows was last touched in any way. {} where the drive does not know."""
    from .windows import api
    try:
        return api.changes(folder)
    except OSError:
        return {}


class Sum:
    """The checksum of a file, made from those of its pieces, so that a large one can be read in several goes.

    It finds damage. It is no protection against someone who can also change the lists on the drive.
    """
    PIECE = 1 << 28

    def __init__(self, pieces=()):
        self.pieces = list(pieces)
        self._next()

    def _next(self):
        self.piece, self.room = hashlib.blake2b(digest_size=16), self.PIECE

    def update(self, data):
        data = memoryview(data)
        while len(data) >= self.room:
            self.piece.update(data[:self.room])
            self.pieces.append(self.piece.hexdigest())
            data = data[self.room:]
            self._next()
        self.piece.update(data)
        self.room -= len(data)

    def hexdigest(self):
        all_ = [*self.pieces, self.piece.hexdigest()]
        return all_[0] if len(all_) == 1 else hashlib.blake2b("".join(all_).encode(), digest_size=16).hexdigest()


def content_sum(path, tick=None, fresh=False, found=None):
    """The checksum of a file. fresh: from the drive itself and not out of memory, where the system can do that.

    found is a Sum that holds what was read of the file before.
    """
    found = found or Sum()
    with os.fdopen(_reading(reading, path), "rb") as file:
        if fresh and not WINDOWS:
            with contextlib.suppress(OSError):
                os.posix_fadvise(file.fileno(), 0, 0, os.POSIX_FADV_DONTNEED)
        file.seek(len(found.pieces) * found.PIECE)
        while chunk := _reading(file.read, 1 << 20):
            found.update(chunk)
            if tick:
                tick(len(chunk))
    return found.hexdigest()


def same_content(one, two):
    """Whether two files or links are the same. What cannot be read is not."""
    try:
        return _same_content(one, two)
    except FileProblem:
        return False


def _same_content(one, two):
    first, second = _reading(entry, one), _reading(entry, two)
    if first is None or second is None:
        return False
    if first.link is not None or second.link is not None:
        return first.link == second.link
    if first.size != second.size:
        return False
    with os.fdopen(reading(one), "rb") as a, os.fdopen(reading(two), "rb") as b:
        while True:
            left, right = _reading(a.read, 1 << 20), _reading(b.read, 1 << 20)
            if left != right:
                return False
            if not left:
                return True


def close_times(a, b):
    return abs(a.mtime_ns - b.mtime_ns) <= TOLERANCE_NS


def moved_clock(a, b):
    """Whether two dates differ by a change of the time zone: whole quarters of an hour, at most a day.

    FAT drives keep the local time, so all their dates move with summer time and on journeys.
    """
    apart, quarter = abs(a - b), 900 * 10**9
    return apart <= 96 * quarter + TOLERANCE_NS and (apart + TOLERANCE_NS) % quarter <= 2 * TOLERANCE_NS


def _own(info):
    """Whether this is a folder itself, not a link or Windows junction to one elsewhere."""
    return stat.S_ISDIR(info.st_mode) and getattr(info, "st_reparse_tag", 0) != 0xA0000003


def no_links(root, *paths):
    """Refuse a drive on which one of our own folders leads somewhere else.

    Someone could have changed the drive on another computer, so that a backup would
    read, move or replace files of this one.
    """
    for path in paths:
        part = root
        for name in os.path.relpath(path, root).split(os.sep):
            part = os.path.join(part, name)
            if exists(part) and not _own(os.lstat(part)):
                raise NotADirectoryError(f"{part} is a link or a file, where StowLock keeps a folder")


def load(path, room):
    """Read a file that someone else may have put on a drive. A pipe there would never end, and a link leads away."""
    if not stat.S_ISREG(os.lstat(path).st_mode):
        raise ValueError("this is not a file")
    with os.fdopen(reading(path), "rb") as file:
        data = file.read(room + 1)
    if len(data) > room:
        raise ValueError("this file is far too large")
    return data


def save(path, data):
    """Replace a small file in one step, never through a link, and have it on the drive at once."""
    temp = path + ".new"
    if exists(temp):
        remove(temp)
    with open(temp, "xb") as file:
        file.write(data)
        file.flush()
        os.fsync(file.fileno())
    try:
        patient(os.replace, temp, path)
    except PermissionError:
        if not WINDOWS or not stat.S_ISREG(os.lstat(path).st_mode):
            raise
        os.chmod(path, stat.S_IWRITE)  # Windows does not replace read-only files either
        patient(os.replace, temp, path)
    save_names(os.path.dirname(path))


def hide(path):
    """Windows also shows names that start with a dot, unless they are marked. Without the mark, all else works too."""
    if WINDOWS:
        from .windows import api
        api.hide(path)


def make_parent(root, rel):
    """Create parent folders of root/rel without ever passing through a link."""
    Folder(root, above(rel), make=True).close()


def make_folder(root, path):
    """Create a folder below root, which must exist: a drive that was unplugged must not
    appear again as a folder on the computer."""
    no_links(root, path)
    make_parent(root, os.path.relpath(path, root).replace(os.sep, "/") + "/-")


def save_names(*folders, sure=True):
    """Have the names of these folders, all on one drive, and of what is in them on that drive.

    sure=False is for names that another wait follows.
    """
    if WINDOWS:
        from .windows import api
        if sure or api.file_system(folders[0]) not in ("NTFS", "ReFS"):  # these log all names with the next file
            api.save_names(folders[0])
        return
    alone = _kind(folders[0]) in NO_LOG
    for folder in folders:
        number = os.open(folder, os.O_RDONLY | os.O_DIRECTORY)
        try:
            folder = os.readlink(f"/proc/self/fd/{number}")  # the way up does not start at a path of Folder
            if alone and not _shared(number):
                _linux("syncfs", number)
                _sync_folder(number)
                return
            _sync_folder(number)
        finally:
            os.close(number)
        while alone and not os.path.ismount(folder):  # each folder is saved for itself there, also a new one
            folder = os.path.dirname(folder)
            number = os.open(folder, os.O_RDONLY | os.O_DIRECTORY)
            try:
                _sync_folder(number)
            finally:
                os.close(number)


def save_all(folder):
    """Have all on the drive of this folder written out."""
    if WINDOWS:
        save_names(folder)
        return
    number = os.open(folder, os.O_RDONLY | os.O_DIRECTORY)
    try:
        _linux("syncfs", number)
    finally:
        os.close(number)


def _sync_folder(number):
    try:
        os.fsync(number)
    except OSError as error:
        if is_fatal(error):
            raise
        # Some filesystems cannot flush folders.


def _linux(call, number, *args):
    libc = ctypes.CDLL(None, use_errno=True)
    if getattr(libc, call)(number, *args):
        code = ctypes.get_errno()
        raise OSError(code, os.strerror(code))


def _unsaved():
    """Bytes that programs have written but that are on no drive yet."""
    with open("/proc/meminfo") as file:
        found = dict(line.split(":", 1) for line in file)
    return sum(int(found[name].split()[0]) for name in ("Dirty", "Writeback")) * 1024


def _activity(number):
    """Sectors written so far to the drive of this open file, and the requests it is working on."""
    device = os.fstat(number).st_dev
    with open(f"/sys/dev/block/{os.major(device)}:{os.minor(device)}/stat") as file:
        found = file.read().split()
    return int(found[6]), int(found[8])


def _shared(number):
    """Whether another program is writing much to the drive of this open file, such as a film that is copied."""
    if _unsaved() <= QUIET:
        return False
    try:
        before = _activity(number)[0]
        time.sleep(0.1)
        after, working = _activity(number)
    except OSError:
        return True  # not a drive of its own, so it is not known
    return working > 0 or after - before > 2048


def _settle(numbers):
    """Have these new files on the drive, if possible with one wait for all of them."""
    if WINDOWS:
        from .windows import api
        for number in numbers[:-1]:
            if not api.write_out(number):
                os.fsync(number)
        os.fsync(numbers[-1])  # this also empties the drive's own memory, for all of them
        return
    whole = ctypes.c_int64(0), ctypes.c_int64(0)
    for how in (2, 7):  # start them all, so that the drive can order them, then wait for each and hear of its errors
        for number in numbers:
            _linux("sync_file_range", number, *whole, how)
    # One wait for the drive includes what other programs write to it, and that can take minutes.
    if not _shared(numbers[-1]):
        _linux("syncfs", numbers[-1])
        numbers = numbers[-1:]
    for number in numbers:
        os.fsync(number)


def unlink(path):
    """os.unlink(), which on Windows could be led to another folder at the last moment."""
    if not WINDOWS:
        os.unlink(path)
        return
    from .windows import api
    if not api.delete(path):
        raise FileProblem(CHANGED)


def remove(path):
    """Delete a file of ours."""
    try:
        unlink(path)
    except PermissionError:
        if not WINDOWS:
            raise
        os.chmod(path, stat.S_IWRITE)  # Windows does not delete read-only files
        patient(unlink, path)


def _private(path, flags):
    return os.open(path, flags, 0o600)


def longer(path, tail):
    """A path with more at the end of its name. That is cut first where no drive could hold it."""
    start = max(path.rfind("/"), path.rfind(os.sep)) + 1
    above, name = path[:start], path[start:]

    def size(text):
        return len(text.encode("utf-16-le", "surrogatepass")) // 2 if WINDOWS else len(os.fsencode(text))
    while name and size(name + tail) > 255:
        name = name[:-1]
    return above + name + tail


def rename(old, new):
    """os.rename() that never replaces a file, not even one that a program has saved there just now.

    Windows' own is like that. A few drives on Ubuntu cannot do it, so that it looks first there.
    """
    if not WINDOWS:
        libc = ctypes.CDLL(None, use_errno=True)
        if not libc.renameat2(-100, os.fsencode(old), -100, os.fsencode(new), 1):  # from and to any path
            return
        code = ctypes.get_errno()
        if code not in (errno.EINVAL, errno.ENOSYS, errno.ENOTSUP):
            raise OSError(code, os.strerror(code), old, None, new)
        if exists(new):
            raise OSError(errno.EEXIST, os.strerror(errno.EEXIST), old, None, new)
        os.rename(old, new)
        return
    from .windows import api
    if not api.rename(old, new):
        raise FileProblem(CHANGED)


def _free_name(path):
    if not exists(path):
        return path
    for number in range(2, 10_000):
        candidate = longer(path, f".{number}")
        if not exists(candidate):
            return candidate
    raise FileProblem("too many archived copies of this file")


def _kind(folder):
    """The filesystem that a folder is on, as Linux calls it. "" when it is not known."""
    device = os.stat(folder).st_dev
    device = f"{os.major(device)}:{os.minor(device)}"
    with open("/proc/self/mountinfo", encoding="utf-8", errors="replace") as mounts:
        return next((line.split(" - ")[1].split()[0] for line in mounts if line.split()[2] == device), "")


def _holds_less(folder):
    """FAT32 ends at 4 GB. Ubuntu would copy all of them each time before it says so, and Windows calls the
    drive full, which would end every backup there."""
    if WINDOWS:
        from .windows import api
        return api.file_system(folder).startswith("FAT")
    return _kind(folder) in ("vfat", "msdos")


def room_for(file, folder):
    """The bytes that a copy of this file takes on the drive of that folder. 0 if it cannot go there."""
    return 0 if file.size >= 4 << 30 and _holds_less(folder) else file.size


def _write_temp(source, folder, mode=None, moved=None, later=None, date=None):
    """Copy source, see _folder_of(), into a folder that is open. Returns (temp path, source Entry).

    later is a list that gets the open file, for a caller that has it on the drive with _settle().
    """
    try:
        held = _folder_of(source)
    except FileNotFoundError:
        raise FileProblem(GONE) from None
    with held:
        name = source[1] if isinstance(source, tuple) else os.path.basename(source)
        return _write_from(held.at(name), folder, mode, moved, later, date)


def _write_from(source, folder, mode, moved, later, date):
    """_write_temp() for a file in a folder that is open."""
    before = _reading(entry, source)
    if before is None:
        raise FileProblem(GONE)
    if room_for(before, folder) < before.size:
        raise FileProblem("a drive with FAT32 cannot hold files of 4 GB or more; exFAT can")
    temp, kept = os.path.join(folder, f"{PREFIX}tmp-{secrets.token_hex(6)}"), None
    try:
        if before.link is not None:
            try:
                os.symlink(before.link, temp)
            except OSError as error:
                if not WINDOWS and not isinstance(error, PermissionError):
                    raise
                raise FileProblem("links cannot be stored on that drive") from None
            return temp, before
        with os.fdopen(_reading(reading, source), "rb") as reader, open(temp, "xb", opener=_private) as writer:
            if WINDOWS and not (_in_place(reader, source) and _in_place(writer, temp)):
                raise FileProblem(CHANGED)
            unsaved, found = 0, Sum()
            while chunk := _reading(reader.read, 1 << 20):
                writer.write(chunk)
                found.update(chunk)
                if moved:
                    unsaved += len(chunk)
                    if unsaved >= 32 << 20:  # so that progress means data on the drive
                        writer.flush()
                        (os.fsync if WINDOWS else os.fdatasync)(writer.fileno())
                        unsaved = 0
                    moved(len(chunk))
            writer.flush()
            try:
                if not WINDOWS:
                    os.fchmod(writer.fileno(), (before.mode if mode is None else mode) | 0o600)
            except OSError:
                pass  # exFAT and NTFS have no Unix permissions
            if later is None:
                os.fsync(writer.fileno())
            elif not WINDOWS:
                kept = os.dup(writer.fileno())
        set_date(temp, before.mtime_ns if date is None else date)
        if WINDOWS and later is not None:  # opened again, as it dates a file anew when what wrote to it is closed
            kept = patient(os.open, temp, os.O_RDWR | os.O_BINARY)  # as text, it would cut off a last byte of 26
        now = entry(source)
        if now != before or now.changed != before.changed:
            raise FileProblem("the file was changing while it was copied; it will be retried")
        if os.lstat(temp).st_size != before.size:
            raise FileProblem("the copy came out a different size")
        if kept is not None:
            later.append(kept)
        return temp, replace(before, sum=found.hexdigest())
    except BaseException as error:
        _exact(error)
        if kept is not None:
            os.close(kept)  # Windows does not delete open files
        try:
            os.unlink(temp)
        except OSError:
            pass
        raise


def _in_place(file, path):
    """Whether an open file is in the folder that its path says. Windows can turn an empty one into a link."""
    import msvcrt

    from .windows import api
    return api.in_place(msvcrt.get_osfhandle(file.fileno()), path)


def move_aside(root, rel, archive):
    """Move root/rel into the archive, keeping its relative path.

    archive is an existing folder and the path below it, which is created when needed.
    """
    base, place = archive
    with Folder(root, above(rel)) as folder:
        source = folder.at(rel)
        os.lstat(source)
        with Folder(base, above(f"{place}/{rel}"), make=True) as aside:
            target = _free_name(aside.at(rel))
            try:
                patient(rename, source, target)
            except OSError as error:
                if error.errno != errno.EXDEV:
                    raise
                temp, copied = _write_temp(source, aside.path)
                patient(rename, temp, target)
                save_names(aside.path)  # without its name, nobody would find it after the original is gone
                if entry(source) != copied:
                    raise FileProblem("the file changed while it was being archived") from None
                remove(source)
            return at(aside.real, os.path.basename(target))


def remove_tree(root, name):
    """Delete a folder of ours in root with all that is in it."""
    if not WINDOWS:
        with Folder(root) as folder:
            shutil.rmtree(folder.at(name))  # Python's own way is safe here, but not on Windows
        return
    with Folder(root, name) as folder, os.scandir(folder.path) as items:
        for item in list(items):
            if item.is_dir(follow_symlinks=False) and not item.is_junction():
                remove_tree(root, f"{name}/{item.name}")
            else:
                remove(folder.at(item.name))
    with Folder(root, above(name)) as folder:
        remove(folder.at(name))


def prune_empty_parents(root, rel):
    while rel := above(rel):
        try:
            with Folder(root, above(rel)) as folder:
                os.rmdir(folder.at(rel))
        except (OSError, FileProblem):
            return


def _check_free(path):
    """Fail when a program holds a file, before a film is copied that could not take its place."""
    from .windows import api
    api.Device(path, 0x10000, 0x02200000, share=7).close()  # the right to delete or rename it, or the link itself


def _put_back(old, target, archive):
    """After the new file could not take the place of the old one, such as while a virus scanner reads it."""
    try:
        if not archive:
            rename(old, target)
            return
        rel = os.path.relpath(old, archive).replace(os.sep, "/")
        with Folder(archive, above(rel)) as folder:
            old = folder.at(rel)
            try:
                rename(old, target)
            except OSError as error:
                if error.errno != errno.EXDEV:
                    raise
                temp, _ = _write_temp(old, os.path.dirname(target))
                rename(temp, target)
                unlink(old)
        prune_empty_parents(archive, rel)
    except (OSError, FileProblem):
        pass  # it stays in the archive, and the next run copies the new file again


def put(source, root, rel, archive=None, expect=..., mode=None, moved=None, date=None):
    """Copy source to root/rel, archiving what was there. root must exist: if it is on a
    drive that was unplugged, it must not appear again on the computer.

    expect is the Entry (or None) the caller saw at the destination. If it has
    changed since, nothing is touched. archive can also be a function that renames what was there
    and returns where it is now. mode overrides the source permissions,
    and date when it was last changed. moved is called with the size of each piece copied.
    Returns (source Entry, destination Entry).
    """
    with Folder(root, above(rel), make=True) as folder:
        return _put(source, folder, root, rel, archive, expect, mode, moved, date)


def _put(source, folder, root, rel, archive, expect, mode, moved, date):
    target = folder.at(rel)
    if WINDOWS and exists(target):
        patient(_check_free, target)
    temp, copied = _write_temp(source, folder.path, mode, moved, date=date)
    old = None
    try:
        if expect is not ... and entry(target) != expect:
            raise FileProblem(CHANGED)
        if exists(target):
            if stat.S_ISDIR(os.lstat(target).st_mode):
                raise FileProblem(IN_THE_WAY)
            if archive is None:
                raise FileProblem("a file with this name already exists")
            old = archive(target) if callable(archive) else move_aside(root, rel, archive)
            above = os.path.dirname(old)
            if WINDOWS or _kind(above) in NO_LOG:  # a power cut could leave the new file, but the old one nowhere
                save_names(above, sure=False)
        patient(rename, temp, target)
    except BaseException as error:
        try:
            os.unlink(temp)
        except OSError:
            pass
        if isinstance(error, FileExistsError):
            raise FileProblem(CHANGED) from None
        if old:
            _put_back(old, target, None if callable(archive) else archive[0])
        raise
    save_names(folder.path, sure=False)
    placed = entry(target)
    if placed is None:
        raise OSError(errno.ENODEV, UNPLUGGED)
    return copied, placed


class Copy(NamedTuple):
    """One file for put_all()."""
    rel: str
    source: tuple        # (root, rel), see _folder_of()
    item: Entry          # the source
    expect: Entry | None  # the destination
    mode: int | None = None


def put_all(files, root, archive=None, moved=None, start=None):
    """Copy files as put() does. Yields (Copy, source Entry, destination Entry, error) for each.

    A hard drive needs a tenth of a second for every wait, so small files that are new on it wait together.
    Each still gets its name only after its content is on the drive. The first groups are small, so that a drive
    with a loose cable also gets on. start is called before each copy.
    """
    def light(file):
        return file.expect is None and file.item.link is None and file.item.size <= SMALL
    group, size, part = [], 0, 32
    for file in filter(light, files):
        group.append(file)
        size += file.item.size
        if len(group) >= GROUP // part or size >= GROUP_BYTES // part:
            yield from _put_group(group, root, moved, start)
            group, size, part = [], 0, max(1, part // 2)
    if group:
        yield from _put_group(group, root, moved, start)
    for file in files:
        if light(file):
            continue
        if start:
            start(file)
        try:
            done = *put(file.source, root, file.rel, archive, file.expect, file.mode, moved), None
        except (OSError, FileProblem) as error:
            stop_if_fatal(error, root)
            done = None, None, error
        yield file, *done


def _put_group(group, root, moved, start):
    temps, numbers, folders, found, stopped = {}, [], {}, [], None
    try:
        for file in group:
            try:
                if start:
                    start(file)
                if not os.path.isdir(root):  # the open folders may not notice at once
                    raise OSError(errno.ENODEV, UNPLUGGED)
                if above(file.rel) not in folders:
                    folders[above(file.rel)] = Folder(root, above(file.rel), make=True)
                temps[file] = _write_temp(file.source, folders[above(file.rel)].path, file.mode, moved, numbers)
            except (OSError, FileProblem) as error:
                stop_if_fatal(error, root)
                found.append((file, None, None, error))
            except Exception as error:  # the caller wants to stop, but what is copied stays
                stopped = error
                break
        if numbers:
            try:
                _settle(numbers)
            except OSError as error:
                _exact(error)
                raise
        while numbers:
            os.close(numbers.pop())  # Windows does not rename open files
        for file, (temp, copied) in list(temps.items()):
            target = folders[above(file.rel)].at(file.rel)
            try:
                if exists(target):
                    raise FileProblem(CHANGED if entry(target) else IN_THE_WAY)
                patient(rename, temp, target)
                del temps[file]
                found.append((file, copied, entry(target), None))
            except FileExistsError:
                found.append((file, None, None, FileProblem(CHANGED)))
            except (OSError, FileProblem) as error:
                stop_if_fatal(error, root)
                found.append((file, None, None, error))
        if changed := {folders[above(file.rel)].path for file, _, _, error in found if error is None}:
            save_names(*changed, sure=False)
        if any(error is None and placed is None for _, _, placed, error in found):
            raise OSError(errno.ENODEV, UNPLUGGED)
    finally:
        for number in numbers:
            os.close(number)
        for temp, _ in temps.values():
            try:
                os.unlink(temp)
            except OSError:
                pass
        for folder in folders.values():
            folder.close()
    yield from found
    if stopped:
        raise stopped


@dataclass(frozen=True)
class Traits:
    """What the filesystem under a folder can store."""
    case_blind: bool
    plain_names: bool   # refuses characters such as ? and :
    links: bool
    modes: bool


def traits(root):
    with Folder(root) as place:
        return _traits(place.path)


def _traits(folder):
    stem = os.path.join(folder, f"{PREFIX}probe-{secrets.token_hex(4)}")
    made = []

    def attempt(action, path):
        try:
            action(path)
        except OSError as error:
            if is_fatal(error):
                raise
            return False
        made.append(path)
        return True

    def touch(path):
        with open(path, "x"):
            pass
    try:
        touch(stem)
        made.append(stem)
        os.chmod(stem, 0o600) if os.stat(stem).st_mode & 0o77 else None
        return Traits(
            case_blind=exists(os.path.join(folder, os.path.basename(stem).upper())),
            plain_names=not attempt(touch, stem + "?:"),
            links=attempt(lambda p: os.symlink("x", p), stem + "-link"),
            modes=not os.stat(stem).st_mode & 0o77)
    finally:
        for path in made:
            try:
                os.unlink(path)
            except OSError:
                pass  # remove_stale_temps() does it next time


def portable(rel):
    """Spell a path so that exFAT and NTFS accept it: what?.txt -> what%3F.txt"""
    def fix(part):
        out = re.sub(r'[<>:"\\|?*\x00-\x1f]', lambda m: f"%{ord(m[0]):02X}", part)
        if out[-1] in " .":
            out = out[:-1] + f"%{ord(out[-1]):02X}"
        return out
    return "/".join(map(fix, rel.split("/")))


class _Capitals(dict):
    def __missing__(self, code):
        letter, capital = chr(code), chr(code).upper()
        self[code] = ord(capital) if len(capital) == 1 and capital.lower() == letter else code
        return self[code]


_capitals = _Capitals()


def fold(name):
    """What a case-blind drive compares. To str.casefold(), straße and strasse would be the same too."""
    return name.translate(_capitals)


def has_name(root, rel):
    """Whether root/rel exists with exactly these upper and lower case letters."""
    for part in rel.split("/"):
        if part not in os.listdir(root):
            return False
        root = os.path.join(root, part)
    return True


def _move(root, old, new):
    """respell() where a.txt and A.txt are two names."""
    here, there, moved = "", "", []
    for before, after in zip(old.split("/"), new.split("/")):
        here, there = here + before, there + after
        if here != there:
            with Folder(root, above(here)) as one, Folder(root, above(there)) as other:
                try:
                    taken = os.lstat(other.at(there))
                except FileNotFoundError:
                    os.rename(one.at(here), other.at(there))
                    moved.append((here, there))
                    here = there
                else:  # both folders exist, so only what is in them moves
                    if there == new or not _own(taken):
                        raise FileExistsError(errno.EEXIST, "another file has this name")
        here, there = here + "/", there + "/"
    prune_empty_parents(root, moved[-1][0])
    return moved


def respell(root, old, new, case_blind=True):
    """Change only the upper and lower case of a path below root. Returns [(from, to)]: folders move as a whole."""
    if not WINDOWS and not case_blind:
        return _move(root, old, new)
    done, direct, moved = "", False, []
    if WINDOWS:
        from .windows import api
        direct = api.file_system(root) in ("NTFS", "ReFS")
    for before, after in zip(old.split("/"), new.split("/")):
        if before != after:
            with Folder(root, done[:-1]) as folder:
                now, wanted = folder.at(before), folder.at(after)
                if direct:
                    patient(os.rename, now, wanted)
                else:  # on exFAT, both systems say yes and do nothing, so it takes another name in between
                    between = _free_name(longer(wanted, " (renaming)"))
                    patient(os.rename, now, between)
                    try:
                        patient(os.rename, between, wanted)
                    except OSError:
                        patient(os.rename, between, now)
                        raise
            moved.append((done + before, done + after))
        done += after + "/"
    return moved


def case_clashes(names, there=()):
    """Names that cannot coexist with another one on a case-blind drive, where those in there are already."""
    seen, clashes = {}, set()
    for name in sorted(names, key=lambda name: (name not in there, name)):
        if seen.setdefault(fold(name), name) != name:
            clashes.add(name)
    return clashes


def spelling(names):
    """How a case-blind drive spells paths, with these on it: a function for one path.

    A folder keeps the name it has, so Others/a and others/b end up in the same one.
    """
    known = {"": ""}

    def spell(rel):
        key = fold(rel)
        if key not in known:
            folder, slash, name = rel.rpartition("/")
            known[key] = spell(folder) + slash + name
        return known[key]
    for name in names:
        spell(name)
    return spell


def remove_stale_temps(root):
    """Delete our own half-written and trial files left by a crash or unplugged drive."""
    for folder, folders, files in os.walk(root):
        if WINDOWS:  # it would go through junctions, to other folders of the computer
            folders[:] = [name for name in folders if not os.path.isjunction(os.path.join(folder, name))]
        for name in files:
            if name.startswith((PREFIX + "tmp-", PREFIX + "probe-")):
                with contextlib.suppress(OSError, FileProblem):
                    rel = os.path.relpath(os.path.join(folder, name), root).replace(os.sep, "/")
                    with Folder(root, above(rel)) as place:
                        os.unlink(place.at(rel))
