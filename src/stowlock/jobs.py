"""Create, schedule and run backup, sync and import jobs."""
import contextlib
import errno
import os
import re
import secrets
import time
from datetime import datetime, timedelta

from . import config, drives, fsops, importer, sync, system
from .awake import awake
from .backup import BackupSet

EVERY = ("connect", "manual", "hourly", "daily", "weekly", "monthly")
EVERY_TEXT = {"connect": "when connected", "manual": "only by hand"}
DAYS = ("monday", "tuesday", "wednesday", "thursday", "friday", "saturday", "sunday")


class JobError(Exception):
    pass


class DriveAway(JobError):
    """The job's drive is not connected. The job waits for it."""


class Busy(JobError):
    pass


class Paused(JobError):
    """Paused by the user while it ran in the background. Files already copied stay."""


def schedule(every="daily", at="18:00", day="monday"):
    if every not in EVERY:
        raise JobError("choose one of: " + ", ".join(EVERY))
    if not re.fullmatch(r"([01]\d|2[0-3]):[0-5]\d", at):
        raise JobError("the time must look like 18:30")
    if day not in DAYS:
        raise JobError("the day must be a weekday name such as monday")
    return {"every": every, "at": at, "day": day}


def last_due(plan, now):
    """The most recent moment this schedule should have run, or None."""
    every = plan["every"]
    if every in ("manual", "connect"):  # the service handles connections
        return None
    if every == "hourly":
        return now.replace(minute=0, second=0, microsecond=0)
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


def add_backup(name, sources, volume, plan=None, keep=30, excludes=()):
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


def add_mirror(volume, path="~/Mirror"):
    """A ready-made Mirror folder, like Toolkit's."""
    return add_sync("Mirror", path, volume)


def pause(key, on=True):
    """Paused jobs are skipped by the background service. They can still be run by hand."""
    job = get(key)
    with config.edit() as data:
        for saved in data["jobs"]:
            if saved["id"] == job["id"]:
                saved["paused"] = on
    return job


def _baseline(job):
    return os.path.join(config.state_dir(), "sync", job["id"] + ".json")


def update(key, **changes):
    """Change a job. Allowed: name, and sources, schedule, keep or path, live."""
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
    with _exclusive(job["id"]):
        if changes.get("path", job.get("path")) != job.get("path"):
            # What the old folder held must not make the new one look emptied: start
            # from a merge, which deletes nothing.
            with contextlib.suppress(FileNotFoundError):
                os.unlink(_baseline(job))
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
    """Forget a job. Its files on the drive and the computer are left alone."""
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


def _record(job, name, result=None, error=None, quiet=False):
    if quiet and not error and result and not result.changed and not result.problems:
        return
    config.log({"time": datetime.now().isoformat(timespec="seconds"), "job": job, "name": name,
                "ok": error is None, "error": error, **(result.as_dict() if result else {})})


def _stop_when_paused(job_id, call):
    """Wrap a progress callback so that pausing also stops a run in progress."""
    last = [time.monotonic()]

    def report(*args):
        if time.monotonic() - last[0] >= 1:
            last[0] = time.monotonic()
            if any(j["id"] == job_id and j.get("paused") for j in config.load()["jobs"]):
                raise Paused("paused; it goes on from here when you resume it")
        if call:
            call(*args)
    return report


def away(job, volumes):
    """Why a job cannot run now. Many drives share a name, and a reset or a format turns a drive into a new one."""
    label = job["drive_label"]
    if any(v.label == label for v in volumes) and not any(v.uuid == job["drive"] for v in volumes):
        return f"made for another drive named {label}, or before it was erased"
    return "waiting for the drive"


