"""Create, schedule and run backup, sync and import jobs."""
import contextlib
import errno
import os
import re
import secrets
import time
from datetime import datetime, timedelta

from . import config, drives, fsops, importer, status, sync, system
from .awake import awake
from .backup import BackupSet

EVERY = {"10min": "every 10 minutes", "30min": "every 30 minutes", "hourly": "every hour", "daily": "every day",
         "weekly": "every week", "monthly": "every month", "manual": "no schedule"}
MINUTES = {"10min": 10, "30min": 30, "hourly": 60}  # these count from the last run, and the others go by the clock
KEEP = 15  # versions of a new backup plan
DAYS = ("monday", "tuesday", "wednesday", "thursday", "friday", "saturday", "sunday")


class JobError(Exception):
    pass


class DriveAway(JobError):
    """The job's drive is not connected. The job waits for it."""


class Busy(JobError):
    pass


class Stopped(JobError):
    """Ended by the user while it ran. Files already copied stay."""


class Paused(Stopped):
    def __init__(self):
        super().__init__("Paused")


class Removed(Stopped):
    def __init__(self):
        super().__init__("Stopped, as the job was removed")


class Left(Stopped):
    def __init__(self):
        super().__init__("Stopped, as StowLock was closed")


class Changed(Exception):
    """Other folders were chosen while the job ran, so it starts over with them."""


def schedule(every="daily", at="18:00", day="monday", connect=False):
    """connect: also each time the drive is connected. Until version 0.7.1 it was one of the values for every."""
    if every == "connect":
        every, connect = "manual", True
    if every not in EVERY:
        raise JobError("choose one of: " + ", ".join(EVERY))
    if not re.fullmatch(r"([01]\d|2[0-3]):[0-5]\d", at):
        raise JobError("the time must look like 18:30")
    if day not in DAYS:
        raise JobError("the day must be a weekday name such as monday")
    return {"every": every, "at": at, "day": day, "connect": bool(connect)}


def when(plan):
    """A schedule in words."""
    if plan["every"] == "manual":
        return "when connected" if plan["connect"] else "only by hand"
    return EVERY[plan["every"]] + (" and when connected" if plan["connect"] else "")


def automatic(job):
    """Whether a job ever starts by itself."""
    if job["type"] == "sync":
        return job["live"]
    return job["schedule"]["every"] != "manual" or job["schedule"]["connect"]


def last_due(plan, now):
    """The most recent moment this schedule should have run, or None. The service handles connections."""
    every = plan["every"]
    if every == "manual":
        return None
    if every in MINUTES:
        return now - timedelta(minutes=MINUTES[every])
    hour, minute = map(int, plan["at"].split(":"))
    due = now.replace(hour=hour, minute=minute, second=0, microsecond=0)
    if every == "daily":
        return due if due <= now else due - timedelta(days=1)
    if every == "weekly":
        due -= timedelta(days=(now.weekday() - DAYS.index(plan["day"])) % 7)
        return due if due <= now else due - timedelta(days=7)
    due = due.replace(day=1)
    return due if due <= now else (due - timedelta(days=1)).replace(day=1)


def done_since(job, moment, now):
    """Whether a job ran after a moment.

    A run in the future does not count: Windows and Ubuntu read a computer's clock differently,
    so after switching between them the time can be hours off until it is corrected online.
    """
    done = job.get("last_ok")
    return bool(done) and moment <= datetime.fromisoformat(done) <= now + timedelta(minutes=1)


def is_due(job, now):
    due = last_due(job["schedule"], now) if job["type"] == "backup" else None
    if due and job["schedule"]["every"] in MINUTES:
        due -= timedelta(seconds=job.get("took", 0))  # the break begins when a backup ends, however long it takes
    return due is not None and not done_since(job, due, now)


def get(key):
    found = [j for j in config.load()["jobs"] if key in (j["id"], j["name"])]
    if not found:
        raise JobError(f"there is no job called {key!r}. Run 'stowlock jobs' to see them")
    return found[0]


def folder(job, mount, *more):
    kind = {"backup": "Backups", "sync": "Sync"}[job["type"]]
    return os.path.join(mount, "StowLock", job["computer"], kind, job["folder"], *more)


def _checked_folder(path, mount, create=False):
    path = os.path.realpath(os.path.expanduser(path))
    if create:
        os.makedirs(path, exist_ok=True)
    if not os.path.isdir(path):
        raise JobError(f"the folder {path} does not exist")
    mount = os.path.realpath(mount)
    if system.inside(path, mount):
        raise JobError(f"{path} is on the drive itself; choose a folder on this computer")
    if system.inside(mount, path):
        raise JobError(f"{path} contains the drive; choose a smaller folder")
    return path


