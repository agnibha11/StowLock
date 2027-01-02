"""Two-way sync between a folder on the computer and one on the drive.

The baseline records what both sides looked like after the last sync, which is
how a deletion on one side is told apart from a new file on the other.
"""
import dataclasses
import json
import os
import re
import shutil
import stat
from datetime import datetime

from . import fsops, moves, system
from .backup import is_stamp, next_stamp
from .capitals import Capitals
from .fsops import Entry, FileProblem, Result

MARKER = fsops.PREFIX + "job"


class TooManyDeletions(Exception):
    def __init__(self, count, side):
        self.count, self.side = count, side
        super().__init__(f"{count} files are missing from the {side}. "
                         "If you deleted them on purpose, confirm the deletion")


def mark(mount, folder, job_id):
    """Note on the drive whose folder this is. It is saved at once, in case the drive is pulled out."""
    fsops.make_folder(mount, folder)
    with fsops.Folder(mount, os.path.relpath(folder, mount).replace(os.sep, "/")) as place:
        fsops.save(place.at(MARKER), job_id.encode())
        fsops.hide(place.at(MARKER))


def check_mark(folder, job_id):
    """Whether the note is there. A folder of another job is refused."""
    try:
        if not stat.S_ISREG(os.lstat(os.path.join(folder, MARKER)).st_mode):
            return False
        with open(os.path.join(folder, MARKER), errors="replace") as file:
            owner = file.read(100).strip()
    except (FileNotFoundError, NotADirectoryError):
        owner = ""
    if owner != job_id and re.fullmatch("[0-9a-f]{8}", owner):  # not what a cut-off write leaves behind
        raise FileExistsError(f"the folder {system.short(folder)} belongs to another job")
    return owner == job_id


def claim(mount, folder, job_id, finished):
    """Make sure that a job's folder on the drive is its own.

    The drive may have been pulled out before the folder of a new job was saved. Then it is made
    again, and this returns True. Once a job has finished, a missing folder means something else.
    """
    if check_mark(folder, job_id):
        return False
    if finished:
        raise FileNotFoundError(f"the folder {system.short(folder)} is missing")
    mark(mount, folder, job_id)
    return True


def load_baseline(path):
    """Returns {name: (computer, drive)}, and the same from before for what the last run may not have finished.

    The third is for Capitals: the folders that have another name on the drive.
    """
    def pair(raw):
        return raw and (Entry(*raw[0]), Entry(*raw[1]))
    try:
        with open(path, encoding="utf-8", errors="surrogateescape") as file:
            raw = json.load(file)
        odd = set(map(str, raw.pop("", (None, ()))[1]))
        base = {rel: pair(found) for rel, found in raw.items() if found[0]}
        return base, {rel: pair(found[2]) for rel, found in raw.items() if len(found) > 2}, odd
    except FileNotFoundError:
        return {}, {}, set()
    except (ValueError, TypeError, AttributeError, LookupError, RecursionError):
        return {}, {}, set()  # damaged: fall back to a merge that deletes nothing


def save_baseline(path, base, unsure=(), odd=()):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    temp = path + ".new"

    def pair(found):
        return [[one.size, one.mtime_ns, one.link, None, one.number, one.changed, one.sum] for one in found]
    raw = {rel: pair(found) for rel, found in base.items()}
    for rel in unsure:
        raw[rel] = [*raw.get(rel, (None, None)), unsure[rel] and pair(unsure[rel])]
    if odd:
        raw[""] = [None, sorted(odd)]
    with open(temp, "w", encoding="utf-8", errors="surrogateescape") as file:
        json.dump(raw, file)
        file.flush()
        os.fsync(file.fileno())
    system.patient(os.replace, temp, path)


def conflict_name(rel, side, taken):
    stem, ext = os.path.splitext(rel)
    when = datetime.now().strftime("%Y-%m-%d %H%M%S")
    name, number = fsops.longer(stem, f" (conflict, {side} copy {when}){ext}"), 2
    while name in taken:
        name = fsops.longer(stem, f" (conflict, {side} copy {when} {number}){ext}")
        number += 1
    return name


