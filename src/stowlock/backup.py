"""Versioned one-way backup and restore."""
import bisect
import contextlib
import gzip
import heapq
import io
import json
import os
import re
import secrets
import shutil
import time
import zlib
from datetime import datetime, timedelta, timezone

from . import fsops, moves, system
from .fsops import FileProblem, Result

STAMP = "%Y-%m-%dT%H%M%SZ"
STAMP_RE = re.compile(r"[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{6}Z")
LIST_ROOM = 1 << 30  # bytes of a backup list, enough for several million files
LISTS, OLDER = ".manifests", "manifests"  # the second until 0.8.0
CHECKED = "checked.json"
MOVED, DROPPED = ".moved.json.gz", ".dropped"
# What a list says about each file. The last three are new in 0.8.1.
SIZE, STORED, LINK, DATE, MODE, NUMBER, CHANGED, SUM = range(8)
YEAR = timedelta(days=365)
DAMAGED = "the copy on the drive is damaged"
REPLACED = "the copy on the drive was damaged and has been replaced. Its disk may be failing"
CHECKING = 20  # seconds at most in each run for copies that were made before


def moment(run):
    return datetime.strptime(run, STAMP).replace(tzinfo=timezone.utc)


def spare(runs):
    """Which version to give up when there are too many: one where others are close, for its age.

    So the kept ones are minutes apart at first, then hours, days and months. The oldest goes after a year.
    """
    times = [moment(run) for run in runs]
    if len(runs) < 3 or times[-1] - times[0] > YEAR:
        return runs[0]
    return runs[min(range(1, len(runs) - 1), key=lambda n: (times[n + 1] - times[n - 1]) / (times[-1] - times[n]))]


def is_stamp(name):
    """Whether this is the name of a run. The drive may hold other things, and dates that do not exist."""
    try:
        return bool(STAMP_RE.fullmatch(name)) and datetime.strptime(name, STAMP).year < 9999
    except ValueError:
        return False


def next_stamp(existing, now=None):
    """A run name that always sorts after earlier runs, even if the clock moved."""
    now = (now or datetime.now(timezone.utc)).replace(microsecond=0)
    if existing:
        now = max(now, moment(max(existing)) + timedelta(seconds=1))
    return now.strftime(STAMP)


class _Later(Exception):
    """A large file whose other parts are checked next time."""


def _set_aside(path):
    """A name that the next run deletes, should this one be cut off."""
    aside = os.path.join(os.path.dirname(path), f"{fsops.PREFIX}tmp-{secrets.token_hex(6)}")
    system.patient(fsops.rename, path, aside)
    return aside


def full_label(source):
    """The folder of a source on the drive: home/asha/Documents, or C/Users/asha/Documents."""
    drive, rest = os.path.splitdrive(os.path.normpath(system.short(source)))
    drive = drive.rstrip(":").upper() if drive.endswith(":") else drive
    return "/".join(filter(None, f"{drive}/{rest}".replace(os.sep, "/").split("/"))) or "root"


def source_labels(sources):
    """A short name for each source, kept unique. Until 0.8.0, these were the folders on the drive."""
    labels, used = {}, set()
    for source in sources:
        base = os.path.basename(os.path.normpath(source)) or "root"
        label, number = base, 2
        while label.casefold() in used:
            label, number = f"{base} ({number})", number + 1
        used.add(label.casefold())
        labels[source] = label
    return labels


def _is_list(found):
    """Whether this has the parts and kinds of values that a backup list has."""
    def kinds(part, *allowed):
        return isinstance(found.get(part), dict) and all(type(value) in allowed for value in found[part].values())

    number, text = (int, type(None)), (str, type(None))
    return (isinstance(found, dict) and kinds("names", str) and kinds("links", str) and kinds("sources", str)
            and kinds("files", list) and all(
                len(item) in (5, 8) and type(item[SIZE]) is int and type(item[STORED]) is int and type(item[LINK]) in text
                and all(type(value) in number for value in item[DATE:SUM]) and all(type(value) in text for value in item[SUM:])
                for item in found["files"].values()))


def _same_date(one, two):
    """Whether two dates are the same, apart from what a drive does to them."""
    return abs(one - two) <= fsops.TOLERANCE_NS or fsops.moved_clock(one, two)


def _within(rel, chosen):
    """Whether a path or one of the folders it is in was chosen."""
    while rel and rel not in chosen:
        rel = rel.rpartition("/")[0]
    return bool(rel)