def _add(kind, name, volume, fields):
    name = name.strip()
    if not name or "\n" in name:
        raise JobError("please give the job a name")
    with config.edit() as data:
        if any(j["name"].casefold() == name.casefold() for j in data["jobs"]):
            raise JobError(f"there is already a job called {name!r}")
        job = {"id": secrets.token_hex(4), "type": kind, "name": name, "drive": volume.uuid,
               "drive_label": volume.label, "computer": data["computer"],
               "folder": config.safe_name(name), "excludes": [], "last_ok": None, **fields}
        base, number = job["folder"], 2
        while fsops.exists(folder(job, volume.mount)):
            job["folder"], number = f"{base} {number}", number + 1
        sync.mark(volume.mount, folder(job, volume.mount), job["id"])
        data["jobs"].append(job)
    with contextlib.suppress(OSError):
        config.leave_card(volume.mount)
    return job


def _checked_sources(sources, mount):
    paths = list(dict.fromkeys(_checked_folder(s, mount) for s in sources))
    if not paths:
        raise JobError("choose at least one folder to back up")
    for one in paths:
        if any(one != other and system.inside(one, other) for other in paths):
            raise JobError(f"{one} is already inside another chosen folder")
    return paths


def _check_keep(keep):
    if keep < 0:
        raise JobError("the number of versions cannot be negative")


def add_backup(name, sources, volume, plan=None, keep=KEEP, excludes=()):
    paths = _checked_sources(sources, volume.mount)
    _check_keep(keep)
    return _add("backup", name, volume, {
        "sources": paths, "schedule": plan or schedule(), "keep": keep,
        "excludes": list(excludes)})


def _checked_sync(path, mount, own=None):
    path = _checked_folder(path, mount, create=True)
    for job in config.load()["jobs"]:
        other = job.get("path")
        if other and job["id"] != own and (system.inside(path, other) or system.inside(other, path)):
            raise JobError(f"{path} overlaps the folder of the sync {job['name']!r}")
    return path


def add_sync(name, path, volume, live=True, excludes=()):
    path = _checked_sync(path, volume.mount)
    return _add("sync", name, volume, {"path": path, "live": live, "excludes": list(excludes)})


def sync_folder():
    """What is suggested for a new sync, unless another one has it already."""
    path = os.path.normpath(os.path.expanduser("~/Sync"))
    return [] if any(path == job.get("path") for job in config.load()["jobs"]) else [path]


def free_name(name):
    taken = {job["name"].casefold() for job in config.load()["jobs"]}
    return next(n for n in (name, *(f"{name} {number}" for number in range(2, 1000))) if n.casefold() not in taken)


def pause(key, on=True, halted=False):
    """Paused jobs are skipped by the background service. They can still be run by hand.

    halted also stops a run in progress that was started by hand. Resuming the job in the window goes on with it.
    """
    job = get(key)
    with config.edit() as data:
        for saved in data["jobs"]:
            if saved["id"] == job["id"]:
                saved.update(paused=on, halted=on and halted)
    return job


def _baseline(job):
    """Where a sync remembers its files. Another folder on this computer gets a memory of its own."""
    return os.path.join(config.state_dir(), "sync", "-".join(filter(None, (job["id"], job.get("memory")))) + ".json")


def update(key, **changes):
    """Change a job, also while it runs. Allowed: name, and sources, schedule, keep or path, live."""
    job = get(key)
    allowed = {"name", "sources", "schedule", "keep"} if job["type"] == "backup" else {"name", "path", "live"}
    if set(changes) - allowed:
        raise JobError(f"that setting does not belong to {job['name']!r}")
    changes = {k: v for k, v in changes.items() if v != job[k]}
    if "name" in changes:
        changes["name"] = changes["name"].strip()
        if not changes["name"] or "\n" in changes["name"]:
            raise JobError("please give the job a name")
    if "keep" in changes:
        _check_keep(changes["keep"])
    if "sources" in changes or "path" in changes:
        mount = drives.mount_of(job["drive"])
        if not mount:
            raise DriveAway(f"connect {job['drive_label']} first to change the folders")
        if "sources" in changes:
            changes["sources"] = _checked_sources(changes["sources"], mount)
        else:
            changes["path"] = _checked_sync(changes["path"], mount, job["id"])
    if "path" in changes:
        # What the old folder held must not make the new one look emptied: start from a merge, which deletes nothing.
        changes["memory"] = secrets.token_hex(4)
    with config.edit() as data:
        if any(j["id"] != job["id"] and j["name"].casefold() == changes.get("name", job["name"]).casefold()
               for j in data["jobs"]):
            raise JobError(f"there is already a job called {changes['name']!r}")
        for saved in data["jobs"]:
            if saved["id"] == job["id"]:
                saved.update(changes)
                return dict(saved)
    raise JobError("this job no longer exists")


