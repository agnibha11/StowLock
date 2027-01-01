"""Careful file operations shared by backup, sync, restore and import.

Nothing here overwrites or deletes user data directly: old content is always
moved to an archive path first, and new content appears by atomic rename.
"""
from __future__ import annotations

import errno
import fnmatch
import os
import re
import secrets
import stat
from dataclasses import dataclass, field

PREFIX = ".stowlock-"
TOLERANCE_NS = 2_000_000_000  # FAT stores times to two seconds
DEFAULT_EXCLUDES = (
    "lost+found", ".Trash-*", "System Volume Information", "$RECYCLE.BIN",
    ".~lock.*#", ".fuse_hidden*",
)


class FileProblem(Exception):
    """One file could not be handled; the rest of the job can continue."""


@dataclass(frozen=True)
class Entry:
    size: int
    mtime_ns: int
    link: str | None = None
    mode: int | None = field(default=None, compare=False)


@dataclass
class Scan:
    files: dict = field(default_factory=dict)
    # Paths we could not read. Anything at or below them is "unknown", not "gone".
    unreadable: dict = field(default_factory=dict)

    def unknown(self, rel):
        return any(bad == "" or rel == bad or rel.startswith(bad + "/")
                   for bad in self.unreadable)


@dataclass
class Result:
    copied: int = 0
    removed: int = 0
    bytes: int = 0
    conflicts: list = field(default_factory=list)
    problems: list = field(default_factory=list)

    @property
    def changed(self):
        return bool(self.copied or self.removed or self.conflicts)

    def as_dict(self):
        return dict(copied=self.copied, removed=self.removed, bytes=self.bytes,
                    conflicts=self.conflicts, problems=self.problems)


def explain(error):
    if isinstance(error, OSError) and error.strerror:
        if error.errno == errno.ENOSPC:
            return "the drive is full"
        if error.errno == errno.EINVAL:
            return "this name or file type is not allowed on that drive"
        return error.strerror
    return str(error)


def is_fatal(error):
    """Errors about the whole drive rather than about one file."""
    return isinstance(error, OSError) and error.errno in (
        errno.ENOSPC, errno.EIO, errno.EROFS, errno.ENODEV, errno.ENXIO, errno.ESHUTDOWN)


def excluded(rel, patterns):
    name = rel.rsplit("/", 1)[-1]
    return name.startswith(PREFIX) or any(
        fnmatch.fnmatchcase(name, p) or fnmatch.fnmatchcase(rel, p) for p in patterns)


def entry(path):
    """Entry for a path, or None when it is missing or not a file or link."""
    try:
        info = os.lstat(path)
    except (FileNotFoundError, NotADirectoryError):
        return None
    if stat.S_ISLNK(info.st_mode):
        return Entry(0, 0, os.readlink(path), None)
    if stat.S_ISREG(info.st_mode):
        return Entry(info.st_size, info.st_mtime_ns, None, info.st_mode & 0o777)
    return None


def scan(root, patterns=DEFAULT_EXCLUDES):
    result = Scan()
    pending = [""]
    while pending:
        base = pending.pop()
        try:
            with os.scandir(os.path.join(root, base)) as items:
                for item in items:
                    rel = f"{base}/{item.name}" if base else item.name
                    if excluded(rel, patterns):
                        continue
                    try:
                        if item.is_dir(follow_symlinks=False):
                            pending.append(rel)
                            continue
                        found = entry(item.path)
                    except OSError as error:
                        result.unreadable[rel] = explain(error)
                        continue
                    if found:
                        result.files[rel] = found
        except OSError as error:
            result.unreadable[base] = explain(error)
    return result


def same_content(one, two):
    first, second = entry(one), entry(two)
    if first is None or second is None:
        return False
    if first.link is not None or second.link is not None:
        return first.link == second.link
    if first.size != second.size:
        return False
    with open(one, "rb") as a, open(two, "rb") as b:
        while True:
            left, right = a.read(1 << 20), b.read(1 << 20)
            if left != right:
                return False
            if not left:
                return True


def close_times(a, b):
    return abs(a.mtime_ns - b.mtime_ns) <= TOLERANCE_NS


def make_parent(root, rel):
    """Create parent folders of root/rel without ever passing through a link."""
    path = root
    for part in rel.split("/")[:-1]:
        path = os.path.join(path, part)
        try:
            os.mkdir(path)
        except FileExistsError:
            if not stat.S_ISDIR(os.lstat(path).st_mode):
                raise FileProblem(f"a file is in the way of the folder {part!r}") from None


def _sync_folder(path):
    try:
        fd = os.open(path, os.O_RDONLY | os.O_DIRECTORY)
    except OSError:
        return
    try:
        os.fsync(fd)
    except OSError:
        pass  # some filesystems cannot flush folders
    finally:
        os.close(fd)


def _private(path, flags):
    return os.open(path, flags, 0o600)


def _free_name(path):
    if not os.path.lexists(path):
        return path
    for number in range(2, 10_000):
        candidate = f"{path}.{number}"
        if not os.path.lexists(candidate):
            return candidate
    raise FileProblem("too many archived copies of this file")


