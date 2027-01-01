"""Copy photos and files from a card or USB stick. The source is never changed."""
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
    for rel, item in fsops.scan(destination, ()).files.items() if os.path.isdir(destination) else ():
        _, _, inner = rel.partition("/")
        known.setdefault((inner, item.size), []).append(fsops.at(destination, rel))
    day = today or datetime.now().strftime("%Y-%m-%d")
    root = os.path.join(destination, day)
    above, own = os.path.split(destination)
    fsops.make_parent(above, f"{own}/{day}/-")
    for number, (rel, item) in enumerate(sorted(found.files.items()), 1):
        if progress:
            progress(number, len(found.files), rel)
        path = fsops.at(source, rel)
        try:
            if any(fsops.same_content(path, old) for old in known.get((rel, item.size), ())):
                continue
            place = rel
            stem, ext = os.path.splitext(rel)
            count = 2
            while os.path.lexists(fsops.at(root, place)):
                place, count = f"{stem} ({count}){ext}", count + 1
            fsops.put(path, root, place)
            result.copied += 1
            result.bytes += item.size
        except (OSError, FileProblem) as error:
            fsops.stop_if_fatal(error, destination)
            result.problems.append([rel, fsops.explain(error)])
    if not result.copied:
        try:
            os.rmdir(root)
        except OSError:
            pass
    return result