def remove(job_id):
    """Forget a job, and stop it where it runs. Its files on the drive and the computer are left alone."""
    job = get(job_id)
    with config.edit() as data:
        data["jobs"] = [j for j in data["jobs"] if j["id"] != job["id"]]
    return job


@contextlib.contextmanager
def _exclusive(name):
    os.makedirs(config.state_dir(), mode=0o700, exist_ok=True)
    with open(os.path.join(config.state_dir(), f"{name}.lock"), "w") as lock:
        try:
            system.lock(lock, wait=False)
        except BlockingIOError:
            raise Busy("this job is already running") from None
        yield


def _now(job):
    """The present settings of a job that runs, or None after it was removed."""
    return next((j for j in config.load()["jobs"] if j["id"] == job["id"]), None)


def _moved(job, now):
    return any(now.get(part) != job.get(part) for part in ("sources", "path", "excludes"))


def _watched(job, stop, *calls):
    """Wrap progress callbacks, so that the user can also pause, change or remove a job that runs."""
    last = [time.monotonic()]

    def report(*args):
        if time.monotonic() - last[0] >= 1:
            last[0] = time.monotonic()
            if stop and stop():
                raise Left
            now = _now(job)
            if now is None:
                raise Removed
            if now.get("halted") or now.get("paused") and not job.get("paused"):
                raise Paused
            if _moved(job, now):
                raise Changed
            job["paused"] = now.get("paused")  # it may be resumed and paused again
        for call in filter(None, calls):
            call(*args)
    return report


def away(job, volumes):
    """Why a job cannot run now. Many drives share a name, and a reset or a format turns a drive into a new one."""
    label = job["drive_label"]
    if any(v.label == label for v in volumes) and not any(v.uuid == job["drive"] for v in volumes):
        return f"made for another drive named {label}, or before it was erased"
    return "waiting for the drive"


def run(key, allow_deletes=False, progress=None, quiet=False, meter=None, last=..., stop=None):
    """Run one job now. Returns a fsops.Result.

    last is its last_ok when the caller decided to run it. If it has run since then, that is enough.
    A quiet run is only reported when there is something new to say. It ends early once stop() is true.
    """
    job = get(key)
    volumes = drives.volumes()
    mount = drives.mount_of(job["drive"], volumes)
    if not mount:
        why = away(job, volumes)
        raise DriveAway(f"{job['name']} was {why}. For this drive, make a new one" if why.startswith("made") else
                        f"{job['drive_label']} is not connected. {job['name']} will wait for it")
    with _exclusive(job["id"]), awake(job["name"]), fsops.using(mount):
        job, whole = get(job["id"]), fsops.Result()  # it may have been edited a moment ago
        if last is not ... and job.get("last_ok") != last:
            raise Busy("this job has just run")
        if job.get("halted"):
            pause(job["id"])  # it goes on now
            job["halted"] = False
        # The report is there before the other programs see that the run has ended.
        with status.sharing(job, quiet) if job["type"] == "backup" else contextlib.nullcontext() as share:
            try:
                while True:
                    try:
                        _round(job, mount, whole, allow_deletes, stop, progress, share, meter)
                        break
                    except Changed:
                        job = _now(job)
                        if not job:
                            raise Removed from None
            except Stopped as error:
                config.report(job["id"], job["name"], whole, note=str(error))
                raise
            except (OSError, sync.TooManyDeletions, ValueError, EOFError, fsops.FileProblem) as error:
                if isinstance(error, fsops.FileProblem):  # a folder of StowLock itself
                    error = OSError(str(error))
                if isinstance(error, OSError) and not os.path.isdir(mount):
                    error = OSError(errno.ENODEV, fsops.UNPLUGGED)
                if not quiet or _news(job, whole, fsops.tell(error)):
                    config.report(job["id"], job["name"], whole, error)
                raise error
            if not quiet or _news(job, whole):
                config.report(job["id"], (_now(job) or job)["name"], whole)
    with contextlib.suppress(OSError, fsops.FileProblem):
        config.leave_card(mount)  # also for drives set up with an earlier version
    return whole


def _news(job, whole, error=None):
    """Whether the newest report of a job says something else, so that the same problem is not reported every 10 minutes."""
    last = (config.history(1, job["id"]) or [{}])[0]
    return bool(whole.changed or error != last.get("error") or whole.problems != last.get("problems", []))


