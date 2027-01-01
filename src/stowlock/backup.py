"""Versioned one-way backup and restore. Layout is described in docs/design.md."""
import gzip
import json
import os
import re
import shutil
from datetime import datetime, timedelta, timezone

from . import fsops
from .fsops import Entry, FileProblem, Result

STAMP = "%Y-%m-%dT%H%M%SZ"
STAMP_RE = re.compile(r"\d{4}-\d\d-\d\dT\d{6}Z")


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


class BackupSet:
    def __init__(self, root):
        self.root = root
        self.current = os.path.join(root, "current")
        self.versions = os.path.join(root, "versions")
        self.manifests = os.path.join(root, "manifests")

    def _stamps(self, folder, suffix=""):
        try:
            names = os.listdir(folder)
        except FileNotFoundError:
            return []
        names = [n.removesuffix(suffix) for n in names if n.endswith(suffix)]
        return sorted(n for n in names if STAMP_RE.fullmatch(n))

    def runs(self):
        """Restorable points in time, oldest first."""
        return self._stamps(self.manifests, ".json.gz")

    def manifest(self, run):
        if not STAMP_RE.fullmatch(run):
            raise ValueError(f"not a backup version: {run}")
        with gzip.open(os.path.join(self.manifests, run + ".json.gz"), "rt",
                       encoding="utf-8", errors="surrogateescape") as file:
            return json.load(file)

    def _save_manifest(self, run, data):
        final = os.path.join(self.manifests, run + ".json.gz")
        temp = os.path.join(self.manifests, f"{fsops.PREFIX}tmp-{run}")
        with open(temp, "wb") as raw:
            with gzip.open(raw, "wt", encoding="utf-8", errors="surrogateescape") as file:
                json.dump(data, file)
            raw.flush()
            os.fsync(raw.fileno())
        os.rename(temp, final)

    def run(self, sources, patterns=fsops.DEFAULT_EXCLUDES, keep=30, now=None, progress=None):
        """Back up source folders. Returns (run name, Result)."""
        for folder in (self.current, self.versions, self.manifests):
            os.makedirs(folder, exist_ok=True)
        fsops.remove_stale_temps(self.current)
        result = Result()
        runs = self.runs()
        before = self.manifest(runs[-1])["files"] if runs else {}
        run = next_stamp(runs + self._stamps(self.versions), now)
        archive = os.path.join(self.versions, run)

        labels = source_labels(sources)
        wanted, keep_prefixes = {}, []
        for source, label in labels.items():
            found = fsops.scan(source, patterns)
            for bad, why in found.unreadable.items():
                keep_prefixes.append(f"{label}/{bad}" if bad else label)
                result.problems.append([os.path.join(source, bad), why])
            for rel, item in found.files.items():
                wanted[f"{label}/{rel}"] = (os.path.join(source, rel), item)

        stored = fsops.scan(self.current, ())
        if stored.unreadable:
            raise OSError("the existing backup on the drive could not be read: "
                          + "; ".join(stored.unreadable.values()))
        state = {rel: [e.size, e.mtime_ns, e.link, before.get(rel, [0, 0, None, None])[3]]
                 for rel, e in stored.files.items()}
        if fsops.ignores_case(self.current):
            for rel in fsops.case_clashes(wanted):
                result.problems.append([wanted.pop(rel)[0],
                                        "another file has the same name apart from upper/lower case"])

        def protected(rel):
            return any(rel == p or rel.startswith(p + "/") for p in keep_prefixes)

        todo = []
        for rel, (path, item) in wanted.items():
            old = stored.files.get(rel)
            if old and self._unchanged(path, item, rel, old, before):
                state[rel][3] = item.mtime_ns
            else:
                todo.append((rel, path, old))
        needed = sum(wanted[rel][1].size for rel, _, _ in todo)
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
                if fsops.is_fatal(error):
                    raise
                result.problems.append([rel, fsops.explain(error)])
        for number, (rel, path, old) in enumerate(todo, 1):
            if progress:
                progress(number, len(todo), rel)
            try:
                source, copy = fsops.put(path, self.current, rel, archive, expect=old)
                state[rel] = [copy.size, copy.mtime_ns, copy.link, source.mtime_ns]
                result.copied += 1
                result.bytes += source.size
            except (OSError, FileProblem) as error:
                if fsops.is_fatal(error):
                    raise
                # put() may have archived the old copy before failing.
                if fsops.entry(os.path.join(self.current, rel)) is None:
                    state.pop(rel, None)
                result.problems.append([path, fsops.explain(error)])

        if result.changed or not runs:
            self._save_manifest(run, {"sources": {labels[s]: s for s in sources}, "files": state})
            self.prune(keep)
        else:
            run = runs[-1]
        return run, result

    def _unchanged(self, path, item, rel, old, before):
        if item.link is not None or old.link is not None:
            return item.link == old.link
        if item.size != old.size:
            return False
        record = before.get(rel)
        if record and record[3] == item.mtime_ns and record[1] == old.mtime_ns:
            return True
        if not fsops.close_times(item, old):
            return False
        try:
            return fsops.same_content(path, os.path.join(self.current, rel))
        except OSError:
            return False

    def prune(self, keep):
        """Keep the newest `keep` versions. keep=0 keeps everything."""
        runs = self.runs()
        if not keep or len(runs) <= keep:
            return
        oldest_kept = runs[-keep]
        # Manifests go first: a manifest must never outlive the files it needs.
        for run in runs[:-keep]:
            os.unlink(os.path.join(self.manifests, run + ".json.gz"))
        for run in self._stamps(self.versions):
            if run <= oldest_kept:
                shutil.rmtree(os.path.join(self.versions, run))

    def locate(self, rel, run):
        """Where the content that `rel` had at `run` is stored now."""
        for later in self._stamps(self.versions):
            if later > run:
                path = os.path.join(self.versions, later, rel)
                if fsops.entry(path) is not None:
                    return path
        return os.path.join(self.current, rel)

    def restore(self, run=None, only=(), target=None, progress=None):
        """Restore files from a run.

        With no target, files go back to their original folders. A different
        file already there is kept, renamed with "(before restore ...)".
        """
        runs = self.runs()
        if not runs:
            raise ValueError("this backup has no versions yet")
        run = run or runs[-1]
        data = self.manifest(run)
        only = [p.strip("/") for p in only]
        chosen = {rel: item for rel, item in data["files"].items()
                  if not only or any(rel == p or rel.startswith(p + "/") for p in only)}
        if only and not chosen:
            raise ValueError("nothing in that version matches: " + ", ".join(only))
        result = Result()
        for number, (rel, (size, mtime, link, _)) in enumerate(sorted(chosen.items()), 1):
            if progress:
                progress(number, len(chosen), rel)
            label, _, inner = rel.partition("/")
            if ".." in rel.split("/") or not inner:
                result.problems.append([rel, "unsafe path in the backup list"])
                continue
            root, place = (target, rel) if target else (data["sources"].get(label), inner)
            try:
                if not root:
                    raise FileProblem("its original folder is unknown; restore to another folder")
                stored = self.locate(rel, run)
                found = fsops.entry(stored)
                if found is None or (found.link, found.size) != (link, size):
                    raise FileProblem("the stored copy is missing or damaged")
                destination = os.path.join(root, place)
                if os.path.lexists(destination):
                    if fsops.same_content(stored, destination):
                        continue
                    if fsops.entry(destination) is None:
                        raise FileProblem("a folder with the same name is in the way")
                    stem, ext = os.path.splitext(destination)
                    when = datetime.now().strftime("%Y-%m-%d %H%M%S")
                    aside = fsops._free_name(f"{stem} (before restore {when}){ext}")
                    os.rename(destination, aside)
                    result.conflicts.append(aside)
                fsops.put(stored, root, place)
                result.copied += 1
                result.bytes += size
            except (OSError, FileProblem) as error:
                if fsops.is_fatal(error):
                    raise
                result.problems.append([rel, fsops.explain(error)])
        return run, result