class BackupSet:
    def __init__(self, root):
        self.root = root = system.long(root)
        self.current = os.path.join(root, "current")
        self.versions = os.path.join(root, "versions")
        self.manifests = os.path.join(root, LISTS)
        self.result = Result()

    def _folder(self, name):
        """One of the set's own folders, held open so that nobody can put a link in its place meanwhile."""
        return fsops.Folder(self.root, name)

    def _names(self, name):
        try:
            with self._folder(name) as folder:
                return os.listdir(folder.path)
        except FileNotFoundError:
            return []

    def _stamps(self, folder, suffix=""):
        names = [n[:len(n) - len(suffix)] for n in self._names(folder) if n.endswith(suffix)]
        return sorted(filter(is_stamp, names))

    def runs(self):
        """Restorable points in time, oldest first."""
        return sorted({*self._stamps(LISTS, ".json.gz"), *self._stamps(OLDER, ".json.gz")})

    def _place(self, run):
        """The folder that has the list of this run."""
        name = run + ".json.gz"
        return self._folder(OLDER if name not in self._names(LISTS) and name in self._names(OLDER) else LISTS)

    def _hide_lists(self):
        """People look into the folder of a backup, and need to see only what is theirs there."""
        with self._folder(LISTS) as new:
            fsops.hide(new.path)
        if not os.path.isdir(os.path.join(self.root, OLDER)):
            return
        with self._folder(OLDER) as old, self._folder(LISTS) as new:
            for name in os.listdir(old.path):
                if not fsops.exists(new.at(name)):
                    system.patient(fsops.rename, old.at(name), new.at(name))
            fsops.save_names(new.path, old.path)
        with contextlib.suppress(OSError), self._folder("") as folder:
            os.rmdir(folder.at(OLDER))  # unless something else is in it

    @staticmethod
    def _unpack(path):
        """A list on the drive, or None if it is damaged."""
        try:
            packed = fsops.load(path, LIST_ROOM // 4)
            with gzip.GzipFile(fileobj=io.BytesIO(packed)) as file:
                # Real lists shrink to about a fifth. One made to fill the memory shrinks to a thousandth.
                room = min(LIST_ROOM, max(1 << 26, 100 * len(packed)))
                data = file.read(room + 1)
            # Reading a long list would stop the window for a moment, unless Python gets to do something meanwhile.
            return json.loads(data.decode("utf-8", "surrogateescape"), parse_int=lambda text: int(text)) if len(
                data) <= room else None
        except (gzip.BadGzipFile, EOFError, ValueError, RecursionError, zlib.error):
            return None

    def _save(self, name, data):
        with self._folder(LISTS) as folder:
            fsops.save(folder.at(name), data)

    def _pack(self, name, data):
        self._save(name, gzip.compress(json.dumps(data).encode(errors="surrogateescape"), 6))

    def manifest(self, run):
        """The list of one version. It comes from the drive, so it may be damaged or made by someone else."""
        if not is_stamp(run):
            raise ValueError(f"not a backup version: {run}")
        with self._place(run) as folder:
            found = self._unpack(folder.at(run + ".json.gz"))
        if not _is_list(found):
            raise ValueError("the list of this backup version is damaged")
        for item in found["files"].values():
            item += [None] * (SUM + 1 - len(item))
        return found

    def _newest(self):
        """The newest readable manifest and its run. One that a power cut damaged is put aside, or no backup
        could run again."""
        for run in reversed(self.runs()):
            try:
                return run, self.manifest(run)
            except ValueError:
                pass
            except OSError as error:
                if not fsops.is_damage(error):
                    raise
                continue  # the drive may have it again next time
            with self._place(run) as folder:
                path = folder.at(run + ".json.gz")
                system.patient(os.replace, path, path + ".damaged")
        return "", {}

    def _save_manifest(self, run, data):
        self._pack(run + ".json.gz", data)

    def _note(self, run, renames, finished=True):
        """Write down what a run renames in the backup, before it does so, and then what it did."""
        renames.finished = finished
        self._pack(run + MOVED, renames.data())

    def _renames(self, run):
        """What a run renamed. One that was cut off noted more than it did."""
        try:
            with self._folder(LISTS) as folder:
                found = moves.Renames.read(self._unpack(folder.at(run + MOVED)))
        except (OSError, ValueError) as error:
            if isinstance(error, OSError) and not fsops.is_damage(error):
                raise
            return moves.Renames()
        return found if found.finished else found.done(self.current)

    def _renamed_since(self, run):
        """[(run, what it renamed)] for all later ones."""
        return [(stamp, self._renames(stamp)) for stamp in self._stamps(LISTS, MOVED) if stamp > run]

    def _all_stamps(self):
        return sorted({*self.runs(), *self._stamps("versions"), *self._stamps(LISTS, MOVED)})

    def _use_full_paths(self, previous, can, now):
        """Until 0.8.0, a backup had Documents where it now has home/asha/Documents. Only its folders change.

        Returns {old: new} for the names of sources and for their folders on the drive, or None if it has to go on as
        it is, as with a source called home that is in /home.
        """
        labels = {old: full_label(source) for old, source in previous.get("sources", {}).items()}
        labels = {old: new for old, new in labels.items() if moves.safe(old) and moves.safe(new)}  # others are forged
        key = fsops.fold if can.case_blind else str
        places = {(fsops.portable(old) if can.plain_names else old): (fsops.portable(new) if can.plain_names else new)
                  for old, new in labels.items()}

        def there(rel):
            return fsops.exists(fsops.at(self.current, rel))
        moving = {old: new for old, new in places.items() if old != new and there(old)}
        if not moving:
            return labels, places
        if {key(new.partition("/")[0]) for new in moving.values()} & set(map(key, places)) or any(map(there, moving.values())):
            return None
        run, wish = next_stamp(self._all_stamps(), now), moves.Renames(moving, (), can.case_blind)
        self._note(run, wish, False)
        done = wish.carry_out(self.current)
        if len(done.folders) < len(moving):  # such as while a program on Windows has a file there open
            back = moves.Renames({new: old for old, new in done.folders.items()}).carry_out(self.current)
            left = {old: new for old, new in done.folders.items() if new not in back.folders}
            self._note(run, moves.Renames(left, (), can.case_blind))
            if left:
                raise OSError("the folders of the backup could not be renamed: " + ", ".join(left))
            return None
        self._note(run, done)
        return labels, places

    def _follow(self, wanted, stored, before, staying, blind, run, tick):
        """Rename files and folders in the backup that were renamed or moved on the computer. Returns what was done.

        A file is the same one if the computer says so, or if it has the same size, date and content.
        """
        fresh = [rel for rel, (_, item) in wanted.items() if rel not in stored and item.link is None]
        by_number, by_name, by_date = {}, {}, {}
        for rel, there in stored.items() if fresh else ():
            item = before.get(rel)
            if not item or there.link is not None or item[SIZE] != there.size or not _same_date(
                    item[STORED], there.mtime_ns) or rel in staying:
                continue
            if rel in wanted and (wanted[rel][1].size, wanted[rel][1].mtime_ns) == (item[SIZE], item[DATE]):
                continue
            about = item[SIZE], item[DATE]
            if item[NUMBER] and item[CHANGED]:
                by_number[(*about, item[NUMBER], item[CHANGED])] = rel
            by_name.setdefault((*about, rel.rpartition("/")[2]), []).append(rel)
            by_date.setdefault(about, []).append(rel)
        pairs, rest = {}, []
        for rel in fresh if by_date else ():
            item = wanted[rel][1]
            old = by_number.pop((item.size, item.mtime_ns, item.number, item.changed), None)
            if old:
                pairs[rel] = old
            elif item.size:
                rest.append(rel)
        taken = set(pairs.values())
        for rel in rest:
            item = wanted[rel][1]
            about = item.size, item.mtime_ns
            likely = by_name.get((*about, rel.rpartition("/")[2])) or by_date.get(about, ())[:20]
            old = self._same_as(fsops.at(*wanted[rel][0]), rel, [old for old in likely if old not in taken], before, tick)
            if old:
                pairs[rel] = old
                taken.add(old)
        if not pairs:
            return moves.Renames()
        wish = moves.plan(pairs, stored, [*wanted, *staying], blind)
        if not wish:
            return wish
        self._note(run, wish, False)
        done = wish.carry_out(self.current)
        self._note(run, done)
        for new, old in pairs.items():
            if done.now(old) == new:  # it is not read once more
                before[old][NUMBER:SUM] = wanted[new][1].number, wanted[new][1].changed
        return done

    def _same_as(self, path, rel, likely, before, tick):
        """Which of these copies on the drive has the content of this file."""
        ends, mine = rel.split("/")[::-1], None

        def alike(old):
            return next((n for n, (one, two) in enumerate(zip(ends, old.split("/")[::-1])) if one != two), len(ends))
        for old in sorted(likely, key=alike, reverse=True)[:5]:
            try:
                if not before[old][SUM]:
                    if fsops.same_content(path, fsops.at(self.current, old)):
                        return old
                    continue
                mine = mine or fsops.content_sum(path, tick)
            except (OSError, FileProblem):
                return None  # copying it will say why
            if mine == before[old][SUM]:
                return old
        return None

    def run(self, sources, patterns=fsops.DEFAULT_EXCLUDES, keep=15, now=None, progress=None, meter=None):
        """Back up source folders. Returns (run name, Result). keep can also be a function, asked at the end.

        meter is called with the state of the run: {"phase": "look"}, then many
        {"phase": "copy", "done", "total", "number", "count", "name"} in bytes and files.
        """
        result = self.result = Result()  # also for a run that is stopped
        if meter:
            meter({"phase": "look"})
        above, own = os.path.split(self.root)
        for name in ("current", "versions", LISTS):
            fsops.make_parent(above, f"{own}/{name}/-")
        self._hide_lists()
        fsops.remove_stale_temps(self.current)
        can = fsops.traits(self.current)
        newest, previous = self._newest()
        runs = self.runs()
        for stamp in self._stamps(LISTS, MOVED)[-1:]:
            if not (last := self._renames(stamp)).finished:
                self._note(stamp, last)
        before, known = previous.get("files", {}), previous.get("names", {})
        for _, renames in self._renamed_since(newest):  # by a run that was cut off before it saved its list
            before, known = ({renames.now(rel): value for rel, value in part.items()} for part in (before, known))
        old_links, full = previous.get("links", {}), self._use_full_paths(previous, can, now)
        if full:
            def moved_to(rel, places):
                top, slash, rest = rel.partition("/")
                return places.get(top, top) + slash + rest
            before = {moved_to(rel, full[1]): item for rel, item in before.items()}
            known = {moved_to(rel, full[1]): moved_to(name, full[0]) for rel, name in known.items()}
            old_links = {moved_to(rel, full[0]): link for rel, link in old_links.items()}
        labels = {source: full_label(source) for source in sources} if full else source_labels(sources)
        run = next_stamp(self._all_stamps(), now)
        archive = self.versions, run
        wanted, keep_prefixes = {}, []
        for source, label in labels.items():
            source = system.long(source)
            found = fsops.scan(source, patterns)
            for bad, why in found.unreadable.items():
                keep_prefixes.append(f"{label}/{bad}" if bad else label)
                result.problems.append([fsops.at(source, bad), why])
            for rel, item in found.files.items():
                wanted[f"{label}/{rel}"] = ((source, rel), item)

        stored = fsops.scan(self.current, ())
        if stored.unreadable:
            raise OSError("the existing backup on the drive could not be read: "
                          + "; ".join(stored.unreadable.values()))
        if can.case_blind:
            # The drive has one folder for Others and others. Until 0.8.0, the list had both, as on the computer.
            spell = fsops.spelling(stored.files)
            known = {spell(rel): known.get(rel, rel) for rel in before}
            before = {spell(rel): item for rel, item in before.items()}
        # Names and links the drive cannot hold are kept in the manifest instead.
        names, links = {}, {}
        if not can.links:
            links = {rel: wanted.pop(rel)[1].link for rel, (_, item) in list(wanted.items())
                     if item.link is not None}
            links.update({rel: link for rel, link in old_links.items()
                          if any(rel == p or rel.startswith(p + "/") for p in keep_prefixes)})
        if can.plain_names:
            keep_prefixes = [fsops.portable(p) for p in keep_prefixes]
            spelled = {}
            for rel, found in wanted.items():
                name = fsops.portable(rel)
                if name in spelled or name != rel and name in wanted:
                    result.problems.append([fsops.at(*found[0]), "its name clashes with another file on the drive"])
                    continue
                spelled[name] = found
                if name != rel:
                    names[name] = rel
            wanted = spelled
        if can.case_blind:
            for rel in fsops.case_clashes(wanted):
                result.problems.append([fsops.at(*wanted.pop(rel)[0]),
                                        "another file has the same name apart from upper/lower case"])
            keep_prefixes = [spell(p) for p in keep_prefixes]
            names = {spell(rel): names.get(rel, rel) for rel in wanted}
            wanted = {spell(rel): found for rel, found in wanted.items()}

        def protected(rel):
            return any(rel == p or rel.startswith(p + "/") for p in keep_prefixes)

        def tick(_=0):
            if meter:
                meter({"phase": "look"})
        renames = self._follow(wanted, stored.files, before, {rel for rel in stored.files if protected(rel)},
                               can.case_blind, run, tick)
        if renames:
            result.moved = sum(renames.now(rel) != rel for rel in stored.files)
            stored.files, before, known = ({renames.now(rel): value for rel, value in part.items()}
                                           for part in (stored.files, before, known))
        state = {rel: [e.size, e.mtime_ns, e.link, *before.get(rel, [0, 0, None, None, e.mode, None, None, None])[DATE:]]
                 for rel, e in stored.files.items()}
        todo = []
        for rel, (source, item) in wanted.items():
            old = stored.files.get(rel)
            if old and self._unchanged(fsops.at(*source), item, rel, old, before.get(rel), tick):
                there = before.get(rel)
                state[rel][DATE:] = [item.mtime_ns, item.mode, item.number, item.changed,
                                     there[SUM] if there and there[DATE] == item.mtime_ns else None]
            else:
                todo.append((rel, source, old))
        needed = sum(fsops.room_for(wanted[rel][1], self.current) for rel, _, _ in todo)
        free = shutil.disk_usage(self.current).free
        if needed > free:
            raise OSError(f"not enough space on the drive: {needed - free:,} more bytes needed")

        for rel in stored.files:
            if rel in wanted or protected(rel):
                continue
            try:
                fsops.move_aside(self.current, rel, archive)
                fsops.prune_empty_parents(self.current, rel)
                del state[rel]
                result.removed += 1
            except (OSError, FileProblem) as error:
                fsops.stop_if_fatal(error, self.current)
                result.problems.append([rel, fsops.explain(error)])
        at = {"phase": "copy", "done": 0, "total": needed, "number": 0, "count": len(todo), "name": ""}
        started = 0  # bytes of the files before the next one
        short = {system.long(source): label for source, label in source_labels(sources).items()}

        def start(file):
            nonlocal started
            at.update(done=started, number=at["number"] + 1, name=f"{short[file.source[0]]}/{file.source[1]}")
            started += fsops.room_for(file.item, self.current)
            if progress:
                progress(at["number"], len(todo), at["name"])
            moved(0)

        def moved(amount):
            at["done"] += amount
            if meter:
                meter(dict(at))
        for file, source, copy, error in fsops.put_all(
                [fsops.Copy(rel, source, wanted[rel][1], old) for rel, source, old in todo],
                self.current, archive, moved if meter else None, start):
            if error is None:
                state[file.rel] = [copy.size, copy.mtime_ns, copy.link, source.mtime_ns, source.mode,
                                   file.item.number, file.item.changed, source.sum]
                result.copied += 1
                result.bytes += source.size
                continue
            # put() may have archived the old copy before failing, or already have put the new one in its place.
            now = fsops.entry(fsops.at(self.current, file.rel))
            if now is None:
                state.pop(file.rel, None)
            elif now != file.expect:
                state[file.rel] = [now.size, now.mtime_ns, now.link, 0, file.item.mode, None, None, None]
            result.problems.append([fsops.at(*file.source), fsops.explain(error)])

        names = {k: v for k, v in {**known, **dict.fromkeys(wanted), **names}.items() if k in state and v not in (None, k)}
        # An earlier run that was cut off may have changed files without saving its list.
        unlisted = not runs or runs[-1] != newest or set(state) != set(before) or max(self._all_stamps(), default="~") > newest

        def same(*parts):
            return all(before.get(rel, item)[part] == item[part] for rel, item in state.items() for part in parts)
        list_ = {"sources": {labels[s]: s for s in sources}, "files": state, "names": names, "links": links}
        if (result.changed or unlisted or not same(MODE) or links != previous.get("links", {})
                or names != previous.get("names", {})):
            self._save_manifest(run, list_)
            noted = True
        else:
            # Dates on a FAT drive move with the clock. Without the new ones, each run would read all files again.
            run, noted = newest, same(STORED, CHANGED)
        # Also when nothing changed, as the last time may have been cut off.
        result.problems += self.prune(keep() if callable(keep) else keep)
        if self._look_again(wanted, state, result, meter) or not noted:
            self._save_manifest(run, list_)
        result.problems = [[system.short(path), why] for path, why in result.problems]
        return run, result

    def _unchanged(self, path, item, rel, old, record, tick):
        """Whether a file is what its copy on the drive was made from."""
        if item.link is not None or old.link is not None:
            return item.link == old.link
        if item.size != old.size:
            return False
        listed = record and record[DATE] == item.mtime_ns and record[STORED] == old.mtime_ns
        if listed and (record[CHANGED] == item.changed or None in (record[CHANGED], item.changed)):
            return True
        if not listed and not fsops.close_times(item, old) and not (
                record and record[DATE] == item.mtime_ns and fsops.moved_clock(record[STORED], old.mtime_ns)):
            return False
        try:
            # A program can change a file and then set its old date again, as VeraCrypt does.
            if listed and record[SUM]:
                return fsops.content_sum(path, tick) == record[SUM]
            return fsops.same_content(path, fsops.at(self.current, rel))
        except (OSError, FileProblem):
            return False

    def _look_again(self, wanted, state, result, meter):
        """Read a part of the copies in each run, and replace those that a failing disk has damaged.

        Returns whether the list changed. The longer the last time is ago, the longer this takes, up to 20 seconds.
        """
        now = time.time()
        try:
            with self._folder(LISTS) as folder:
                last = json.loads(fsops.load(folder.at(CHECKED), 1 << 20))
            after, when, half = str(last["after"]), float(last["when"]), last.get("half") or {}
            pieces = [str(piece) for piece in half.get("pieces", ())]
        except (OSError, ValueError, LookupError, TypeError, AttributeError, RecursionError):
            after, when, half, pieces = "", now, {}, []
        room = min(CHECKING, (now - when) / 200 if now >= when else CHECKING)
        if when != now and room < 1:
            return False
        names = sorted(rel for rel in wanted if rel in state and state[rel][LINK] is None)
        first, end, changed, half_now = bisect.bisect_right(names, after), time.monotonic() + room, False, None
        for rel in (names[first:] + names[:first]) if when != now else ():
            if time.monotonic() >= end:
                break
            item, seen = state[rel], fsops.Sum(pieces if half.get("name") == rel and half.get("of") == state[rel][:2] else ())

            def tick(_):
                if meter:
                    meter({"phase": "check"})
                if time.monotonic() >= end and len(seen.pieces) > len(pieces):
                    raise _Later
            try:
                changed |= self._check(rel, item, wanted[rel], seen, result, tick)
            except _Later:
                half_now = {"name": rel, "of": item[:2], "pieces": seen.pieces}
                break
            after, pieces = rel, []
        with contextlib.suppress(OSError):
            self._save(CHECKED, json.dumps({"after": after, "when": now, "half": half_now}).encode(errors="surrogateescape"))
        return changed

    def _check(self, rel, item, found, seen, result, tick):
        """Compare one copy with its checksum. Returns whether its entry in the list changed."""
        (source, name), now = found
        copy = fsops.at(self.current, rel)
        there = fsops.entry(copy)
        if there is None or (there.size, there.mtime_ns) != (item[SIZE], item[STORED]):
            return False  # somebody changed it just now, which the next run sees
        try:
            is_ = fsops.content_sum(copy, tick, True, seen)
        except (OSError, FileProblem) as error:
            fsops.stop_if_fatal(error, self.root)
            is_ = None
        if is_ and is_ == item[SUM]:
            return False
        path = fsops.at(source, name)
        same = fsops.entry(path) == now and item[DATE] == now.mtime_ns
        try:
            original = fsops.content_sum(path, lambda _: tick(0) if not seen.pieces else None) if same else None
        except (OSError, FileProblem):
            original = None
        if is_ and not item[SUM]:  # from before 0.8.1
            if original in (None, is_):
                item[SUM] = is_
                return True
        elif original is None or item[SUM] not in (None, original):
            result.problems.append([path, DAMAGED])
            return False
        spoilt = []
        try:
            copied, placed = fsops.put((source, name), self.current, rel, lambda old: spoilt.append(_set_aside(old)) or spoilt[0],
                                       expect=there)
        except (OSError, FileProblem) as error:
            fsops.stop_if_fatal(error, self.root)
            result.problems.append([path, DAMAGED])
            return False
        with contextlib.suppress(OSError, FileProblem), fsops.Folder(self.current, fsops.above(rel)) as folder:
            fsops.remove(folder.at(os.path.basename(spoilt[0])))
        item[STORED], item[SUM] = placed.mtime_ns, copied.sum
        result.problems.append([path, REPLACED])
        return True

    def prune(self, keep):
        """Keep `keep` versions, see spare(). keep=0 keeps everything. Returns what could not be deleted now."""
        for name in self._names(LISTS):  # one that an earlier time did not finish
            if name.endswith(".json.gz" + DROPPED) and is_stamp(name[:-len(".json.gz" + DROPPED)]):
                self._drop(name[:-len(".json.gz" + DROPPED)])
        runs, problems = self.runs(), []
        if not keep or len(runs) < keep:
            return problems
        while len(runs) > keep:
            out = spare(runs)
            # Manifests go first: a manifest must never outlive the files it needs.
            with self._place(out) as folder, self._folder(LISTS) as new:
                system.patient(os.replace, folder.at(out + ".json.gz"), new.at(out + ".json.gz" + DROPPED))
                fsops.save_names(new.path)
            runs.remove(out)
            self._drop(out)
        oldest_kept = runs[0]
        for run in self._stamps(LISTS, MOVED):
            if run <= oldest_kept:
                with self._folder(LISTS) as folder:
                    fsops.remove(folder.at(run + MOVED))
        for run in self._stamps("versions"):
            if run <= oldest_kept:
                try:
                    fsops.remove_tree(self.versions, run)
                except (OSError, FileProblem) as error:  # such as a file that someone is looking at; it is tried again each time
                    fsops.stop_if_fatal(error, self.root)
                    problems.append([os.path.join(self.versions, run),
                                     f"this old version could not be deleted: {fsops.explain(error)}"])
        return problems

    def _drop(self, out):
        """Delete what only one version needed that is none any more, while earlier ones are kept."""
        runs = self.runs()
        earlier, later = [run for run in runs if run < out], [run for run in runs if run > out]
        if earlier and later:
            with contextlib.suppress(ValueError):  # without the list of the one before, everything stays
                self._clear(earlier[-1], out, later[0])
        with self._folder(LISTS) as folder:
            fsops.remove(folder.at(out + ".json.gz" + DROPPED))

    def _clear(self, before, out, after):
        """Whatever a version needs was there in the one before it too, if that is older than what replaced it."""
        stamps = [stamp for stamp in self._stamps("versions") if before < stamp <= after]
        if not any(stamp > out for stamp in stamps):
            return
        key = fsops.fold if fsops.traits(self.current).case_blind else str
        there, needed = {}, set()
        for stamp in stamps:
            found = fsops.scan(os.path.join(self.versions, stamp), ())
            if found.unreadable:
                return
            there[stamp] = {key(rel): rel for rel in found.files}
        renames = dict(self._renamed_since(before))
        both = sorted({*stamps, *(stamp for stamp in renames if stamp <= after)})
        for rel in self.manifest(before)["files"]:
            for stamp in both:
                now = renames[stamp].now(rel) if stamp in renames else rel
                place = next((key(name) for name in (rel, now) if key(name) in there.get(stamp, ())), None)
                if place is not None:
                    needed.add((stamp, place))
                    break
                rel = now
        for stamp in stamps:
            for name, rel in there[stamp].items() if stamp > out else ():
                if (stamp, name) not in needed:
                    try:
                        with fsops.Folder(self.versions, fsops.above(f"{stamp}/{rel}")) as folder:
                            fsops.remove(folder.at(rel))
                    except (OSError, FileProblem) as error:
                        fsops.stop_if_fatal(error, self.root)  # otherwise it goes with its version later
                    else:
                        fsops.prune_empty_parents(self.versions, f"{stamp}/{rel}")

    def locate(self, rel, run):
        """Where the content that `rel` had at `run` is stored now."""
        return self._finder(run)(rel)

    def _finder(self, run):
        """locate() for many files of one version."""
        kept, renames = set(self._stamps("versions")), dict(self._renamed_since(run))
        later = sorted(stamp for stamp in {*kept, *renames} if stamp > run)

        def find(rel):
            for stamp in later:
                now = renames[stamp].now(rel) if stamp in renames else rel
                for name in dict.fromkeys((rel, now)) if stamp in kept else ():
                    path = fsops.at(os.path.join(self.versions, stamp), name)
                    if fsops.entry(path) is not None:
                        return path
                rel = now
            return fsops.at(self.current, rel)
        return find

    def contents(self, run):
        """What a run holds: {original path: size}, and the folders on the computer that it came from."""
        data, sizes = self.manifest(run), {}
        for name, item in self._named(data):
            sizes[name] = item[3]
        names, sources = list(sizes), list(data["sources"].values())
        while data["files"]:
            data["files"].popitem()  # all at once, this would stop the window too, and so would sorting them
        parts = [sorted(names[start:start + 10_000]) for start in range(0, len(names), 10_000)]
        return {name: sizes[name] for name in heapq.merge(*parts)}, sources

    def _named(self, data):
        """What a run holds: (name, (its source, path there, stored as, *what the list says)).

        A name starts with the last part of its source, as the whole path would only be in the way.
        """
        short, owners = source_labels(data["sources"]), {}

        def split(rel):
            folder = rel.rpartition("/")[0]
            if folder not in owners:
                label = folder
                while label and label not in data["sources"]:
                    label = label.rpartition("/")[0]
                owners[folder] = label
            label = owners[folder]
            if not label:
                return rel, (*rel.partition("/")[::2],)
            inner = rel[len(label) + 1:]
            return f"{short[label]}/{inner}", (label, inner)
        for rel, item in data["files"].items():
            name, place = split(data["names"].get(rel, rel))
            yield name, (*place, rel, *item)
        for rel, link in data["links"].items():
            name, place = split(rel)
            yield name, (*place, None, 0, 0, link, None, None, None, None, None)

    def files(self, run):
        """Original paths in a run, for listing."""
        return list(self.contents(run)[0])

    def _keep_existing(self, destination):
        stem, ext = os.path.splitext(destination)
        when = datetime.now().strftime("%Y-%m-%d %H%M%S")
        aside = fsops._free_name(fsops.longer(stem, f" (before restore {when}){ext}"))
        system.patient(fsops.rename, destination, aside)
        return aside

    def _restore_link(self, link, root, place, result):
        os.makedirs(root, exist_ok=True)
        with fsops.Folder(root, fsops.above(place), make=True) as folder:
            self._place_link(link, folder, folder.at(place), result)

    def _place_link(self, link, folder, destination, result):
        kept = None
        if fsops.exists(destination):
            found = fsops.entry(destination)
            if found is None:
                raise FileProblem(fsops.IN_THE_WAY)
            if found.link == link:
                return
            kept = self._keep_existing(destination)
        try:
            os.symlink(link, destination)
        except OSError:
            if kept:
                system.patient(fsops.rename, kept, destination)
            raise
        if kept:
            result.conflicts.append(system.short(fsops.at(folder.real, os.path.basename(kept))))
        result.copied += 1

    def restore(self, run=None, only=(), target=None, progress=None, known=None, meter=None):
        """Restore files from a run.

        With no target, files go back to their original folders. A different
        file already there is kept, renamed with "(before restore ...)". known limits
        those folders, as the list on a drive could have been changed by someone.
        """
        runs = self.runs()
        if not runs:
            raise ValueError("this backup has no versions yet")
        run = run or runs[-1]
        data = self.manifest(run)
        only = {p.strip("/") for p in only}
        chosen = {name: item for name, item in self._named(data) if not only or _within(name, only)}
        if only and not chosen:
            raise ValueError("nothing in that version matches: " + ", ".join(sorted(only)))
        result, checked, refused, find = Result(), set(), set(), self._finder(run)
        at = {"phase": "copy", "done": 0, "total": sum(item[3] for item in chosen.values()), "count": len(chosen)}

        def moved(amount):
            at["done"] += amount
            if meter:
                meter(dict(at))
        before = 0
        for number, (rel, (label, inner, kept, size, date, link, exact, mode, _, _, right)) in enumerate(
                sorted(chosen.items()), 1):
            if progress:
                progress(number, len(chosen), rel)
            at.update(number=number, name=rel, done=before)
            moved(0)
            before += size
            if not inner or "\0" in rel + (kept or "") + (link or "") or any(
                    part in ("", ".", "..") for path in (rel, kept or "-") for part in
                    (path.replace("\\", "/") if system.WINDOWS else path).split("/")):
                result.problems.append([rel, "unsafe path in the backup list"])
                continue
            root, place = (target, rel) if target else (data["sources"].get(label), inner)
            if label in refused:
                continue
            try:
                if not root or not os.path.isabs(root):
                    raise FileProblem("its original folder is unknown; restore to another folder")
                if not target and known is not None and os.path.normcase(root) not in known:
                    refused.add(label)  # one message for the whole folder
                    result.problems.append([root, "this folder is not in StowLock's settings on this computer; "
                                            "restore its files to another folder"])
                    continue
                root = system.long(root)
                if system.WINDOWS:  # the backup may come from Ubuntu, which allows more names
                    place = fsops.portable(place)
                if kept is None:
                    self._restore_link(link, root, place, result)
                    continue
                stored = find(kept)
                if (folder := os.path.dirname(stored)) not in checked:
                    fsops.no_links(self.root, folder)
                    checked.add(folder)
                found = fsops.entry(stored)
                if found is None or (found.link, found.size) != (link, size):
                    raise FileProblem("the stored copy is missing or damaged")
                if link is None and not _same_date(found.mtime_ns, date):
                    result.problems.append([rel, "the stored copy has another date than the backup list says, so it "
                                            "may be from another version"])
                    exact = None
                destination = fsops.at(root, place)
                if fsops.exists(destination):
                    if fsops.same_content(stored, destination):
                        continue
                    if fsops.entry(destination) is None:
                        raise FileProblem(fsops.IN_THE_WAY)
                os.makedirs(root, exist_ok=True)
                kept = []
                try:
                    # The list could ask for a program with its owner's rights, and one from Windows
                    # lets everyone change every file.
                    source = self.root, os.path.relpath(stored, self.root).replace(os.sep, "/")
                    copied, _ = fsops.put(
                              source, root, place, lambda path: kept.append(self._keep_existing(path)) or kept[0],
                              mode=None if mode is None else mode & 0o775, moved=moved,
                              # The drive may only know it to two seconds.
                              date=exact if exact is not None and _same_date(exact, date) else None)
                finally:  # it is back in its place if the stored copy could not be
                    kept = [os.path.join(os.path.dirname(destination), os.path.basename(path)) for path in kept]
                    result.conflicts += [system.short(path) for path in kept if fsops.exists(path)]
                if right and copied.sum != right and _same_date(found.mtime_ns, date):
                    result.problems.append([rel, DAMAGED])
                result.copied += 1
                result.bytes += size
            except (OSError, FileProblem) as error:
                if fsops.is_damage(error):  # the drive may be failing, so that everything else has to come first
                    error = FileProblem(fsops.DAMAGED)
                fsops.stop_if_fatal(error, self.root)
                result.problems.append([rel, fsops.explain(error)])
        return run, result
