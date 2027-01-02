"""The stowlock command."""
import argparse
import getpass
import json
import os
import re
import sys

from . import __version__, config, daemon, drives, fsops, google, health, jobs, security, status, sync
from .opal import recovery
from .opal.drive import SecurityError
from .opal.protocol import ProtocolError
from .opal.transport import TransportError

ERRORS = (jobs.JobError, google.GoogleError, drives.DriveError, SecurityError, ProtocolError, TransportError,
          sync.TooManyDeletions, ValueError, OSError)


GOOGLE = ("google-save", "google-recover", "google-delete")


def size(number):
    if number is None:
        return "?"
    for unit in ("B", "kB", "MB", "GB", "TB"):
        if number < 1000 or unit == "TB":
            return f"{number:.0f} {unit}" if unit == "B" else f"{number:.1f} {unit}"
        number /= 1000


def progress(number, total, name):
    if sys.stderr.isatty():
        line = f"[{number}/{total}] {name}"
        printable = "".join(c if c.isprintable() else "?" for c in line)
        sys.stderr.write("\r\x1b[K" + printable[:100] + ("\n" if number == total else ""))
        sys.stderr.flush()


def show(text, **where):
    """Print text that may hold names from a drive. Those could carry codes that control the terminal."""
    text = re.sub(r"[\x00-\x08\x0b-\x1f\x7f-\x9f\u202a-\u202e\u2066-\u2069]", "?", str(text))
    print(text.encode(errors="backslashreplace").decode(), **where)


def report(result, what="Done"):
    parts = [f"{result.copied} copied ({size(result.bytes)})"]
    if result.moved:
        parts.append(f"{result.moved} renamed")
    if result.removed:
        parts.append(f"{result.removed} removed and kept in the archive")
    show(f"{what}: " + ", ".join(parts))
    for path in result.conflicts:
        show(f"  kept both versions: {path}")
    for path, why in result.problems:
        show(f"  not handled: {path} ({why})")
    return 1 if result.problems else 0


def ask(question, default=""):
    shown = f"{question} [{default}]: " if default else f"{question}: "
    return input(shown).strip() or default


def yes(question, default=True):
    while True:
        answer = ask(question + (" (Y/n)" if default else " (y/N)")).lower()
        if not answer:
            return default
        if answer in ("y", "yes", "n", "no"):
            return answer[0] == "y"


def read_password(prompt="Drive password: "):
    """From the terminal without echo, or one line on standard input."""
    if sys.stdin.isatty():
        return getpass.getpass(prompt)
    return sys.stdin.readline().rstrip("\n")


def new_password():
    password = read_password("New drive password: ")
    security.check_new(password, password)
    score, tip = security.strength(password)
    print("Strength: " + ("very weak", "weak", "fair", "good", "strong")[score]
          + (f". {tip}" if tip else ""))
    security.check_new(password, read_password("Repeat the password: "))
    return password


def new_recovery_code():
    """Show a code and make sure it was saved, before the drive is touched."""
    code = recovery.new()
    print(f"\nRecovery code:\n\n    {code}\n\n"
          "If you forget the password, this code opens the drive and lets you choose a new one.\n"
          "Write it down or put it in a password manager, and keep it away from the drive.\n"
          "It is shown only now. Anyone who has it can open the drive.\n"
          "If you lose both the password and this code, the files are gone for good.\n")
    if ask("Type the last five characters of the code you saved").upper() != code[-5:]:
        raise SecurityError("that does not match the code")
    return code


# ---------- commands ----------

