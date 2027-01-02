"""Ubuntu can have the folders Others and others. On an exFAT drive they are one folder.

So its name there does not tell which of the two a file belongs to. For a sync, the files on such a drive are
listed as the computer calls them. Otherwise they would seem to have moved from one folder to the other.
"""
import os

from . import fsops
from .fsops import FileProblem, fold
from .moves import folders_of


def _spelled(names):
    found = {}
    for folder in folders_of(names):
        found.setdefault(fold(folder), set()).add(folder)
    return found


class Capitals:
    def __init__(self, here, there, known, odd=()):
        """here and there are the files on the computer and the drive, and known those of the last run.

        odd are the folders and files that the drive called differently after the last run, by their names there.
        """
        now, before = _spelled(here), _spelled(known)
        self.spelled = {**before, **now}
        self.several = {key for names in (now, before) for key, folders in names.items() if len(folders) > 1}
        places = folders_of(there)
        self.odd = {place for place in places if place in odd or fold(place) in self.several}
        self.own, self.twins = {}, set()
        for rel in sorted(here, reverse=True):  # of two files with one name, the first is the one that is copied
            if self.own.setdefault(fold(rel), rel) != rel:
                self.twins.add(fold(rel))
            self.own[fold(rel)] = rel
        self.own.update((fold(rel), rel) for rel in there if rel in here)
        self.own.update((fold(rel), rel) for rel in known)
        self.odd_files = {rel for rel in there if (rel in odd or fold(rel) in self.twins)
                          and self.own.get(fold(rel), rel).split("/")[-1] != rel.split("/")[-1]}
        self.shared = {fold(folder) for folder in folders_of(rel for rel in there if fold(rel) in self.own)}
        same = {folder for folders in self.spelled.values() for folder in folders}
        self.needed = bool(self.odd or self.odd_files or places - same)

    def named(self, rel):
        """What the computer calls a file on the drive."""
        parts, own = rel.split("/"), self.own.get(fold(rel))
        other = own or self._beside(parts)
        if not other:
            return rel
        other = other.split("/")
        for end in range(1, len(parts)):
            place = "/".join(rel.split("/", end)[:end])
            if end <= len(other) and (place in self.odd or not own and fold(place) not in self.shared):
                parts[end - 1] = other[end - 1]
        if rel in self.odd_files:
            parts[-1] = other[-1]
        return "/".join(parts)

    def _beside(self, parts):
        """The folder on the computer that a new file from the drive belongs to."""
        for end in range(len(parts) - 1, 0, -1):
            place = "/".join(parts[:end])
            folders = self.spelled.get(fold(place))
            if folders:
                return place if place in folders else min(folders)
        return None

    def translate(self, scan):
        for bad, why in list(scan.unreadable.items()):  # not gone, by none of its names
            for name in (*self.spelled.get(fold(bad), ()), self.own.get(fold(bad))):
                if name:
                    scan.unreadable.setdefault(name, why)
        if not self.needed:
            return
        files = {self.named(rel): entry for rel, entry in scan.files.items()}
        scan.files.clear()
        scan.files.update(files)

    def apart(self, one, two):
        """Whether these names of a file differ in a folder that the computer has more than once."""
        ones, others = one.split("/")[:-1], two.split("/")[:-1]
        return any(a != b and fold("/".join(ones[:end])) in self.several
                   for end, (a, b) in enumerate(zip(ones, others), 1))

    def settle(self, root, names, raw):
        """Afterwards, give the folders on the drive their names from the computer. Returns those where this failed.

        names are the files in both places now, and raw the folders that the drive had before.
        """
        spell, spelled, left = fsops.spelling(sorted(raw)), _spelled(names), set()
        for rel in self.odd_files:
            own = self.own[fold(rel)]
            if own in names and (fold(rel) in self.twins or not self._respell(root, rel, own)):
                left.add(rel)
        wanted = {fold(folder) for folder in sorted(folders_of(names)) if spell(folder) != folder} | self.several
        for key in sorted(wanted, key=lambda key: key.count("/")):
            folders = spelled.get(key, ())
            if len(folders) != 1:
                continue
            place = _really(root, key)
            if place and not self._respell(root, place, next(iter(folders))):
                left.add(place)
        return left

    @staticmethod
    def _respell(root, place, name):
        """Give something on the drive the last part of its name from the computer. Returns whether it has it then."""
        new = "/".join([*place.split("/")[:-1], name.split("/")[-1]])
        try:
            if new != place:
                fsops.respell(root, place, new)
        except (OSError, FileProblem) as error:  # a program uses it
            fsops.stop_if_fatal(error, root)
            return False
        return True


def _really(root, key):
    """What the drive calls a folder now, or None."""
    place = ""
    for part in key.split("/"):
        try:
            with fsops.Folder(root, place) as folder:
                name = next((name for name in os.listdir(folder.path) if fold(name) == part), None)
        except (OSError, FileProblem) as error:
            fsops.stop_if_fatal(error, root)
            return None
        if name is None:
            return None
        place = f"{place}/{name}" if place else name
    return place