def _in(places, rel):
    """Whether a file is one of these files or in one of these folders, apart from upper and lower case."""
    rel = fsops.fold(rel)
    return any(rel == place or rel.startswith(place + "/") for place in places)


class Syncer:
    SIDES = ("computer", "drive")

    def __init__(self, job_id, computer, drive, archive, baseline,
                 patterns=fsops.DEFAULT_EXCLUDES):
        self.job_id = job_id
        self.roots = (system.long(computer), system.long(drive))
        base = os.path.commonpath([os.path.abspath(drive), os.path.abspath(archive)])
        self.archive = system.long(archive)
        self.base, self.place = system.long(base), os.path.relpath(archive, base).replace(os.sep, "/")
        self.baseline = baseline
        self.patterns = patterns
        self.result, self.moved = Result(), None

    def run(self, allow_deletes=False, progress=None, now=None, moved=None):
        """Returns a Result. progress is called before each file, and moved with the size of each piece copied."""
        computer, drive = self.roots
        self.moved = moved
        if not os.path.isdir(computer):
            raise FileNotFoundError(f"the folder {system.short(computer)} is missing")
        if not check_mark(drive, self.job_id):
            raise FileNotFoundError(f"the folder {system.short(drive)} is missing")
        for root in self.roots:
            fsops.remove_stale_temps(root)
        scans = [fsops.scan(root, self.patterns) for root in self.roots]
        can = [fsops.traits(root) for root in self.roots]
        self.modes = [t.modes for t in can]
        base, unsure, odd = load_baseline(self.baseline)
        self.capitals = None
        if can[1].case_blind and not can[0].case_blind:
            self.capitals = Capitals(scans[0].files, scans[1].files, {**unsure, **base}, odd)
            self.capitals.translate(scans[1])
            odd = self.capitals.odd
        for rel, before in unsure.items():
            # The last run was cut off soon after it changed this file on the drive, which may have forgotten it.
            # That must not be taken for a change that somebody made there.
            if not scans[1].unknown(rel) and scans[1].files.get(rel) != base.get(rel, (None, None))[1]:
                base.pop(rel, None)
                if before:
                    base[rel] = before
        unseen = {rel: before for rel, before in unsure.items() if scans[1].unknown(rel)}
        self.before = dict(unseen)
        result = self.result = Result()
        for side, found in enumerate(scans):
            for bad, why in found.unreadable.items():
                result.problems.append([system.short(fsops.at(self.roots[side], bad)), why])

        waiting = self._follow_case(scans, base, can, result) if system.WINDOWS or any(t.case_blind for t in can) else ()
        if self._follow_renames(scans, base, can, waiting, result):
            save_baseline(self.baseline, base, self.before, odd)
        names = set(scans[0].files) | set(scans[1].files) | set(base)
        names = {n for n in names if not (scans[0].unknown(n) or scans[1].unknown(n)
                                          or fsops.excluded(n, self.patterns) or waiting and _in(waiting, n))}
        for side in (0, 1):
            if can[side].case_blind:
                # Only an addition on the other side can clash here, and not with a file that is deleted now.
                going = {rel for rel in base for one in (0, 1)
                         if rel not in scans[one].files and scans[1 - one].files.get(rel) == base[rel][1 - one]}
                known = {*base, *(rel for rel in scans[0].files if rel in scans[1].files)}
                for rel in fsops.case_clashes((set(scans[0].files) | set(scans[1].files)) - going, known):
                    if rel in names and rel not in known:
                        names.discard(rel)
                        result.problems.append([rel, "another file has the same name apart "
                                                     "from upper/lower case"])

        deletes, copies, clashes = [], [], []
        for rel in sorted(names):
            now_ = [scans[0].files.get(rel), scans[1].files.get(rel)]
            old = base.get(rel, (None, None))
            try:
                changed = [now_[side] != old[side] or self._other_content(side, rel, now_[side], old[side]) for side in (0, 1)]
            except (OSError, FileProblem) as error:  # the next run has to look again
                fsops.stop_if_fatal(error, drive)
                result.problems.append([rel, fsops.explain(error)])
                continue
            if not any(changed):
                if now_[0]:
                    base[rel] = tuple(dataclasses.replace(one, sum=before.sum) for one, before in zip(now_, old))
                continue
            if now_[0] is None and now_[1] is None:
                base.pop(rel, None)
            elif all(changed) or (now_[0] and now_[1]):
                if now_[0] is None or now_[1] is None:
                    copies.append((rel, 0 if now_[0] else 1, now_))  # an edit beats a deletion
                elif self._equal(rel, now_):
                    base[rel] = (now_[0], now_[1])
                elif all(changed):
                    clashes.append((rel, now_))
                else:
                    copies.append((rel, changed.index(True), now_))
            else:
                side = changed.index(True)
                if now_[side] is None:
                    deletes.append((rel, 1 - side, now_))
                else:
                    copies.append((rel, side, now_))

        if not allow_deletes:
            for side in (0, 1):  # side the files vanished from
                count = sum(1 for _, victim, _ in deletes if victim == 1 - side)
                emptied = not scans[side].files and count > 3
                if emptied or (count > 10 and count > len(base) / 2):
                    raise TooManyDeletions(count, self.SIDES[side])
        for side in (0, 1):
            arriving = [now_[source] for _, source, now_ in copies if source != side]
            arriving += [now_[1 - side] for _, now_ in clashes]
            needed = sum(fsops.room_for(file, self.roots[side]) for file in arriving)
            if needed > shutil.disk_usage(self.roots[side]).free:
                raise OSError(f"not enough space on the {self.SIDES[side]}")

        existing = list(filter(is_stamp, os.listdir(self.archive))) if os.path.isdir(self.archive) else []
        aside = self.base, f"{self.place}/{next_stamp(existing, now)}"
        total, number, finished = len(deletes) + len(copies) + len(clashes), 0, False
        new = [fsops.Copy(rel, (computer, rel), now_[0], None, self._mode(0, None))
               for rel, source, now_ in copies if source == 0 and now_[1] is None]
        fresh = {file.rel for file in new}
        copies = [item for item in copies if item[0] not in fresh]

        def start(file):
            nonlocal number
            number += 1
            if progress:
                progress(number, total, file.rel)

        def one_by_one(work, items):
            nonlocal number
            for item in items:
                number += 1
                if progress:
                    progress(number, total, item[0])
                try:
                    work(item, base, aside, result, names)
                except (OSError, FileProblem) as error:
                    fsops.stop_if_fatal(error, drive)
                    result.problems.append([item[0], fsops.explain(error)])
        try:
            one_by_one(self._delete, deletes)  # first, as a folder may have become a file, or a file a folder
            for file, copied, placed, error in fsops.put_all(new, drive, aside, moved, start):
                if error is None:
                    self._on_drive(file.rel, base)
                    base[file.rel] = copied, dataclasses.replace(placed, sum=copied.sum)
                    result.copied += 1
                    result.bytes += copied.size
                else:
                    result.problems.append([file.rel, fsops.explain(error)])
            one_by_one(self._copy, copies)
            one_by_one(self._conflict, clashes)
            if total:
                old = fsops.at(*aside)
                fsops.save_names(drive, *([old] if fsops.exists(old) else ()))
            if self.capitals:
                odd = self.capitals.settle(drive, base, scans[1].folders)
            finished = True
        finally:
            save_baseline(self.baseline, base, unseen if finished else self.before, odd)
        return result

    def _on_drive(self, rel, base):
        """Called before the memory of a file that was just changed on the drive is updated."""
        self.before.setdefault(rel, base.get(rel))

    def _follow_case(self, scans, base, can, result):
        """After a.txt became A.txt on one side, rename it on the other one too.

        A case-blind drive has the new name already, so it could neither copy the one nor delete the other.
        Returns the files and folders that are in use there. They wait for the next run as they are: otherwise
        a whole folder would go into the archive and be copied again, just for its name.
        """
        waiting = []
        for side in (0, 1):
            here, there = scans[side].files, scans[1 - side].files
            single = {}
            for rel in there:
                if rel not in here:
                    single.setdefault(fsops.fold(rel), []).append(rel)
            for rel in [r for r in here if r not in there] if single else ():
                old = single.get(fsops.fold(rel), ())
                if len(old) != 1 or old[0] not in there or rel in there or rel in base and old[0] not in base:
                    continue  # a new file, or it was renamed on the other side, or came along with its folder
                if _in(waiting, rel) or self.capitals and self.capitals.apart(rel, old[0]):
                    continue
                try:
                    moved = fsops.respell(self.roots[1 - side], old[0], rel, can[1 - side].case_blind)
                except (OSError, FileProblem) as error:
                    fsops.stop_if_fatal(error, self.roots[1])
                    if can[1 - side].case_blind:
                        parts = old[0].split("/")
                        other = next(n for n, (one, two) in enumerate(zip(parts, rel.split("/"))) if one != two)
                        place = "/".join(parts[:other + 1])
                        waiting.append(fsops.fold(place))
                        result.problems.append([system.short(self._path(1 - side, place)), fsops.explain(error)])
                    continue
                for start, new in moved:
                    alone = start in there  # a file, so that the whole list is not searched for each of many
                    for names in (there, base):
                        for name in [n for n in ((start,) if alone else names)
                                     if n in names and (n == start or n.startswith(start + "/"))]:
                            now = new + name[len(start):]
                            names.setdefault(now, names[name])
                            del names[name]
                            if names is there:  # another part of its name may still have to change
                                same = single.get(fsops.fold(now), [])
                                same[:] = [now if n == name else n for n in same]
        return waiting

    def _follow_renames(self, scans, base, can, waiting, result):
        """Rename files and folders on one side that were renamed or moved on the other. Returns whether any were.

        It is the same file if the computer says so, or if it has the same size, date and content.
        """
        any_ = False
        for side in (0, 1):
            here, there, other = scans[side].files, scans[1 - side].files, 1 - side

            def left_out(rel):
                return (scans[0].unknown(rel) or scans[1].unknown(rel) or fsops.excluded(rel, self.patterns)
                        or waiting and _in(waiting, rel))
            fresh = [rel for rel, item in here.items() if rel not in base and rel not in there and item.link is None]
            gone = {}
            for rel, pair in base.items() if fresh else ():
                if rel not in here and pair[other] and pair[side].link is None and there.get(rel) == pair[other] and not left_out(rel):
                    gone.setdefault((pair[side].size, pair[side].mtime_ns), []).append(rel)
            pairs, taken = {}, set()
            for rel in sorted(fresh) if gone else ():
                item = here[rel]
                likely = [old for old in gone.get((item.size, item.mtime_ns), ()) if old not in taken]
                if likely and not left_out(rel) and (old := self._same_as(side, rel, item, likely, base)):
                    pairs[rel] = old
                    taken.add(old)
            if not pairs:
                continue
            staying = [*here, *(rel for rel, item in there.items() if rel not in base or base[rel][other] != item),
                       *(f"{bad}/-" for scan in scans for bad in scan.unreadable)]
            done = moves.plan(pairs, there, staying, can[other].case_blind).carry_out(self.roots[other])
            singles = set(done.files.values())
            for rel in [rel for rel in {**there, **base} if done.now(rel) != rel]:
                new = done.now(rel)
                if other and rel in base:
                    self._on_drive(rel, base), self._on_drive(new, base)
                if rel in there:
                    there[new] = there.pop(rel)
                    result.moved += 1
                if rel in base:
                    both = base[new] = list(base.pop(rel))
                    if new in singles and both[other].changed in (None, there[new].changed):  # renaming it touched it
                        now = fsops.entry(self._path(other, new))
                        if now == there[new]:
                            there[new], both[other] = now, dataclasses.replace(now, sum=both[other].sum)
                    if pairs.get(new) == rel:
                        both[side] = dataclasses.replace(here[new], sum=both[side].sum)
                any_ = True
        return any_

    def _same_as(self, side, rel, item, likely, base):
        """Which of these files that are missing on this side is now called rel there."""
        if item.number and item.changed:
            for old in likely:
                if (base[old][side].number, base[old][side].changed) == (item.number, item.changed):
                    return old
        ends, mine = rel.split("/")[::-1], None

        def alike(old):
            return next((n for n, (one, two) in enumerate(zip(ends, old.split("/")[::-1])) if one != two), len(ends))
        for old in sorted(likely[:50], key=alike, reverse=True)[:5] if item.size else ():
            try:
                if base[old][0].sum:
                    mine = mine or fsops.content_sum(self._path(side, rel), self._tick)
                    found = mine == base[old][0].sum
                else:
                    found = fsops.same_content(self._path(side, rel), self._path(1 - side, old))
            except (OSError, FileProblem):
                return None  # copying it will say why
            if found:
                return old
        return None

    def _other_content(self, side, rel, now, old):
        """Whether a program changed a file and then set its old date again, as VeraCrypt does."""
        if not now or not now.changed or not old.changed or now.changed == old.changed or now.link is not None:
            return False
        if old.sum:
            return fsops.content_sum(self._path(side, rel), self._tick) != old.sum
        return not fsops.same_content(self._path(0, rel), self._path(1, rel))

    def _tick(self, _=0):
        if self.moved:
            self.moved(0)

    def _path(self, side, rel):
        return fsops.at(self.roots[side], rel)

    def _equal(self, rel, now_):
        try:
            return fsops.same_content(self._path(0, rel), self._path(1, rel))
        except OSError:
            return False

    def _delete(self, item, base, aside, result, names):
        rel, side, now_ = item
        if fsops.entry(self._path(side, rel)) != now_[side]:
            raise FileProblem("the file changed meanwhile; it will be retried")
        if fsops.entry(self._path(1 - side, rel)) is not None and fsops.has_name(self.roots[1 - side], rel):
            raise FileProblem("the file came back meanwhile; it will be retried")
        fsops.move_aside(self.roots[side], rel, aside)
        fsops.prune_empty_parents(self.roots[side], rel)
        if side:
            self._on_drive(rel, base)
        base.pop(rel, None)
        result.removed += 1

    def _copy(self, item, base, aside, result, names):
        rel, source, now_ = item
        copied, placed = fsops.put((self.roots[source], rel), self.roots[1 - source], rel,
                                   aside, expect=now_[1 - source],
                                   mode=self._mode(source, now_[1 - source]), moved=self.moved)
        if source == 0:
            self._on_drive(rel, base)
        placed = dataclasses.replace(placed, sum=copied.sum)
        base[rel] = (copied, placed) if source == 0 else (placed, copied)
        result.copied += 1
        result.bytes += copied.size

    def _mode(self, source, existing):
        """Permissions for a copy. A drive without permissions must not loosen ours."""
        if self.modes[source]:
            return None
        return existing.mode if existing and existing.mode is not None else 0o644

    def _conflict(self, item, base, aside, result, names):
        """Keep both: the newer keeps the name, the older gets a conflict name."""
        rel, now_ = item
        winner = 0 if now_[0].mtime_ns >= now_[1].mtime_ns else 1
        loser = 1 - winner
        spare = self._spare(rel, loser, base)
        if not spare:
            spare = conflict_name(rel, self.SIDES[loser], names)
            names.add(spare)
            # Copy rather than rename, so a failure halfway leaves both originals.
            mine = self.roots[loser], rel
            first, second = fsops.put(mine, self.roots[winner], spare, expect=None,
                                      mode=self._mode(loser, now_[winner]), moved=self.moved)
            kept, twin = fsops.put(mine, self.roots[loser], spare, expect=None, moved=self.moved)
            self._on_drive(spare, base)
            base[spare] = (second, twin) if winner == 0 else (twin, second)
        self._copy((rel, winner, now_), base, aside, result, names)
        result.conflicts.append(spare)

    def _spare(self, rel, side, base):
        """The copy that an earlier try made before it failed, as when a program holds the file for hours."""
        ext = os.path.splitext(rel)[1]
        start = conflict_name(rel, self.SIDES[side], ())[:-len("2027-01-01 120000)" + ext)]
        for name in base:
            if name.startswith(start) and name.endswith(")" + ext):
                try:
                    if fsops.same_content(self._path(side, rel), self._path(side, name)):
                        return name
                except OSError:
                    pass
        return None