def cmd_setup(args):
    print("Welcome to StowLock. This takes about a minute. Your name and email are kept on this computer\n"
          "and on the drives you back up to, never online.\n")
    old = config.load()["profile"]
    card = None if old else next(filter(None, (config.read_card(v.mount) for v in drives.volumes() if v.mount)), None)
    if card:
        show(f"Welcome back, {card['name']}. Your drive is already set up on {' and '.join(card['computers'])}.\n"
             "This system gets its own backup plan, and its backups are kept apart on the drive.\n")
    old = old or card or {}
    config.set_profile(ask("Your name", old.get("name", "") or getpass.getuser()),
                       ask("Email (optional, only shown to you)", old.get("email", "")))
    while not (ready := [v for v in drives.volumes() if v.mount]):
        if not yes("\nNo external drive found. Plug one in. Look again?"):
            print("Profile saved. Run 'stowlock setup' again when the drive is connected.")
            return 0
    print("\nDrives:")
    for number, volume in enumerate(ready, 1):
        show(f"  {number}. {volume.label} ({size(volume.size)}, {size(volume.free)} free)")
    while True:
        choice = ask("Which drive", "1")
        if choice.isdigit() and 1 <= int(choice) <= len(ready):
            volume = ready[int(choice) - 1]
            break
    if yes("\nBack up your folders to it?"):
        home = os.path.expanduser("~")
        usual = [f for f in ("Documents", "Pictures", "Desktop", "Music", "Videos")
                 if os.path.isdir(os.path.join(home, f))]
        print("Folders, separated by commas.")
        folders = [f.strip() for f in ask("Folders", ", ".join(usual)).split(",") if f.strip()]
        every = ask(f"Frequency ({', '.join(jobs.EVERY)})", "daily")
        at = ask("At what time", "18:00") if every in ("daily", "weekly", "monthly") else "18:00"
        connect = yes("Also back up each time the drive is connected?")
        job = jobs.add_backup("My backup", [os.path.join(home, os.path.expanduser(f)) for f in folders],
                              volume, jobs.schedule(every, at, connect=connect))
        show(f"Created {job['name']!r}.")
    if yes("\nKeep a folder the same on the computer and the drive?", False):
        job = jobs.add_sync("My sync", ask("Folder", "~/Sync"), volume)
        show(f"Created {job['name']!r}. Changes in {job['path']} and on the drive are copied both ways.")
    if config.load()["jobs"] and yes("\nRun jobs automatically in the background?"):
        try:
            daemon.service_switch(True)
            print("The background service is on.")
        except jobs.JobError as error:
            show(f"{error}\nYou can still run jobs with 'stowlock run'.")
    print("\nDrive password: see 'stowlock security status'. All done.")
    return 0


def cmd_profile(args):
    if args.name or args.email is not None:
        old = config.load()["profile"] or {}
        config.set_profile(args.name or old.get("name", ""),
                           old.get("email", "") if args.email is None else args.email)
    found = config.load()["profile"]
    show(f"{found['name']}  {found['email']}".strip() if found else "No profile yet. Run 'stowlock setup'.")


def cmd_drives(args):
    found = drives.external()
    if args.json:
        print(json.dumps([{**vars(d), "volumes": [vars(v) for v in d.volumes]} for d in found], indent=2))
        return
    if not found:
        print("No external drive is connected.")
    for drive in found:
        show(f"{drive.name}  {size(drive.size) if drive.size else 'size unknown'}  {drive.path}")
        for v in drive.volumes:
            state = f"{v.mount}, {size(v.free)} free" if v.mount else "not mounted"
            problem = drives.condition(v)
            state += f", {problem.upper()}" if problem else ""
            show(f"  {v.label}  [{v.uuid}]  {v.fstype}  {state}")


def cmd_health(args):
    found = security.request("health", security_device(args.device))
    if args.json:
        print(json.dumps(found, indent=2))
    else:
        print("\n".join(health.describe(found)))
    return int(found["state"] == "failing")


def cmd_pause(args):
    job = jobs.pause(args.job, args.command == "pause")
    show(f"{job['name']!r} is " + ("paused. Go on with: stowlock resume " + job["id"]
                                   if args.command == "pause" else "on again."))


def cmd_edit(args):
    job, changes = jobs.get(args.job), {}
    for key, value in (("name", args.name), ("keep", args.keep), ("live", args.live)):
        if value is not None:
            changes[key] = value
    if args.folders:
        if job["type"] == "backup":
            changes["sources"] = args.folders
        elif len(args.folders) == 1:
            changes["path"] = args.folders[0]
        else:
            raise jobs.JobError("a sync has one folder on this computer")
    given = {k: getattr(args, k) for k in ("every", "at", "day", "connect") if getattr(args, k) is not None}
    if given:
        changes["schedule"] = jobs.schedule(**{**job["schedule"], **given}) if job["type"] == "backup" else None
    if not changes:
        raise jobs.JobError("say what to change, for example: --every daily --at 20:00")
    show(f"Saved {jobs.update(job['id'], **changes)['name']!r}.")


def cmd_mount(args):
    drives.mount(drives.find(args.drive, mounted=False))
    show("Mounted at " + str(drives.find(args.drive).mount))