def _round(job, mount, whole, allow_deletes, stop, progress, *meters):
    """Run a job with the folders it has now, and add what was done to the whole."""
    started, began, backup = datetime.now(), time.monotonic(), job["type"] == "backup"
    patterns, place = (*fsops.DEFAULT_EXCLUDES, *job["excludes"]), folder(job, mount)
    archive = os.path.join(mount, "StowLock", job["computer"], "Archive", job["folder"])
    fsops.no_links(mount, archive, *(os.path.join(place, n) for n in ("current", "versions", ".manifests", "manifests"))
                   if backup else (place,))
    if sync.claim(mount, place, job["id"], bool(job.get("last_ok"))) and not backup:
        with contextlib.suppress(FileNotFoundError):
            os.unlink(_baseline(job))  # starts from a merge, which deletes nothing
    worker = BackupSet(place) if backup else sync.Syncer(
        job["id"], job["path"], place, archive, _baseline(job), patterns)
    try:
        if backup:
            worker.run(job["sources"], patterns, lambda: (_now(job) or {"keep": 0})["keep"], progress=progress,
                       meter=_watched(job, stop, *meters))
        else:
            worker.run(allow_deletes, _watched(job, stop, progress), moved=_watched(job, stop))
    finally:
        done = worker.result
        whole.copied, whole.removed = whole.copied + done.copied, whole.removed + done.removed
        whole.moved += done.moved
        whole.bytes, whole.conflicts = whole.bytes + done.bytes, whole.conflicts + done.conflicts
        whole.problems = done.problems
    with config.edit() as data:  # before anyone else can start it
        for saved in data["jobs"]:
            if saved["id"] == job["id"]:
                if _moved(job, saved):
                    raise Changed
                saved["last_ok"] = started.isoformat(timespec="seconds")
                saved["took"] = round(time.monotonic() - began)


def run_import(source, volume, progress=None):
    """Import from a card or USB stick (a mounted Volume) onto a drive."""
    if source.uuid == volume.uuid:
        raise JobError("the card and the destination are the same drive")
    place = os.path.join(volume.mount, "StowLock", config.load()["computer"], "Imports",
                         config.safe_name(source.label, "Card"))
    with _exclusive("import"), awake("Import"), fsops.using(volume.mount):
        try:
            fsops.make_folder(volume.mount, place)
            result = importer.run(source.mount, place, progress=progress)
        except (OSError, fsops.FileProblem) as error:
            config.report("import", f"Import from {source.label}", error=error)
            raise OSError(str(error)) if isinstance(error, fsops.FileProblem) else error
        config.report("import", f"Import from {source.label}", result)
    return result


def set_auto_import(source, volume, on=True):
    with config.edit() as data:
        data["imports"] = [r for r in data["imports"] if r["source"] != source.uuid]
        if on:
            data["imports"].append({"source": source.uuid, "label": source.label,
                                    "drive": volume.uuid})


def backup_sets():
    """Every backup on every connected drive, including those of other computers."""
    found = []
    for volume in drives.volumes():
        if not volume.mount:
            continue
        top = os.path.join(volume.mount, "StowLock")
        for computer in _folders(top):
            for name in _folders(os.path.join(top, computer, "Backups")):
                store = BackupSet(os.path.join(top, computer, "Backups", name))
                try:
                    runs = store.runs()
                except (OSError, fsops.FileProblem):  # damaged, or not ours; the others can still be restored
                    continue
                if runs:
                    found.append({"name": name, "computer": computer, "drive": volume.label,
                                  "uuid": volume.uuid, "runs": runs, "store": store, "mount": volume.mount})
    return found


def _folders(path):
    try:
        return sorted(e.name for e in os.scandir(path) if e.is_dir(follow_symlinks=False))
    except OSError:
        return []


def _own_folders():
    return {os.path.normcase(s) for j in config.load()["jobs"] for s in j.get("sources", ())}


def no_way_back(item, sources):
    """Why files cannot go back to these original folders, or None."""
    if item["computer"] != config.load()["computer"]:
        return "Made on another computer"
    if not _own_folders() & {os.path.normcase(source) for source in sources}:
        return "The original folders are not in a backup plan on this computer"
    return None


def restore(item, run_name=None, only=(), target=None, progress=None):
    if target is None and item["computer"] != config.load()["computer"]:
        raise JobError("this backup was made on another computer; choose a folder to restore into")
    target = os.path.abspath(os.path.expanduser(target)) if target else None
    try:
        with awake("Restore"), fsops.using(item["mount"]):
            about = {"id": "restore", "name": item["name"], "drive_label": item["drive"]}
            with status.sharing(about, doing="Restoring") as share:
                _, result = item["store"].restore(run_name, only, target, progress, _own_folders(), share)
    except (OSError, fsops.FileProblem) as error:
        config.report("restore", f"Restore {item['name']}", error=error)
        raise OSError(str(error)) if isinstance(error, fsops.FileProblem) else error
    config.report("restore", f"Restore {item['name']}", result)
    return result
