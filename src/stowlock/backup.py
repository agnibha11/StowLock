"""Versioned one-way backup and restore."""
import gzip
import io
import json
import os
import re
import shutil
import zlib
from datetime import datetime, timedelta, timezone

from . import fsops, system
from .fsops import FileProblem, Result

STAMP = "%Y-%m-%dT%H%M%SZ"
STAMP_RE = re.compile(r"[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{6}Z")
LIST_ROOM = 1 << 30  # bytes of a backup list, enough for several million files


def is_stamp(name):
    """Whether this is the name of a run. The drive may hold other things, and dates that do not exist."""
    try:
        return bool(STAMP_RE.fullmatch(name)) and datetime.strptime(name, STAMP).year < 9999
    except ValueError:
        return False


def next_stamp(existing, now=None):
    """A run name that always sorts after earlier runs, even if the clock moved."""
    moment = (now or datetime.now(timezone.utc)).replace(microsecond=0)
    if existing:
        last = datetime.strptime(max(existing), STAMP).replace(tzinfo=timezone.utc)
        moment = max(moment, last + timedelta(seconds=1))
    return moment.strftime(STAMP)


def source_labels(sources):
    """Folder name on the drive for each source, kept unique."""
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

    number = (int, type(None))
    return (isinstance(found, dict) and kinds("names", str) and kinds("links", str) and kinds("sources", str)
            and kinds("files", list) and all(
                len(item) == 5 and type(item[0]) is int and type(item[1]) is int and type(item[2]) in (str, type(None))
                and type(item[3]) in number and type(item[4]) in number for item in found["files"].values()))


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
        self.manifests = os.path.join(root, "manifests")
        self.result = Result()

    def _stamps(self, folder, suffix=""):
        try:
            names = os.listdir(folder)
        except FileNotFoundError:
            return []
        names = [n[:len(n) - len(suffix)] for n in names if n.endswith(suffix)]
        return sorted(filter(is_stamp, names))

    def runs(self):
        """Restorable points in time, oldest first."""
        return self._stamps(self.manifests, ".json.gz")

    def manifest(self, run):
        """The list of one version. It comes from the drive, so it may be damaged or made by someone else."""
        if not is_stamp(run):
            raise ValueError(f"not a backup version: {run}")
        try:
            packed = fsops.load(os.path.join(self.manifests, run + ".json.gz"), LIST_ROOM // 4)
            with gzip.GzipFile(fileobj=io.BytesIO(packed)) as file:
                # Real lists shrink to about a fifth. One made to fill the memory shrinks to a thousandth.
                room = min(LIST_ROOM, max(1 << 26, 100 * len(packed)))
                data = file.read(room + 1)
            found = json.loads(data.decode("utf-8", "surrogateescape")) if len(data) <= room else None
        except (gzip.BadGzipFile, EOFError, ValueError, RecursionError, zlib.error):
            found = None
        if not _is_list(found):
            raise ValueError("the list of this backup version is damaged")
        return found

    def _newest(self):
        """The newest readable manifest. One that a power cut damaged is put aside, or no backup could run again."""
        for run in reversed(self.runs()):
            try:
                return self.manifest(run)
            except ValueError:
                pass
            except OSError as error:
                if not fsops.is_damage(error):
                    raise
                continue  # the drive may have it again next time
            path = os.path.join(self.manifests, run + ".json.gz")
            system.patient(os.replace, path, path + ".damaged")
        return {}

    def _save_manifest(self, run, data):
        final = os.path.join(self.manifests, run + ".json.gz")
        fsops.save(final, gzip.compress(json.dumps(data).encode(errors="surrogateescape")))

    def run(self, sources, patterns=fsops.DEFAULT_EXCLUDES, keep=15, now=None, progress=None, meter=None):
        """Back up source folders. Returns (run name, Result). keep can also be a function, asked at the end.

        meter is called with the state of the run: {"phase": "look"}, then many
        {"phase": "copy", "done", "total", "number", "count", "name"} in bytes and files.
        """
        result = self.result = Result()  # also for a run that is stopped
        if meter:
            meter({"phase": "look"})
        above, own = os.path.split(self.root)
        for name in ("current", "versions", "manifests"):
            fsops.make_parent(above, f"{own}/{name}/-")
        fsops.remove_stale_temps(self.current)
        previous = self._newest()
        runs = self.runs()
        before = previous.get("files", {})
        run = next_stamp(runs + self._stamps(self.versions), now)
        archive = self.versions, run

        labels = source_labels(sources)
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
        state = {rel: [e.size, e.mtime_ns, e.link, *before.get(rel, [0, 0, None, None, e.mode])[3:5]]
                 for rel, e in stored.files.items()}
        can = fsops.traits(self.current)
        # Names and links the drive cannot hold are kept in the manifest instead.
        names, links = {}, {}
        if not can.links:
            links = {rel: wanted.pop(rel)[1].link for rel, (_, item) in list(wanted.items())
                     if item.link is not None}
            links.update({rel: link for rel, link in previous.get("links", {}).items()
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

        def protected(rel):
            return any(rel == p or rel.startswith(p + "/") for p in keep_prefixes)

        todo = []
        for rel, (source, item) in wanted.items():
            old = stored.files.get(rel)
            if old and self._unchanged(fsops.at(*source), item, rel, old, before):
                state[rel][3:] = [item.mtime_ns, item.mode]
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

        def start(file):
            nonlocal started
            at.update(done=started, number=at["number"] + 1, name=file.rel)
            started += fsops.room_for(file.item, self.current)
            if progress:
                progress(at["number"], len(todo), file.rel)
            moved(0)

        def moved(amount):
            at["done"] += amount
            if meter:
                meter(dict(at))
        for file, source, copy, error in fsops.put_all(
                [fsops.Copy(rel, source, wanted[rel][1], old) for rel, source, old in todo],
                self.current, archive, moved if meter else None, start):
            if error is None:
                state[file.rel] = [copy.size, copy.mtime_ns, copy.link, source.mtime_ns, source.mode]
                result.copied += 1
                result.bytes += source.size
                continue
            # put() may have archived the old copy before failing, or already have put the new one in its place.
            now = fsops.entry(fsops.at(self.current, file.rel))
            if now is None:
                state.pop(file.rel, None)
            elif now != file.expect:
                state[file.rel] = [now.size, now.mtime_ns, now.link, 0, file.item.mode]
            result.problems.append([fsops.at(*file.source), fsops.explain(error)])

        names.update({k: v for k, v in previous.get("names", {}).items() if k in state})
        names = {k: v for k, v in names.items() if k in state}
        # An earlier run that was cut off may have changed files without saving its list.
        unlisted = set(state) != set(before) or any(s > runs[-1] for s in self._stamps(self.versions) if runs)
        # Dates on a FAT drive move with the clock. Without the new ones, each run would read all files again.
        noted = all(before.get(rel, item)[part] == item[part] for rel, item in state.items() for part in (1, 4))
        if (result.changed or not runs or unlisted or not noted or links != previous.get("links", {})):
            self._save_manifest(run, {"sources": {labels[s]: s for s in sources}, "files": state,
                                      "names": names, "links": links})
        else:
            run = runs[-1]
        # Also when nothing changed, as the last time may have been cut off.
        result.problems += self.prune(keep() if callable(keep) else keep)
        result.problems = [[system.short(path), why] for path, why in result.problems]
        return run, result

    def _unchanged(self, path, item, rel, old, before):
        if item.link is not None or old.link is not None:
            return item.link == old.link
        if item.size != old.size:
            return False
        record = before.get(rel)
        if record and record[3] == item.mtime_ns and record[1] == old.mtime_ns:
            return True
        if not fsops.close_times(item, old) and not (
                record and record[3] == item.mtime_ns and fsops.moved_clock(record[1], old.mtime_ns)):
            return False
        try:
            return fsops.same_content(path, fsops.at(self.current, rel))
        except OSError:
            return False

    def prune(self, keep):
        """Keep the newest `keep` versions. keep=0 keeps everything. Returns what could not be deleted now."""
        runs, problems = self.runs(), []
        if not keep or len(runs) < keep:
            return problems
        oldest_kept = runs[-keep]
        # Manifests go first: a manifest must never outlive the files it needs.
        for run in runs[:-keep]:
            fsops.remove(os.path.join(self.manifests, run + ".json.gz"))
        for run in self._stamps(self.versions):
            if run <= oldest_kept:
                try:
                    fsops.remove_tree(self.versions, run)
                except (OSError, FileProblem) as error:  # such as a file that someone is looking at; it is tried again each time
                    fsops.stop_if_fatal(error, self.root)
                    problems.append([os.path.join(self.versions, run),
                                     f"this old version could not be deleted: {fsops.explain(error)}"])
        return problems

    def locate(self, rel, run):
        """Where the content that `rel` had at `run` is stored now."""
        for later in self._stamps(self.versions):
            if later > run:
                path = fsops.at(os.path.join(self.versions, later), rel)
                if fsops.entry(path) is not None:
                    return path
        return fsops.at(self.current, rel)

    def contents(self, run):
        """What a run holds: {original path: size}, and the folders on the computer that it came from."""
        data = self.manifest(run)
        sizes = {data["names"].get(rel, rel): item[0] for rel, item in data["files"].items()}
        return dict(sorted({**sizes, **dict.fromkeys(data["links"], 0)}.items())), list(data["sources"].values())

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
        chosen = {data["names"].get(rel, rel): (rel, *item) for rel, item in data["files"].items()}
        chosen.update({rel: (None, 0, 0, link, None, None) for rel, link in data["links"].items()})
        chosen = {rel: item for rel, item in chosen.items()
                  if not only or _within(rel, only)}
        if only and not chosen:
            raise ValueError("nothing in that version matches: " + ", ".join(sorted(only)))
        result, checked, refused = Result(), set(), set()
        at = {"phase": "copy", "done": 0, "total": sum(item[1] for item in chosen.values()), "count": len(chosen)}

        def moved(amount):
            at["done"] += amount
            if meter:
                meter(dict(at))
        before = 0
        for number, (rel, (kept, size, date, link, exact, mode)) in enumerate(sorted(chosen.items()), 1):
            if progress:
                progress(number, len(chosen), rel)
            at.update(number=number, name=rel, done=before)
            moved(0)
            before += size
            label, _, inner = rel.partition("/")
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
                stored = self.locate(kept, run)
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
                    fsops.put(source, root, place, lambda path: kept.append(self._keep_existing(path)) or kept[0],
                              mode=None if mode is None else mode & 0o775, moved=moved,
                              # The drive may only know it to two seconds.
                              date=exact if exact is not None and _same_date(exact, date) else None)
                finally:  # it is back in its place if the stored copy could not be
                    kept = [os.path.join(os.path.dirname(destination), os.path.basename(path)) for path in kept]
                    result.conflicts += [system.short(path) for path in kept if fsops.exists(path)]
                result.copied += 1
                result.bytes += size
            except (OSError, FileProblem) as error:
                if fsops.is_damage(error):  # the drive may be failing, so that everything else has to come first
                    error = FileProblem(fsops.DAMAGED)
                fsops.stop_if_fatal(error, self.root)
                result.problems.append([rel, fsops.explain(error)])
        return run, result