def cmd_eject(args):
    volume = drives.find(args.drive, mounted=False)
    drives.eject(next(d for d in drives.external() if any(v.path == volume.path for v in d.volumes)))
    print("It is safe to unplug the drive.")


def cmd_backup(args):
    plan = jobs.schedule(args.every, args.at, args.day, args.connect)
    job = jobs.add_backup(args.name, args.folders, drives.find(args.drive), plan, args.keep, args.exclude)
    show(f"Created {job['name']!r}. Run it now with: stowlock run {job['id']}")
    if jobs.automatic(job) and daemon.service_state() != "active":
        print("To run it automatically, turn on the background service: stowlock service on")


def cmd_sync(args):
    job = jobs.add_sync(args.name, args.folder, drives.find(args.drive), not args.manual, args.exclude)
    show(f"Created {job['name']!r}. Start it with: stowlock run {job['id']}")


def cmd_jobs(args):
    found = config.load()["jobs"]
    if args.json:
        print(json.dumps(found, indent=2))
        return
    if not found:
        print("No jobs yet. Run 'stowlock setup'.")
    volumes = drives.volumes() if found else ()
    for job in found:
        when = jobs.when(job["schedule"]) if job["type"] == "backup" else "live" if job["live"] else "only by hand"
        when += ", PAUSED" if job.get("paused") else ""
        why = jobs.away(job, volumes)
        show(f"{job['id']}  {job['type']:6}  {job['name']}  ({when}, on {job['drive_label']}, "
             f"last finished {job['last_ok'] or 'never'}{'; ' + why if why.startswith('made') else ''})")


def cmd_run(args):
    chosen = [jobs.get(args.job)] if args.job else config.load()["jobs"]
    if not chosen:
        raise jobs.JobError("there are no jobs yet. Run 'stowlock setup'")
    worst = 0
    for job in chosen:
        try:
            worst = max(worst, report(jobs.run(job["id"], args.confirm_deletes, progress), job["name"]))
        except ERRORS as error:
            if args.job:
                raise
            show(f"{job['name']}: {error}")
            worst = 1
    return worst


def cmd_remove(args):
    job = jobs.remove(args.job)
    show(f"Removed the job {job['name']!r}. Its files were not deleted.")


def cmd_restore(args):
    found = jobs.backup_sets()
    if not args.backup:
        for item in found:
            show(f"{item['name']}  (from {item['computer']}, on {item['drive']})")
            for run in item["runs"]:
                print(f"  {run}")
        if not found:
            print("No backups found on the connected drives.")
        return 0
    found = [i for i in found if args.backup in (i["name"], f"{i['computer']}/{i['name']}")]
    if args.drive:
        uuid = drives.find(args.drive).uuid
        found = [i for i in found if i["uuid"] == uuid]
    if len(found) != 1:
        raise jobs.JobError("no such backup on the connected drives" if not found else
                            "several backups have this name; add --drive, or write it as COMPUTER/NAME")
    item = found[0]
    version = args.version or item["runs"][-1]
    if version not in item["runs"]:
        raise jobs.JobError(f"there is no version {version}")
    if args.list:
        for path in item["store"].files(version):
            show(path)
        return 0
    if args.to is None and not args.in_place:
        raise jobs.JobError("choose --to FOLDER, or --in-place to restore to the original folders")
    return report(jobs.restore(item, version, args.only, args.to, progress), "Restored")


def cmd_import(args):
    source, volume = drives.find(args.source), drives.find(args.to)
    if args.auto is not None:
        jobs.set_auto_import(source, volume, args.auto)
        show(f"Automatic import from {source.label} is {'on' if args.auto else 'off'}.")
        if not args.auto:
            return 0
    return report(jobs.run_import(source, volume, progress), "Imported")


def cmd_history(args):
    for r in config.history(args.limit):
        text = r["error"] if not r["ok"] else r.get("note") or (
            f"{r['copied']} copied, " + (f"{r['moved']} renamed, " if r.get("moved") else "")
            + f"{r['removed']} removed, {len(r['problems'])} not handled")
        show(f"{r['time']}  {r['name']}: {text}")
        if args.details:
            for path, why in r.get("problems") or ():
                show(f"    {path}: {why}")
            for path in r.get("conflicts") or ():
                show(f"    {path}: both versions kept")