def run(key, allow_deletes=False, progress=None, quiet=False, meter=None, background=False, last=...):
    """Run one job now. Returns a fsops.Result.

    last is its last_ok when the caller decided to run it. If it has run since then, that is enough.
    """
    job = get(key)
    volumes = drives.volumes()
    mount = drives.mount_of(job["drive"], volumes)
    if not mount:
        why = away(job, volumes)
        raise DriveAway(f"{job['name']} was {why}. For this drive, make a new one" if why.startswith("made") else
                        f"{job['drive_label']} is not connected. {job['name']} will wait for it")
    with _exclusive(job["id"]), awake(job["name"]):
        job = get(job["id"])  # it may have been edited a moment ago
        if last is not ... and job.get("last_ok") != last:
            raise Busy("this job has just run")
        patterns = (*fsops.DEFAULT_EXCLUDES, *job["excludes"])
        if background:
            if job["type"] == "backup":
                meter = _stop_when_paused(job["id"], meter)
            else:
                progress = _stop_when_paused(job["id"], progress)
        started = datetime.now()
        try:
            place = folder(job, mount)
            archive = os.path.join(mount, "StowLock", job["computer"], "Archive", job["folder"])
            fsops.no_links(mount, archive, *(os.path.join(place, n) for n in ("current", "versions", "manifests"))
                           if job["type"] == "backup" else (place,))
            if sync.claim(mount, place, job["id"], bool(job.get("last_ok"))) and job["type"] == "sync":
                with contextlib.suppress(FileNotFoundError):
                    os.unlink(_baseline(job))  # starts from a merge, which deletes nothing
            if job["type"] == "backup":
                _, result = BackupSet(place).run(job["sources"], patterns, job["keep"],
                                                 progress=progress, meter=meter)
            else:
                result = sync.Syncer(job["id"], job["path"], place, archive, _baseline(job),
                                     patterns).run(allow_deletes, progress)
        except (OSError, sync.TooManyDeletions, ValueError, EOFError) as error:
            if isinstance(error, OSError) and not os.path.isdir(mount):
                error = OSError(errno.ENODEV, fsops.UNPLUGGED)
            _record(job["id"], job["name"], error=fsops.tell(error))
            raise error
        _record(job["id"], job["name"], result, quiet=quiet)
        with config.edit() as data:  # before anyone else can start it
            for saved in data["jobs"]:
                if saved["id"] == job["id"]:
                    saved["last_ok"] = started.isoformat(timespec="seconds")
    with contextlib.suppress(OSError):
        config.leave_card(mount)  # also for drives set up with an earlier version
    return result


def run_import(source, volume, progress=None):
    """Import from a card or USB stick (a mounted Volume) onto a drive."""
    if source.uuid == volume.uuid:
        raise JobError("the card and the destination are the same drive")
    place = os.path.join(volume.mount, "StowLock", config.load()["computer"], "Imports",
                         config.safe_name(source.label, "Card"))
    with _exclusive("import"), awake("Import"):
        try:
            fsops.make_folder(volume.mount, place)
            result = importer.run(source.mount, place, progress=progress)
        except OSError as error:
            _record("import", f"Import from {source.label}", error=fsops.tell(error))
            raise
        _record("import", f"Import from {source.label}", result)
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
                runs = store.runs()
                if runs:
                    found.append({"name": name, "computer": computer, "drive": volume.label,
                                  "uuid": volume.uuid, "runs": runs, "store": store})
    return found


def _folders(path):
    try:
        return sorted(e.name for e in os.scandir(path) if e.is_dir(follow_symlinks=False))
    except OSError:
        return []


def restore(item, run_name=None, only=(), target=None, progress=None):
    if target is None and item["computer"] != config.load()["computer"]:
        raise JobError("this backup was made on another computer; choose a folder to restore into")
    target = os.path.abspath(os.path.expanduser(target)) if target else None
    try:
        with awake("Restore"):
            known = {os.path.normcase(s) for j in config.load()["jobs"] for s in j.get("sources", ())}
            _, result = item["store"].restore(run_name, only, target, progress, known)
    except OSError as error:
        _record("restore", f"Restore {item['name']}", error=fsops.tell(error))
        raise
    _record("restore", f"Restore {item['name']}", result)
    return result