def _write_temp(source, folder, mode=None, moved=None):
    """Copy source next to its destination. Returns (temp path, source Entry)."""
    before = entry(source)
    if before is None:
        raise FileProblem("the file disappeared or is not a regular file")
    temp = os.path.join(folder, f"{PREFIX}tmp-{secrets.token_hex(6)}")
    try:
        if before.link is not None:
            try:
                os.symlink(before.link, temp)
            except PermissionError:
                raise FileProblem("links cannot be stored on that drive") from None
            return temp, before
        # O_NOFOLLOW: the file must not turn into a link after we looked at it.
        fd = os.open(source, os.O_RDONLY | os.O_NOFOLLOW)
        with os.fdopen(fd, "rb") as reader, open(temp, "xb", opener=_private) as writer:
            unsaved = 0
            while chunk := reader.read(1 << 20):
                writer.write(chunk)
                if moved:
                    unsaved += len(chunk)
                    if unsaved >= 32 << 20:  # so that progress means data on the drive
                        writer.flush()
                        os.fdatasync(writer.fileno())
                        unsaved = 0
                    moved(len(chunk))
            writer.flush()
            try:
                os.fchmod(writer.fileno(), (before.mode if mode is None else mode) | 0o600)
            except OSError:
                pass  # exFAT and NTFS have no Unix permissions
            os.fsync(writer.fileno())
        os.utime(temp, ns=(before.mtime_ns, before.mtime_ns))
        if entry(source) != before:
            raise FileProblem("the file was changing while it was copied; it will be retried")
        if os.lstat(temp).st_size != before.size:
            raise FileProblem("the copy came out a different size")
        return temp, before
    except BaseException:
        try:
            os.unlink(temp)
        except OSError:
            pass
        raise


def move_aside(root, rel, archive_root):
    """Move root/rel under archive_root, keeping its relative path."""
    source = os.path.join(root, rel)
    os.makedirs(archive_root, exist_ok=True)
    make_parent(archive_root, rel)
    target = _free_name(os.path.join(archive_root, rel))
    try:
        os.rename(source, target)
    except OSError as error:
        if error.errno != errno.EXDEV:
            raise
        temp, copied = _write_temp(source, os.path.dirname(target))
        os.rename(temp, target)
        if entry(source) != copied:
            raise FileProblem("the file changed while it was being archived") from None
        os.unlink(source)
    return target


def prune_empty_parents(root, rel):
    parent = os.path.dirname(rel)
    while parent:
        try:
            os.rmdir(os.path.join(root, parent))
        except OSError:
            return
        parent = os.path.dirname(parent)


def put(source, root, rel, archive_root=None, expect=..., mode=None, moved=None):
    """Copy source to root/rel, archiving what was there.

    expect is the Entry (or None) the caller saw at the destination. If it has
    changed since, nothing is touched. mode overrides the source permissions.
    moved is called with the size of each piece copied.
    Returns (source Entry, destination Entry).
    """
    os.makedirs(root, exist_ok=True)
    make_parent(root, rel)
    target = os.path.join(root, rel)
    temp, copied = _write_temp(source, os.path.dirname(target), mode, moved)
    try:
        if expect is not ... and entry(target) != expect:
            raise FileProblem("the destination changed meanwhile; it will be retried")
        if os.path.lexists(target):
            if stat.S_ISDIR(os.lstat(target).st_mode):
                raise FileProblem("a folder with the same name is in the way")
            if archive_root is None:
                raise FileProblem("a file with this name already exists")
            move_aside(root, rel, archive_root)
        os.rename(temp, target)
    except BaseException:
        try:
            os.unlink(temp)
        except OSError:
            pass
        raise
    _sync_folder(os.path.dirname(target))
    return copied, entry(target)


@dataclass(frozen=True)
class Traits:
    """What the filesystem under a folder can store."""
    case_blind: bool
    plain_names: bool   # refuses characters such as ? and :
    links: bool
    modes: bool


def traits(folder):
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
            case_blind=os.path.lexists(os.path.join(folder, os.path.basename(stem).upper())),
            plain_names=not attempt(touch, stem + "?:"),
            links=attempt(lambda p: os.symlink("x", p), stem + "-link"),
            modes=not os.stat(stem).st_mode & 0o77)
    finally:
        for path in made:
            os.unlink(path)


def portable(rel):
    """Spell a path so that exFAT and NTFS accept it: what?.txt -> what%3F.txt"""
    def fix(part):
        out = re.sub(r'[<>:"\\|?*\x00-\x1f]', lambda m: f"%{ord(m[0]):02X}", part)
        if out[-1] in " .":
            out = out[:-1] + f"%{ord(out[-1]):02X}"
        return out
    return "/".join(map(fix, rel.split("/")))


def case_clashes(names):
    """Names that cannot coexist with an earlier one on a case-blind drive."""
    seen, clashes = {}, set()
    for name in sorted(names):
        if seen.setdefault(name.casefold(), name) != name:
            clashes.add(name)
    return clashes


def remove_stale_temps(root):
    """Delete our own half-written files left by a crash or unplugged drive."""
    for folder, folders, files in os.walk(root):
        for name in files:
            if name.startswith(PREFIX + "tmp-"):
                try:
                    os.unlink(os.path.join(folder, name))
                except OSError:
                    pass