def cmd_service(args):
    if args.auto_open:
        with config.edit() as data:
            data["auto_open"] = args.auto_open == "on"
        print(f"Open when a locked drive is connected: {args.auto_open}")
    if args.keep_awake:
        with config.edit() as data:
            data["keep_awake"] = args.keep_awake == "on"
        print(f"Keep the computer awake while copying: {args.keep_awake}")
    if args.progress:
        with config.edit() as data:
            data["progress"] = args.progress == "on"
    if args.state != "status":
        daemon.service_switch(args.state == "on")
    print("Background service: " + daemon.service_state())
    if status.left():
        print("StowLock was closed. Background jobs start again when the drive is connected, or with: stowlock service on")


FINISHED = {  # what to say after each step that worked
    "unlock": ("The drive is unlocked", "It stays open until you unplug it."),
    "lock": ("The drive is locked", "It opens with the password or the recovery code."),
    "recover": ("Your new password is set", "The drive is unlocked. Your recovery code still works."),
    "recovery-code": ("The new recovery code works", "The old one no longer opens the drive."),
    "enable": ("The password is set", "The drive asks for it the next time it is connected. Unlock it with StowLock, "
                                      "not with Seagate's software."),
    "change": ("The password is changed", "Your recovery code still works."),
    "disable": ("The password is removed",)}


def describe(info, action="status"):
    """Lines that say how a drive's security stands, or what an action has just done."""
    if not info["supported"]:
        return ["This drive does not offer password security that StowLock can use."]
    if action in FINISHED:
        lines = list(FINISHED[action])
    else:
        # Once set up, an open drive reports the same whether or not it will ask again.
        lines = ["Password security: " + ("off" if not info["locking_enabled"] else "on" if info["locked"]
                                          else "on, unless you have removed the password"),
                 "Right now: " + ("locked" if info["locked"] else "unlocked")]
        if not info["tested"]:
            lines.append("Not yet tested on a real drive of this model.")
    if info.get("replug_hint"):
        lines.append("Your files appear in a few seconds.")
    return lines


def security_device(name):
    if name:
        return name
    found = [d for d in drives.external() if d.usb]
    if len(found) != 1:
        raise SecurityError("connect one USB drive, or name it, for example: --device /dev/sda")
    return found[0].path


def cmd_google(args, device):
    """Save, use or delete the locked recovery copy in the user's Google account."""
    if not google.available():
        raise SecurityError("Google recovery is not part of this version. Keep your recovery code on paper")
    serial = drives.serial_of(device)
    if args.action == "google-save":
        code = recovery.parse(read_password("Recovery code: "))
        psid = google.clean_psid(ask("PSID from the drive's label"))
        if google.clean_psid(ask("Type the PSID again")) != psid:
            raise SecurityError("the two PSIDs do not match")
        print("Sign in to Google in your browser to go on.")
        google.save(code, psid, serial)
        print("Saved. To use it you need this Google account and the PSID, so keep a copy of the PSID\n"
              "away from the drive. Keep the recovery code on paper too: removing StowLock from your\n"
              "Google account also deletes this copy.")
    elif args.action == "google-delete":
        print("Sign in to Google in your browser to go on.")
        print("Deleted." if google.forget(serial) else "There was no copy for this drive.")
    else:
        psid = google.clean_psid(ask("PSID from the drive's label"))
        print("Sign in to Google in your browser to go on.")
        code = google.fetch(psid, serial)
        info = security.request("recover", device, serial=serial, recovery_code=code, new_password=new_password())
        print("\n".join(describe(info, "recover")))


