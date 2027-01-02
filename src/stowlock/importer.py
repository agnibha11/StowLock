"""Copy photos and files from a card or USB stick. The source is never changed."""
import errno
import os
from datetime import datetime

from . import fsops, system
from .fsops import FileProblem, Result


def run(source, destination, patterns=fsops.DEFAULT_EXCLUDES, progress=None, today=None):
    """Import into destination/<date>/. Files imported before are skipped."""
    source, destination = system.long(source), system.long(destination)
    found = fsops.scan(source, patterns)
    result = Result(problems=[[p or system.short(source), why] for p, why in found.unreadable.items()])
    if "" in found.unreadable:
        raise OSError("the card could not be read: " + found.unreadable[""])
    known = {}
    if fsops.exists(destination):
        fsops.remove_stale_temps(destination)
    for rel, item in fsops.scan(destination, ()).files.items():
        _, _, inner = rel.partition("/")
        known.setdefault((inner, item.size), []).append(fsops.at(destination, rel))
    day = today or datetime.now().strftime("%Y-%m-%d")
    root = os.path.join(destination, day)
    above, own = os.path.split(destination)
    fsops.make_parent(above, f"{own}/{day}/-")
    todo, names, number = [], {}, 0
    spelled = fsops.fold if fsops.traits(root).case_blind else str

    def start(rel):
        nonlocal number
        number += 1
        if progress:
            progress(number, len(found.files), rel)
    for rel, item in sorted(found.files.items()):
        path = fsops.at(source, rel)
        try:
            if any(fsops.same_content(path, old) for old in known.get((rel, item.size), ())):
                start(rel)
                continue
            place, (stem, ext), count = rel, os.path.splitext(rel), 2
            while spelled(place) in names or fsops.exists(fsops.at(root, place)):
                place, count = fsops.longer(stem, f" ({count}){ext}"), count + 1
        except (OSError, FileProblem) as error:
            fsops.stop_if_fatal(error, destination)
            start(rel)
            result.problems.append([rel, fsops.explain(error)])
            continue
        names[spelled(place)] = rel
        todo.append(fsops.Copy(place, (source, rel), item, None))
    for file, copied, _, error in fsops.put_all(todo, root, start=lambda file: start(names[spelled(file.rel)])):
        if error is None:
            result.copied += 1
            result.bytes += copied.size
        else:
            result.problems.append([names[spelled(file.rel)], fsops.explain(error)])
            if not os.path.isdir(source):
                raise OSError(errno.ENODEV, "the card was unplugged")
    if not result.copied:
        try:
            os.rmdir(root)
        except OSError:
            pass
    return result
