"""Files and folders that only got another name or place, so that they need not be copied again.

What was renamed on the drive is noted there first. Older versions find their files with these notes, and a run
that was cut off in the middle can tell what it has done.
"""
from . import fsops
from .fsops import FileProblem, Folder, above


def safe(rel):
    """Whether a path from a drive stays below the folder that it belongs to."""
    parts = (rel.replace("\\", "/") if fsops.WINDOWS else rel).split("/")
    return "\0" not in rel and not any(part in ("", ".", "..") for part in parts) and not (
        fsops.WINDOWS and ":" in rel)


class Renames:
    """What one run renamed: whole folders first, and then single files."""

    def __init__(self, folders=(), files=(), blind=False, finished=False):
        self.folders, self.files, self.blind, self.finished = dict(folders), dict(files), blind, finished
        key = self._key = fsops.fold if blind else lambda rel: rel
        self._folders = {key(old): new for old, new in self.folders.items()}
        self._files = {key(old): new for old, new in self.files.items()}

    @classmethod
    def read(cls, data):
        """From the drive, so it may be damaged or made by someone else. Raises ValueError."""
        parts = [data.get(name) for name in ("folders", "files")] if isinstance(data, dict) else [None]
        if not all(isinstance(part, dict) and all(isinstance(new, str) for new in part.values()) for part in parts):
            raise ValueError("this is not a list of renamed files")
        parts = [{old: new for old, new in part.items() if safe(old) and safe(new)} for part in parts]
        return cls(*parts, data.get("blind") is True, data.get("finished") is True)

    def data(self):
        return {"folders": self.folders, "files": self.files, "blind": self.blind, "finished": self.finished}

    def __bool__(self):
        return bool(self.folders or self.files)

    def now(self, rel):
        """The name that a file has after this run."""
        folder = rel if self._folders else ""
        while folder := above(folder):
            new = self._folders.get(self._key(folder))
            if new:
                rel = new + rel[len(folder):]
                break
        return self._files.get(self._key(rel), rel) if self._files else rel

    def done(self, root):
        """Those that took place, after a run that may have been cut off. Each new name was free before."""
        def there(part):
            return {old: new for old, new in part.items() if fsops.exists(fsops.at(root, new))}
        return Renames(there(self.folders), there(self.files), self.blind)

    def carry_out(self, root):
        """Rename everything. Returns what was possible, such as not for a file that another program holds."""
        done = {}, {}
        for part, into in zip((self.folders, self.files), done):
            for old, new in part.items():
                try:
                    move(root, old, new)
                except (OSError, FileProblem) as error:
                    fsops.stop_if_fatal(error, root)
                else:
                    into[old] = new
        if any(done):
            fsops.save_all(root)
        return Renames(*done, self.blind)


def move(root, old, new):
    """Rename a file or folder below root, without passing through a link or replacing anything."""
    with Folder(root, above(old)) as here, Folder(root, above(new), make=True) as there:
        fsops.patient(fsops.rename, here.at(old), there.at(new))
    fsops.prune_empty_parents(root, old)


def folders_of(names):
    """Every folder that these files are in, at any depth."""
    found = set()
    for rel in names:
        while (rel := above(rel)) and rel not in found:
            found.add(rel)
    return found


def _inside(one, other):
    return one == other or one.startswith(other + "/") or other.startswith(one + "/")


def plan(pairs, stored, staying, blind=False):
    """Turn {new name: old name} into Renames, with whole folders where a folder was renamed or moved.

    stored are all names on that side now, and staying are those that files have to have there afterwards.
    """
    key = fsops.fold if blind else lambda rel: rel
    there = {*map(key, stored), *map(key, folders_of(stored))}
    used = set(map(key, folders_of(staying)))
    renames, tried = Renames(blind=blind), set()
    for new, old in sorted(pairs.items(), key=lambda pair: pair[1]):
        if renames.now(old) != old:
            continue  # its folder is renamed already
        ones, others, same = old.split("/"), new.split("/"), 0
        while same < min(len(ones), len(others)) - 1 and ones[-1 - same] == others[-1 - same]:
            same += 1
        for cut in range(same, 0, -1):  # the largest folder first
            here, place = "/".join(ones[:-cut]), "/".join(others[:-cut])
            if (here, place) in tried:
                continue
            tried.add((here, place))
            if key(here) in used or key(place) in there or _inside(key(here), key(place)):
                continue
            renames = Renames({**renames.folders, here: place}, (), blind)
            there |= {key(place), *map(key, folders_of([place]))}
            break
    files = {}
    for new, old in pairs.items():
        now = renames.now(old)
        if now != new and key(new) not in there:
            files[now] = new
            there.add(key(new))
    return Renames(renames.folders, files, blind)