def cmd_security(args):
    device = security_device(args.device)
    extra = {"serial": drives.serial_of(device)}  # typing takes time, in which drives can be swapped
    if args.action in GOOGLE:
        return cmd_google(args, device)
    if args.action in security.CHANGES_SETTINGS:
        if args.other_brand:
            extra["other_brand"] = True
        else:
            security.refuse_other_brands(security.check_device(device))
        if args.action != "erase":
            show(security.UNTESTED)
            if ask("Type I HAVE A COPY to go on") != "I HAVE A COPY":
                raise SecurityError("stopped")
            extra["has_copy"] = True
    if args.action in ("unlock", "lock"):
        extra["password"] = read_password()
    elif args.action == "enable":
        print("Seagate and LaCie drives have a secure code (SID) on their label: 8 characters, the\n"
              "same as the start of the PSID. Capital and small letters matter.")
        extra["sid"] = read_password("Secure code (SID), or nothing if the label has none: ")
        extra["password"] = new_password()
        extra["recovery_code"] = new_recovery_code()
    elif args.action == "recovery-code":
        extra["password"] = read_password()
        extra["recovery_code"] = new_recovery_code()
    elif args.action == "recover":
        print("Use the recovery code you saved when the password was set.")
        extra["recovery_code"] = recovery.parse(read_password("Recovery code: "))
        extra["new_password"] = new_password()
    elif args.action == "erase":
        show(f"This ERASES EVERYTHING on {device} and removes its password. It cannot be undone.\n"
             "It needs the PSID, a long code printed on the drive's label.")
        extra["psid"] = ask("PSID")
        extra["confirm"] = ask("Type ERASE to destroy all files on the drive")
        if extra["confirm"] != "ERASE":
            raise SecurityError("stopped")
        extra["label"] = ask("Name for the empty drive, up to 11 letters", "StowLock")
    elif args.action == "change":
        extra["password"] = read_password("Current drive password: ")
        extra["new_password"] = new_password()
    elif args.action == "disable":
        extra["password"] = read_password()
    info = security.request(args.action, device, **extra)
    if args.json:
        print(json.dumps(info, indent=2))
    else:
        print("\n".join(describe(info, args.action)))
        if args.action == "erase":
            print("The drive is empty and ready for files, on both Ubuntu and Windows. To protect it, run:\n"
                  "stowlock security enable\n"
                  "Backup plans and synced folders from before no longer run. Remove them and make new ones.")


def cmd_gui(args):
    try:
        from .gui.app import main as gui
    except (ImportError, ValueError):
        text = ("the window needs Ubuntu 22.04 or newer with GTK 4 and libadwaita. Try: sudo apt "
                "install python3-gi gir1.2-gtk-4.0 gir1.2-adw-1. All commands work without it")
        daemon.notify("StowLock", text)
        raise jobs.JobError(text) from None
    return gui()


def parser():
    top = argparse.ArgumentParser(prog="stowlock", description="Backup, sync and password security for external drives.")
    top.add_argument("--version", action="version", version=f"StowLock {__version__}")
    subs = top.add_subparsers(dest="command", metavar="COMMAND")

    def add(name, run, text):
        sub = subs.add_parser(name, help=text, description=text)
        sub.set_defaults(run=run)
        return sub

    add("setup", cmd_setup, "first-time setup, step by step")
    s = add("profile", cmd_profile, "show or change your local profile")
    s.add_argument("--name")
    s.add_argument("--email", help="use an empty value to remove it")
    s = add("drives", cmd_drives, "list external drives")
    s.add_argument("--json", action="store_true")
    s = add("health", cmd_health, "check whether a drive is failing")
    s.add_argument("--device", help="such as /dev/sda; not needed with one USB drive")
    s.add_argument("--json", action="store_true")
    for name, run, text in (("mount", cmd_mount, "mount a drive"),
                            ("eject", cmd_eject, "unmount a drive so it is safe to unplug")):
        add(name, run, text).add_argument("drive", help="label, UUID or device")
    s = add("backup", cmd_backup, "create a scheduled backup with versions")
    s.add_argument("name")
    s.add_argument("folders", nargs="+")
    s.add_argument("--drive", required=True, help="label, UUID or device")
    s.add_argument("--every", choices=(*jobs.EVERY, "connect"), default="daily",
                   help="how often, while the drive is connected (default daily). connect means only at each connection")
    s.add_argument("--connect", action="store_true", help="also each time the drive is connected")
    s.add_argument("--at", default="18:00", metavar="HH:MM")
    s.add_argument("--day", choices=jobs.DAYS, default="monday", help="for weekly backups")
    s.add_argument("--keep", type=int, default=jobs.KEEP, help="versions to keep; 0 keeps all (default %(default)s)")
    s.add_argument("--exclude", action="append", default=[], metavar="PATTERN")
    s = add("sync", cmd_sync, "keep a folder the same on both sides")
    s.add_argument("name", nargs="?", default="My sync")
    s.add_argument("folder", nargs="?", default="~/Sync", help="default %(default)s")
    s.add_argument("--drive", required=True, help="label, UUID or device")
    s.add_argument("--manual", action="store_true", help="only sync when you run it")
    s.add_argument("--exclude", action="append", default=[], metavar="PATTERN")
    s = subs.add_parser("mirror")  # until 0.8.0, a sync with this name and folder
    s.add_argument("--drive", required=True)
    s.add_argument("--folder", default="~/Mirror")
    s.set_defaults(run=cmd_sync, name="Mirror", manual=False, exclude=[])
    add("jobs", cmd_jobs, "list jobs").add_argument("--json", action="store_true")
    s = add("run", cmd_run, "run one job, or all of them")
    s.add_argument("job", nargs="?")
    s.add_argument("--confirm-deletes", action="store_true",
                   help="allow a sync that would delete most files")
    add("pause", cmd_pause, "stop a job from running by itself").add_argument("job")
    add("resume", cmd_pause, "let a paused job run again").add_argument("job")
    s = add("edit", cmd_edit, "change a job")
    s.add_argument("job")
    s.add_argument("--name")
    s.add_argument("--folders", nargs="+", metavar="FOLDER", help="replaces the current folders")
    s.add_argument("--every", choices=(*jobs.EVERY, "connect"))
    plugged = s.add_mutually_exclusive_group()
    plugged.add_argument("--connect", action="store_true", default=None, help="also each time the drive is connected")
    plugged.add_argument("--no-connect", dest="connect", action="store_false")
    s.add_argument("--at", metavar="HH:MM")
    s.add_argument("--day", choices=jobs.DAYS)
    s.add_argument("--keep", type=int, help="versions to keep; 0 keeps all")
    live = s.add_mutually_exclusive_group()
    live.add_argument("--live", action="store_true", default=None, help="sync as files change")
    live.add_argument("--manual", dest="live", action="store_false", help="only sync when you run it")
    add("remove", cmd_remove, "forget a job but keep its files").add_argument("job")
    s = add("restore", cmd_restore, "list backups, or restore files from one")
    s.add_argument("backup", nargs="?")
    s.add_argument("--version", help="default: the newest")
    s.add_argument("--drive", help="when several drives hold a backup with this name")
    s.add_argument("--only", action="append", default=[], metavar="PATH", help="a file or folder from --list")
    where = s.add_mutually_exclusive_group()
    where.add_argument("--to", metavar="FOLDER")
    where.add_argument("--in-place", action="store_true", help="original folders; existing files are kept")
    s.add_argument("--list", action="store_true", help="show the files in a version")
    s = add("import", cmd_import, "copy files from a card or USB stick to a drive")
    s.add_argument("source")
    s.add_argument("--to", required=True, metavar="DRIVE")
    auto = s.add_mutually_exclusive_group()
    auto.add_argument("--auto", action="store_true", default=None,
                      help="also do this whenever the card is connected")
    auto.add_argument("--no-auto", dest="auto", action="store_false", help="stop doing that")
    s = add("security", cmd_security, "password security of self-encrypting drives")
    s.add_argument("action", choices=(*security.ACTIONS, *GOOGLE))
    s.add_argument("--device", help="such as /dev/sda; not needed with one USB drive")
    s.add_argument("--json", action="store_true")
    s.add_argument("--other-brand", action="store_true", help=argparse.SUPPRESS)
    s = add("history", cmd_history, "show what ran")
    s.add_argument("--limit", type=int, default=20)
    s.add_argument("--details", action="store_true", help="also list the files with problems")
    s = add("service", cmd_service, "background service")
    s.add_argument("--progress", choices=("on", "off"), help="show a progress window during backups")
    s.add_argument("--keep-awake", choices=("on", "off"),
                   help="stop the computer from sleeping while files are copied, unless on battery")
    s.add_argument("--auto-open", choices=("on", "off"),
                   help="open StowLock when a locked drive is connected")
    s.add_argument(
        "state", choices=("on", "off", "status"), nargs="?", default="status")
    add("daemon", lambda _: daemon.main(), "run the background service in this terminal")
    add("gui", cmd_gui, "open the window")
    return top


def main(argv=None):
    top = parser()
    args = top.parse_args(argv)
    if not args.command:
        top.print_help()
        return 0
    try:
        return args.run(args) or 0
    except ERRORS as error:
        show(f"stowlock: {fsops.tell(error)}", file=sys.stderr)
        return 1
    except (KeyboardInterrupt, EOFError):
        print("\nStopped.", file=sys.stderr)
        return 130


if __name__ == "__main__":
    sys.exit(main())
