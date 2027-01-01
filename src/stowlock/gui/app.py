"""The StowLock window (GTK 4 and libadwaita)."""
import os
import sys
import threading
from datetime import datetime, timezone

import gi

gi.require_version("Gtk", "4.0")
gi.require_version("Adw", "1")
from gi.repository import Adw, Gio, GLib, Gtk  # noqa: E402

from .. import config, daemon, drives, fsops, google, health, jobs, prepare, security, sync  # noqa: E402
from ..backup import STAMP  # noqa: E402
from ..cli import FINISHED, describe, size  # noqa: E402
from ..opal import recovery  # noqa: E402
from ..opal.drive import SecurityError, sid_bytes  # noqa: E402
from ..popup import result_text, throttled  # noqa: E402
from ..system import WINDOWS  # noqa: E402
from .progress import ProgressWindow  # noqa: E402
from .widgets import (  # noqa: E402
    SWITCH, THEMES, EntryRow, Glide, Loader, NumberRow, SwitchRow, animate_windows, apply_theme, ask, busy, button,
    choose_folder, clean, loading, logo, moving, row)

APP_ID = "io.github.agnibha11.StowLock"


def when(stamp):
    moment = datetime.strptime(stamp, STAMP).replace(tzinfo=timezone.utc).astimezone()
    return moment.strftime("%d %b %Y, %H:%M:%S")


def said(error):
    """An error as a sentence of its own."""
    text = fsops.tell(error) or type(error).__name__
    return text[0].upper() + text[1:]


def background(work, done):
    """Run work() in a thread, then done(result, error) in the window."""
    def target():
        try:
            outcome = (work(), None)
        except Exception as error:
            outcome = (None, error)
        GLib.idle_add(lambda: done(*outcome) and False)
    threading.Thread(target=target, daemon=True).start()


def later(milliseconds, run):
    """After a transition: run once, a moment later than it ends."""
    GLib.timeout_add(milliseconds + 60, lambda: run() and False)


def view(widget):
    """The part of a page that scrolls."""
    while widget and not isinstance(widget, Gtk.ScrolledWindow):
        widget = widget.get_first_child()
    return widget


def scrolled(widget):
    """The scroll position inside a page."""
    found = view(widget)
    return found.get_vadjustment() if found else None


class Page(Gtk.Box):
    """A page with a header, a back button and grouped rows."""

    def __init__(self, window, title):
        super().__init__(orientation=Gtk.Orientation.VERTICAL)
        self.window, self.body = window, None
        header = Adw.HeaderBar(title_widget=Adw.WindowTitle(title=title), css_classes=["flat"])
        if window.pages:
            header.pack_start(button(icon="go-previous-symbolic", tip="Back", run=window.pop))
        else:
            header.pack_start(logo(24))
        self.append(header)
        self.holder = Gtk.Stack(transition_type=Gtk.StackTransitionType.CROSSFADE, transition_duration=180)
        self.append(self.holder)
        self.fill()

    def fill(self):
        """Build the rows, or build them again in place of the old ones."""
        old, self.body = self.body, Adw.PreferencesPage(vexpand=True)
        self.holder.add_child(self.body)
        if WINDOWS and view(self.body):
            Glide(view(self.body))
        self.build()
        self.holder.set_visible_child(self.body)
        if old:
            self._scroll_like(old)
            later(self.holder.get_transition_duration(), lambda: self.holder.remove(old))

    def _scroll_like(self, old):
        before, after = (scrolled(b) for b in (old, self.body))
        place = before.get_value() if before and after else 0
        if place:
            def settle(adjustment):
                if adjustment.get_upper() - adjustment.get_page_size() >= place:
                    adjustment.disconnect(watch)
                    GLib.idle_add(lambda: adjustment.set_value(place))
            watch = after.connect("changed", settle)

    def group(self, title="", text=""):
        # Both are read as markup, and some hold names from a drive.
        item = Adw.PreferencesGroup(title=GLib.markup_escape_text(title), description=GLib.markup_escape_text(text))
        self.body.add(item)
        return item

    def build(self):
        raise NotImplementedError

    def drives_changed(self):
        """Called while the page is open, when a drive came, went or was unlocked."""


class FolderPicker(Adw.PreferencesGroup):
    def __init__(self, window, title, many, chosen=()):
        super().__init__(title=title)
        self.window, self.many, self.rows = window, many, {}
        self.set_header_suffix(button("Add folder" if many else "Choose", run=self._ask))
        for path in chosen:
            self._add(path)

    @property
    def paths(self):
        return list(self.rows)

    def _ask(self):
        choose_folder(self.window, "Choose a folder", self._add)

    def _add(self, path):
        if path in self.rows:
            return
        if not self.many:
            for old in list(self.rows):
                self.remove(self.rows.pop(old))
        item = row(os.path.basename(path) or path, path, "folder-symbolic")
        item.add_suffix(button(icon="list-remove-symbolic", tip=f"Remove {clean(path)}", style="flat",
                               run=lambda: self.remove(self.rows.pop(path))))
        self.rows[path] = item
        self.add(item)


class DriveChoice(Adw.ComboRow):
    def __init__(self, volumes, title="Drive"):
        names = [clean(f"{v.label} ({size(v.free)} free)") for v in volumes]
        super().__init__(title=title, model=Gtk.StringList.new(names))
        self.volumes = volumes

    @property
    def volume(self):
        chosen = self.get_selected()
        return self.volumes[chosen] if chosen < len(self.volumes) else None


class ScheduleRows:
    """Shared by the setup guide and the new-backup page."""

    def __init__(self, group, plan=None):
        plan = plan or jobs.schedule("connect")
        self.every = Adw.ComboRow(title="When", model=Gtk.StringList.new(
            [jobs.EVERY_TEXT.get(e, e).capitalize() for e in jobs.EVERY]))
        self.every.set_selected(jobs.EVERY.index(plan["every"]))
        self.at = EntryRow(title="Time (24-hour, such as 18:00)", text=plan["at"])
        self.day = Adw.ComboRow(title="Day", model=Gtk.StringList.new(
            [d.capitalize() for d in jobs.DAYS]))
        self.day.set_selected(jobs.DAYS.index(plan["day"]))
        for item in (self.every, self.at, self.day):
            group.add(item)
        self.every.connect("notify::selected", lambda *_: self._show())
        self._show()

    def _show(self):
        every = jobs.EVERY[self.every.get_selected()]
        self.at.set_visible(every in ("daily", "weekly", "monthly"))
        self.day.set_visible(every == "weekly")

    def plan(self):
        return jobs.schedule(jobs.EVERY[self.every.get_selected()], self.at.get_text().strip(),
                             jobs.DAYS[self.day.get_selected()])


def usual_folders():
    kinds = (GLib.UserDirectory.DIRECTORY_DOCUMENTS, GLib.UserDirectory.DIRECTORY_PICTURES,
             GLib.UserDirectory.DIRECTORY_DESKTOP)
    home = os.path.expanduser("~")
    return [p for p in map(GLib.get_user_special_dir, kinds) if p and p != home and os.path.isdir(p)]


class HomePage(Page):
    def __init__(self, window):
        super().__init__(window, "StowLock")

    def build(self):
        window, data = self.window, config.load()
        if window.problem:
            self.group().add(row("Drives could not be listed", window.problem, "dialog-warning-symbolic"))
        group = self.group("Drives")
        for drive in window.drives:
            for volume in drive.volumes:
                text = (f"{size(volume.free)} free of {size(volume.size)}" if volume.mount
                        else "Connected but not mounted")
                problem = drives.condition(volume)
                text = f"{problem.capitalize()} · {text}" if problem else text
                item = row(volume.label, f"{drive.name} · {text}", "drive-harddisk-usb-symbolic")
                if drive.usb and volume is drive.volumes[0]:
                    item.add_suffix(button("Health", run=lambda d=drive: window.health(d)))
                if volume.mount:
                    item.add_suffix(button(icon="media-eject-symbolic", style="flat",
                                           tip=f"Eject {clean(volume.label)}",
                                           run=lambda d=drive: window.eject(d)))
                else:
                    item.add_suffix(button("Mount", run=lambda v=volume: window.mount(v)))
                group.add(item)
            if not drive.volumes:
                item = row(drive.name, "No readable files. The drive may be locked",
                           "drive-harddisk-usb-symbolic")
                item.add_suffix(button("Unlock", run=lambda: window.open(SecurityPage)))
                group.add(item)
        if not window.drives:
            group.add(row("No external drive connected", "Plug one in and it appears here",
                          "drive-harddisk-usb-symbolic"))

        group = self.group("Activities")
        for title, text, icon, page in (
                ("Backup plan", "Choose folders to back up when the drive is connected", "document-save-symbolic", NewBackupPage),
                ("Restore", "Get files back from a backup", "document-revert-symbolic", RestorePage),
                ("Mirror", "One folder kept the same on both sides", "view-dual-symbolic", MirrorPage),
                ("Sync", "Keep folders of your choice the same", "view-refresh-symbolic", NewSyncPage),
                ("Import", "Copy from a card or USB stick", "media-flash-symbolic", ImportPage),
                ("Security", "Password for self-encrypting drives", "system-lock-screen-symbolic", SecurityPage)):
            item = row(title, text, icon)
            item.set_activatable(True)
            item.add_suffix(Gtk.Image(icon_name="go-next-symbolic"))
            item.connect("activated", lambda _, p=page: window.open(p))
            group.add(item)

        group = self.group("Your jobs")
        for job in data["jobs"]:
            group.add(self.job_row(job))
        if not data["jobs"]:
            group.add(row("Nothing set up yet", "Choose Backup, Mirror or Sync above"))

        group = self.group("This computer")
        profile = data["profile"] or {"name": "No profile", "email": ""}
        item = row(profile["name"], profile["email"] or "Local profile", "avatar-default-symbolic")
        item.add_suffix(button("Set up", run=window.setup))
        group.add(item)
        switch = SwitchRow(title="Run jobs in the background",
                               subtitle="Needed for backup plans and live syncing",
                               active=window.service == "active")
        switch.on_change(window.switch_service)
        group.add(switch)
        bar = SwitchRow(title="Show backup progress", subtitle="A small window during background backups",
                        active=data["progress"])
        bar.on_change(window.switch_progress)
        group.add(bar)
        awake = SwitchRow(title="Keep the computer awake while copying",
                          subtitle="Except when running on battery", active=data["keep_awake"])
        awake.on_change(window.switch_keep_awake)
        group.add(awake)
        opener = SwitchRow(title="Open when a protected drive is connected",
                           subtitle="For drives with a password. Needs background jobs turned on",
                           active=data["auto_open"])
        opener.on_change(window.switch_auto_open)
        group.add(opener)
        theme = Adw.ComboRow(title="Theme", model=Gtk.StringList.new([t[0] for t in THEMES.values()]))
        theme.set_selected(list(THEMES).index(data["theme"]) if data["theme"] in THEMES else 0)
        theme.connect("notify::selected", lambda r, _: window.switch_theme(list(THEMES)[r.get_selected()]))
        group.add(theme)
        for record in config.history(5):
            text = record["error"] if not record["ok"] else (
                f"{record['copied']} copied, {record['removed']} archived"
                + (f", {len(record['problems'])} not handled" if record["problems"] else ""))
            item = row(record["name"], f"{record['time'].replace('T', ' ')} · {text}",
                       "object-select-symbolic" if record["ok"] and not record["problems"]
                       else "dialog-warning-symbolic")
            if record.get("problems"):
                item.add_suffix(button("Details", run=lambda r=record: window.tell(
                    "Not handled", "\n".join(f"{p}: {why}" for p, why in r["problems"][:30]))))
            group.add(item)

    def job_row(self, job):
        window = self.window
        every = job["schedule"]["every"] if job["type"] == "backup" else ""
        kind = (f"Backup, {jobs.EVERY_TEXT.get(every, every)}" if job["type"] == "backup"
                else "Live sync" if job["live"] else "Manual sync")
        text = f"{kind} · {job['drive_label']}"
        if job["id"] in window.running:
            text += " · working"
        elif job.get("paused"):
            text += " · paused"
        elif not any(v.uuid == job["drive"] and v.mount for v in window.volumes()):
            text += " · " + jobs.away(job, window.volumes())
        else:
            text += " · last run " + (job["last_ok"] or "never").replace("T", " ")
        item = row(job["name"], text)
        if job["id"] in window.running:
            item.add_suffix(Gtk.Spinner(spinning=True))
        else:
            item.add_suffix(button("Run now", run=lambda: window.run_job(job)))
            live = job["type"] == "backup" and every != "manual" or job.get("live")
            if live or job.get("paused"):
                word = "Resume" if job.get("paused") else "Pause"
                item.add_suffix(button(
                    icon="media-playback-start-symbolic" if job.get("paused") else "media-playback-pause-symbolic",
                    tip=f"{word} {clean(job['name'])}", style="flat", run=lambda: window.pause_job(job)))
            item.add_suffix(button(icon="document-edit-symbolic", tip=f"Edit {clean(job['name'])}", style="flat",
                                   run=lambda: window.push(EditPage(window, job))))
        item.add_suffix(button(icon="user-trash-symbolic", tip=f"Remove {clean(job['name'])}",
                               style="flat", run=lambda: window.remove_job(job)))
        return item


class FormPage(Page):
    """A page that creates something on a chosen drive."""
    heading, action = "", "Create"

    def __init__(self, window):
        super().__init__(window, self.heading)

    def build(self):
        mounted = [v for v in self.window.volumes() if v.mount]
        if not mounted:
            self.group().add(row("Connect and mount a drive first", "Then come back to this page"))
            return
        self.drive = DriveChoice(mounted)
        self.form()
        group = self.group()
        group.add(button(self.action, style="suggested-action", run=self._submit))

    def _submit(self):
        try:
            message = self.submit()
        except (jobs.JobError, drives.DriveError, OSError, ValueError) as error:
            self.window.tell("Please check", said(error))
            return
        self.window.back(message)


class NewBackupPage(FormPage):
    heading, action = "New backup plan", "Create and start"

    def form(self):
        group = self.group(text="Older versions of changed and deleted files are kept on the drive.")
        self.name = EntryRow(title="Name", text="My backup")
        self.keep = NumberRow("Versions to keep", "0 keeps every version", 30, 1000)
        group.add(self.name)
        group.add(self.drive)
        self.times = ScheduleRows(group)
        group.add(self.keep)
        self.folders = FolderPicker(self.window, "Folders", True, usual_folders())
        self.body.add(self.folders)

    def submit(self):
        job = jobs.add_backup(self.name.get_text(), self.folders.paths, self.drive.volume,
                              self.times.plan(), int(self.keep.get_value()))
        self.window.run_job(job)
        if job["schedule"]["every"] != "manual":
            self.window.switch_service(True)  # plans cannot start by themselves without it
        return f"{job['name']} created"


class EditPage(Page):
    """Change a backup plan, mirror or sync."""

    def __init__(self, window, job):
        self.job = job
        super().__init__(window, "Edit")

    def build(self):
        job, backup = self.job, self.job["type"] == "backup"
        group = self.group(text="Folders you take out are kept on the drive as an older version." if backup else
                           "A new folder is merged with the one on the drive. Nothing is deleted, and the old "
                           "folder stays on this computer.")
        self.name = EntryRow(title="Name", text=job["name"])
        group.add(self.name)
        if backup:
            self.times = ScheduleRows(group, job["schedule"])
            self.keep = NumberRow("Versions to keep", "0 keeps every version", job["keep"], 1000)
            group.add(self.keep)
        else:
            self.live = SwitchRow(title="Sync as files change", active=job["live"])
            group.add(self.live)
        self.folders = FolderPicker(self.window, "Folders" if backup else "Folder on this computer", backup,
                                    job["sources"] if backup else [job["path"]])
        self.body.add(self.folders)
        self.group().add(button("Save", style="suggested-action", run=self.save))

    def save(self):
        changes = {"name": self.name.get_text()}
        try:
            if self.job["type"] == "backup":
                changes.update(sources=self.folders.paths, schedule=self.times.plan(), keep=int(self.keep.get_value()))
            elif self.folders.paths:
                changes.update(path=self.folders.paths[0], live=self.live.get_active())
            else:
                raise jobs.JobError("choose a folder on this computer")
            job = jobs.update(self.job["id"], **changes)
        except (jobs.JobError, drives.DriveError, OSError, ValueError) as error:
            self.window.tell("Please check", said(error))
            return
        self.window.back(f"{job['name']} saved")


class MirrorPage(FormPage):
    heading = "Mirror"

    def form(self):
        group = self.group(text="Files you add, change or delete in the Mirror folder change on the "
                                "other side too. Deleted files are kept in the Archive folder on the drive.")
        group.add(self.drive)
        self.folder = EntryRow(title="Folder on this computer", text=os.path.normpath(os.path.expanduser("~/Mirror")))
        group.add(self.folder)

    def submit(self):
        job = jobs.add_mirror(self.drive.volume, self.folder.get_text().strip())
        self.window.run_job(job)
        return "Mirror folder created"


class NewSyncPage(FormPage):
    heading = "New sync"

    def form(self):
        group = self.group(text="Deleted and replaced files are kept in the Archive folder on the drive.")
        self.name = EntryRow(title="Name", text="My sync")
        self.live = SwitchRow(title="Sync as files change", active=True)
        for item in (self.name, self.drive, self.live):
            group.add(item)
        self.folder = FolderPicker(self.window, "Folder on this computer", False)
        self.body.add(self.folder)

    def submit(self):
        if not self.folder.paths:
            raise jobs.JobError("choose a folder on this computer")
        job = jobs.add_sync(self.name.get_text(), self.folder.paths[0], self.drive.volume,
                            self.live.get_active())
        self.window.run_job(job)
        return f"{job['name']} created"


class ImportPage(FormPage):
    heading, action = "Import", "Import"

    def form(self):
        mounted = self.drive.volumes
        group = self.group(text="The card is never changed, and files imported before are skipped.")
        self.source = DriveChoice(mounted, "From")
        self.drive.set_title("To")
        if len(mounted) > 1:
            self.drive.set_selected(1)
        self.auto = SwitchRow(title="Always import from this card when it is connected")
        for item in (self.source, self.drive, self.auto):
            group.add(item)

    def submit(self):
        source, drive = self.source.volume, self.drive.volume
        if source.uuid == drive.uuid:
            raise jobs.JobError("choose two different drives")
        jobs.set_auto_import(source, drive, self.auto.get_active())
        self.window.work("import", "Import", lambda: jobs.run_import(source, drive))
        return "Import started"


class RestorePage(Page):
    def __init__(self, window):
        super().__init__(window, "Restore")

    def build(self):
        group = self.group(text="Backups on the connected drives")
        waiting = loading("Looking for backups")
        group.add(waiting)

        def done(found, error):
            group.remove(waiting)
            if error or not found:
                group.add(row("No backups found", said(error) if error else
                              "Connect the drive that holds your backup"))
                return
            for item in found:
                line = row(item["name"], f"From {item['computer']}, on {item['drive']} · "
                                         f"{len(item['runs'])} versions")
                line.set_activatable(True)
                line.add_suffix(Gtk.Image(icon_name="go-next-symbolic"))
                line.connect("activated", lambda _, i=item: self.window.push(
                    RestoreVersionPage(self.window, i)))
                group.add(line)
        background(jobs.backup_sets, done)


class RestoreVersionPage(Page):
    def __init__(self, window, item):
        self.item, self.runs = item, item["runs"][::-1]
        super().__init__(window, clean(item["name"]))

    def build(self):
        group = self.group()
        self.version = Adw.ComboRow(title="Version", model=Gtk.StringList.new([when(r) for r in self.runs]))
        self.search = EntryRow(title="Find a file or folder")
        group.add(self.version)
        group.add(self.search)
        self.files = self.group("Files", "Tick what you need, or nothing to restore everything.")
        self.rows, self.ticked, self.names = [], set(), []
        self.version.connect("notify::selected", lambda *_: self.load())
        self.search.on_change(self.show_files)
        group = self.group()
        box = Gtk.Box(spacing=12, halign=Gtk.Align.CENTER)
        box.append(button("Restore to a folder", style="suggested-action", run=self.ask_folder))
        self.original = button("Restore to original place", run=self.in_place)
        self.original.set_sensitive(self.item["computer"] == config.load()["computer"])
        box.append(self.original)
        group.add(box)
        self.load()

    @property
    def run_name(self):
        return self.runs[self.version.get_selected()]

    def load(self):
        wanted = self.run_name
        if not self.rows:
            self.rows = [loading("Reading the list of files")]
            self.files.add(self.rows[0])

        def done(data, error):
            if wanted != self.run_name:
                return
            self.ticked = set()
            self.names = data or []
            self.files.set_description(GLib.markup_escape_text(clean(said(error))) if error else
                                       f"{len(self.names)} files. Tick what you need, or nothing "
                                       "to restore everything.")
            self.show_files()
        background(lambda: self.item["store"].files(wanted), done)

    def show_files(self):
        for old in self.rows:
            self.files.remove(old)
        text = self.search.get_text().casefold()
        found = [n for n in self.names if text in n.casefold()]
        found.sort(key=lambda n: n not in self.ticked)
        self.rows = []
        for name in found[:100]:
            line = row(os.path.basename(name), os.path.dirname(name))
            tick = Gtk.CheckButton(active=name in self.ticked, valign=Gtk.Align.CENTER)
            tick.connect("toggled", lambda t, n=name: (self.ticked.add if t.get_active()
                                                       else self.ticked.discard)(n))
            line.add_prefix(tick)
            line.set_activatable_widget(tick)
            self.rows.append(line)
        if len(found) > 100:
            self.rows.append(row(f"{len(found) - 100} more", "Type above to narrow the list"))
        for line in self.rows:
            self.files.add(line)

    def ask_folder(self):
        choose_folder(self.window, "Restore into", self.start)

    def in_place(self):
        self.window.confirm("Restore to the original place?",
                            "Files there that differ are kept and renamed.", "Restore",
                            lambda: self.start(None))

    def start(self, target):
        item, run, only = self.item, self.run_name, sorted(self.ticked)
        self.window.work("restore", "Restore", lambda: jobs.restore(item, run, only, target))
        self.window.back("Restore started")


class SecurityPage(Page):
    def __init__(self, window):
        super().__init__(window, "Security")

    def connected(self):
        return [(d.path, d.serial, d.name) for d in self.window.drives if d.usb]

    def drives_changed(self):
        if self.connected() != self.shown:
            self.fill()

    def build(self):
        found = [d for d in self.window.drives if d.usb]
        self.shown = self.connected()
        group = self.group(text="For drives that encrypt themselves, such as One Touch with Password. "
                                "Checking a drive only reads from it.")
        if not found:
            group.add(row("No USB drive connected"))
        for drive in found:
            item = row(drive.name, drive.path.replace("\\\\.\\PhysicalDrive", "Disk "), "drive-harddisk-usb-symbolic")
            item.add_suffix(button("Check", run=lambda d=drive: self.ask("status", d)))
            item.add_suffix(button("Unlock", style="suggested-action",
                                   run=lambda d=drive: self.password("Unlock", d, "unlock")))
            group.add(item)
        if found:
            group = self.group("Forgot the password?", "The recovery code you saved when the password was set opens "
                               "the drive. Without the password or the code, nobody can get the files back.")
            for drive in found:
                item = row(drive.name, "Choose a new password", "dialog-password-symbolic")
                item.add_suffix(button("Use recovery code", run=lambda d=drive: self.recover(d)))
                group.add(item)
        if found and google.available():
            group = self.group("Google recovery", "Keeps your recovery code in your own Google account, locked with "
                               "the PSID from the drive's label. You need both to use it.")
            for drive in found:
                item = row(drive.name, "Sign-in opens in your browser", "dialog-password-symbolic")
                item.add_suffix(button("Save", run=lambda d=drive: self.google_save(d)))
                item.add_suffix(button("Forgot password?", run=lambda d=drive: self.google_recover(d)))
                item.add_suffix(button(icon="user-trash-symbolic", tip=f"Delete the copy for {clean(drive.name)}",
                                       style="flat", run=lambda d=drive: self.google_delete(d)))
                group.add(item)
        for drive in found:
            group = self.group(f"Password of {clean(drive.name)}", "Your files stay when you set, change or remove it.")
            if not security.supported(drive.name):
                group.add(row("This drive cannot have a password", "It is not on the list of drives that encrypt "
                              "themselves. Backup, restore, Mirror, sync, import and everything else work on it"))
                continue
            for title, text, label, run in (
                    ("Set a password", "The drive asks for it each time it is connected", "Set", self.set_password),
                    ("Change the password", "You need the current one", "Change", self.change_password),
                    ("New recovery code", "Replaces the code you have now", "Create", self.new_code),
                    ("Remove the password", "Anyone can then open the drive", "Remove", self.remove_password)):
                item = row(title, text)
                item.add_suffix(button(label, run=lambda r=run, d=drive: r(d)))
                group.add(item)
            group = self.group("Coming from Seagate Toolkit?", "A password made in Toolkit works only in Toolkit, even "
                               "after it was turned off there. Reset the drive once to use StowLock's instead. Drives "
                               "that never had a Toolkit password do not need this.")
            item = row("Switch to StowLock", "Erases the drive, so copy your files first")
            item.add_suffix(button("Start", run=lambda d=drive: self.window.push(SwitchPage(self.window, d, self))))
            group.add(item)

    def password(self, title, drive, action):
        entry = Gtk.PasswordEntry(show_peek_icon=True, activates_default=True)
        entry.update_property([Gtk.AccessibleProperty.LABEL], ["Drive password"])

        def go():
            secret = entry.get_text()
            entry.set_text("")
            if secret:
                self.ask(action, drive, password=secret)
        ask(self.window, f"{title} {drive.name}", "A drive accepts only a few wrong passwords "
            "before it must be unplugged.", title, go, extra=entry)

    def form(self, title, text, action, names, go, code="", copy=False):
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=6)
        if code:
            box.append(Gtk.Label(label=code, selectable=True, css_classes=["heading", "monospace"]))
        fields = []
        for name in names:
            field = Gtk.PasswordEntry(show_peek_icon=True, activates_default=True, placeholder_text=name)
            field.update_property([Gtk.AccessibleProperty.LABEL], [name])
            box.append(field)
            fields.append(field)
        tick = Gtk.CheckButton(label="I have a copy of my files somewhere else")
        if copy:
            box.append(tick)

        def send():
            typed = [f.get_text() for f in fields]
            for field in fields:
                field.set_text("")
            try:
                if copy and not tick.get_active():
                    raise ValueError("copy your files somewhere else first, then tick the box. Nothing was changed")
                go(*typed)
            except (ValueError, SecurityError, google.GoogleError) as error:
                self.window.tell("Please check", said(error))
        ask(self.window, title, text, action, send, extra=box)

    def recover(self, drive):
        def go(code, new, again):
            code = recovery.parse(code)
            security.check_new(new, again)
            self.ask("recover", drive, recovery_code=code, new_password=new)
        self.form(f"Recover {drive.name}", "This unlocks the drive and replaces the forgotten password. Your files "
                  "stay.", "Recover", ("Recovery code", "New password", "Repeat the new password"), go)

    def set_password(self, drive):
        def go(sid, new, again):
            security.check_new(new, again)
            if sid:
                sid_bytes(sid)
            self.show_code(drive, lambda code: self.change("enable", drive, sid=sid, password=new,
                                                           recovery_code=code))
        self.form(f"Set a password for {drive.name}", security.UNTESTED + "\n\nSeagate and LaCie drives have a secure "
                  "code (SID) on the label: 8 characters, the same as the start of the PSID.", "Next",
                  ("Secure code (SID), if the label has one", "New password", "Repeat the new password"), go, copy=True)

    def change_password(self, drive):
        def go(old, new, again):
            security.check_new(new, again)
            self.change("change", drive, password=old, new_password=new)
        self.form(f"Change the password of {drive.name}", security.UNTESTED, "Change",
                  ("Current password", "New password", "Repeat the new password"), go, copy=True)

    def new_code(self, drive):
        self.form(f"New recovery code for {drive.name}", security.UNTESTED, "Next", ("Current password",),
                  lambda old: self.show_code(drive, lambda code: self.change(
                      "recovery-code", drive, password=old, recovery_code=code)), copy=True)

    def remove_password(self, drive):
        self.form(f"Remove the password of {drive.name}", security.UNTESTED, "Remove", ("Current password",),
                  lambda old: self.change("disable", drive, password=old), copy=True)

    def show_code(self, drive, go):
        """Show a code and make sure it was saved, before the drive is touched."""
        code = recovery.new()

        def check(typed):
            if typed.strip().upper() != code[-5:]:
                raise ValueError("that does not match the code. Nothing was changed")
            go(code)
        self.form("Save your recovery code", "If you forget the password, this code opens the drive. Write it down and "
                  "keep it away from the drive. It is shown only now. Without the password or this code, your files "
                  "are gone for good.", "I saved it", ("Last five characters of the code",), check, code=code)

    def change(self, action, drive, **extra):
        self.ask(action, drive, has_copy=True, **extra)

    def google_save(self, drive):
        def go(code, psid, again):
            code, psid = recovery.parse(code), google.clean_psid(psid)
            if google.clean_psid(again) != psid:
                raise ValueError("the two PSIDs differ")
            self.window.toast("Sign in to Google in your browser")
            background(lambda: google.save(code, psid, drive.serial), lambda _, error: self.window.tell(
                "That did not work" if error else "Saved to your Google account",
                said(error) if error else "To use it you need this account and the PSID, so keep a copy of the PSID "
                "away from the drive. Keep the recovery code on paper too: removing StowLock from your Google "
                "account also deletes this copy."))
        self.form(f"Save recovery for {drive.name}", "The code is locked with the PSID before it leaves this computer.",
                  "Sign in to Google", ("Recovery code", "PSID from the label", "Repeat the PSID"), go)

    def google_recover(self, drive):
        def go(psid, new, again):
            psid = google.clean_psid(psid)
            security.check_new(new, again)
            self.window.toast("Sign in to Google in your browser")
            background(lambda: google.fetch(psid, drive.serial), lambda code, error: self.window.tell(
                "That did not work", said(error)) if error else self.ask(
                    "recover", drive, recovery_code=code, new_password=new))
        self.form(f"Recover {drive.name}", "This unlocks the drive and replaces the forgotten password. Your files "
                  "stay.", "Sign in to Google", ("PSID from the label", "New password", "Repeat the new password"), go)

    def google_delete(self, drive):
        def go():
            self.window.toast("Sign in to Google in your browser")
            background(lambda: google.forget(drive.serial), lambda found, error: self.window.tell(
                "That did not work" if error else "The copy is deleted" if found else "There was no copy for this drive",
                said(error) if error else "The recovery code itself still opens the drive, so keep it."))
        self.window.confirm("Delete the copy in your Google account?", "After this, only the recovery code you wrote "
                            "down helps if you forget the password.", "Delete", go)

    def ask(self, action, drive, **extra):
        def done(info, error):
            text = describe(info, action) if info else [said(error)]
            self.window.tell(text.pop(0) if info and action in FINISHED else
                             "Drive security" if info else "That did not work", "\n".join(text))
            self.window.refresh()
        self.window.wait("Reading from the drive" if action == "status" else "Working. Do not unplug the drive",
                         lambda: security.request(action, drive.path, serial=drive.serial, **extra), done)


class SwitchPage(Page):
    """From Seagate Toolkit to StowLock: copy the files, reset the drive once, set a password."""

    def __init__(self, window, drive, security_page):
        self.drive, self.security, self.ready = drive, security_page, False
        super().__init__(window, "Switch to StowLock")

    def on_it(self):
        """What is known about the files on the drive right now. Erasing must never rest on an old look."""
        now = next((d for d in self.window.drives if (d.path, d.serial) == (self.drive.path, self.drive.serial)), None)
        if not now:
            return "The drive is not connected now"
        used = sum(v.size - v.free for v in now.volumes if v.mount and v.free is not None)
        if used:
            return f"{size(used)} is on the drive now"
        return "The drive shows no files now" if any(v.mount for v in now.volumes) else (
            "StowLock cannot see now whether files are on the drive")

    def drives_changed(self):
        if not self.ready:
            self.copied.set_subtitle(self.on_it())

    def build(self):
        if self.ready:
            group = self.group("3. Set your new password", "The drive is empty and ready for files. It works on both "
                               "Ubuntu and Windows.")
            item = row(self.drive.name, "You also get a recovery code", "object-select-symbolic")
            item.add_suffix(button("Set a password", style="suggested-action", run=self.set_password))
            group.add(item)
            group = self.group("4. Copy your files back", "Then make a new backup plan on the first page. Plans "
                               "and synced folders from before the reset no longer run, so delete them there.")
            group.add(button("Done", run=lambda: self.window.back("You are all set")))
            return
        group = self.group("1. Copy your files off the drive", "Resetting erases everything on it. "
                           "If it is locked, unlock it with Toolkit first.")
        self.copied = SwitchRow(title="I have a copy of everything I need", subtitle=self.on_it())
        group.add(self.copied)
        group = self.group("2. Reset the drive once", "The PSID is the code of 32 letters and numbers on the drive's "
                           "label. It proves that the drive is in your hands.")
        self.psid = EntryRow(title="PSID")
        name = next((v.label for v in self.drive.volumes), "") or "StowLock"
        self.label = EntryRow(title="Name for the empty drive", text="".join(
            c for c in name if c.isascii() and (c.isalnum() or c in " _-"))[:11].strip() or "StowLock")
        group.add(self.psid)
        group.add(self.label)
        self.group().add(button("Reset the drive", style="destructive-action", run=self.check))

    def check(self):
        psid, label = self.psid.get_text(), self.label.get_text().strip()
        try:
            if not self.copied.get_active():
                raise ValueError("copy your files first, then turn on the switch. Nothing was changed")
            google.clean_psid(psid)
            prepare.check(label)
        except (ValueError, drives.DriveError, google.GoogleError) as error:
            self.window.tell("Please check", said(error))
            return
        entry = Gtk.Entry(activates_default=True, placeholder_text="ERASE")
        entry.update_property([Gtk.AccessibleProperty.LABEL], ["Type ERASE"])
        ask(self.window, f"Erase {self.drive.name}?", f"{self.on_it()}. Every file on it is destroyed and cannot be "
            "brought back. Type ERASE to go on.", "Erase everything", lambda: self.reset(psid, label, entry.get_text().strip()),
            danger=True, extra=entry)

    def reset(self, psid, label, word):
        def done(_, error):
            self.window.refresh()
            if error:
                self.window.tell("That did not work", said(error))
                return
            self.ready = True
            self.fill()
        if word != "ERASE":
            self.window.toast("Nothing was erased")
            return
        self.window.wait("Resetting the drive. Do not unplug it", lambda: security.request(
            "erase", self.drive.path, serial=self.drive.serial, psid=psid, label=label, confirm=word), done)

    def set_password(self):
        self.window.pop()
        self.security.set_password(self.drive)


class SetupPage(Page):
    """First-time setup on a single page."""

    def __init__(self, window):
        super().__init__(window, "Welcome to StowLock")

    def build(self):
        self.group().add(logo(96))
        known = GLib.get_real_name()
        mounted = [v for v in self.window.volumes() if v.mount]
        mine = config.load()["profile"]
        card = None if mine else next(filter(None, (config.read_card(v.mount) for v in mounted)), None)
        old = mine or card or {"name": "" if known == "Unknown" else known, "email": ""}
        if card:
            group = self.group(f"Welcome back, {clean(card['name'])}", "Your drive is already set up on "
                               f"{clean(' and '.join(card['computers']))}. This system gets its own backup plan, and "
                               "its backups are kept apart on the drive. Your drive password is the same on both.")
        group = self.group("About you", "Kept on this computer and on the drives you back up to, never online. "
                           "There is no account to sign in to.")
        self.name = EntryRow(title="Name", text=old["name"])
        self.email = EntryRow(title="Email (optional)", text=old["email"])
        group.add(self.name)
        group.add(self.email)
        self.drive = None
        if mounted:
            group = self.group("Your drive")
            self.drive = DriveChoice(mounted)
            self.backup = SwitchRow(title="Back up my folders", active=True)
            self.mirror = SwitchRow(title="Create a Mirror folder",
                                        subtitle="A folder in your home kept the same on the drive")
            group.add(self.drive)
            group.add(self.backup)
            group.add(self.mirror)
            self.times = ScheduleRows(group)
            self.service = SwitchRow(title="Run jobs in the background", active=True)
            group.add(self.service)
            self.folders = FolderPicker(self.window, "Folders to back up", True, usual_folders())
            self.body.add(self.folders)
        else:
            group = self.group("Your drive")
            item = row("No drive connected", "Plug one in now, or finish and add it later")
            item.add_suffix(button("Look again", run=lambda: self.window.refresh(self.fill)))
            group.add(item)
        self.group().add(button("Finish", style="suggested-action", run=self.finish))

    def finish(self):
        try:
            config.set_profile(self.name.get_text(), self.email.get_text())
            if self.drive:
                volume, made = self.drive.volume, []
                taken = {j["name"] for j in config.load()["jobs"]}
                if self.backup.get_active() and "My backup" not in taken:
                    made.append(jobs.add_backup("My backup", self.folders.paths, volume, self.times.plan()))
                if self.mirror.get_active() and "Mirror" not in taken:
                    made.append(jobs.add_mirror(volume))
                for job in made:
                    self.window.run_job(job)
                if self.service.get_active():
                    self.window.switch_service(True)
        except (jobs.JobError, OSError, ValueError) as error:
            self.window.tell("Please check", said(error))
            return
        self.window.back("You are all set")


class Window(Adw.ApplicationWindow):
    def __init__(self, app):
        super().__init__(application=app, title="StowLock", default_width=640, default_height=760)
        self.drives, self.problem, self.service, self.running = [], "", "unknown", set()
        self.pages, self.said = [], []
        self.add_css_class("stowlock")
        self.toasts = Adw.ToastOverlay()
        self.stack = Gtk.Stack(transition_duration=SWITCH)
        self.toasts.set_child(self.stack)
        self.set_content(self.toasts)
        self.home = HomePage(self)
        self.push(self.home)
        self.refresh()
        if moving():
            self._welcome()
        self.timer = GLib.timeout_add_seconds(5, self._tick)
        self.connect("close-request", self._closing)
        if config.load()["profile"] is None:
            self.refresh(self.setup)

    def _welcome(self):
        """The logo draws itself once while the drives are looked up."""
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL)
        box.append(Adw.HeaderBar(css_classes=["flat"], title_widget=Gtk.Label()))
        box.append(Loader(128))
        box.get_last_child().set_vexpand(True)
        self.stack.add_child(box)
        self.stack.set_visible_child(box)

        def leave():
            self.stack.set_transition_type(Gtk.StackTransitionType.CROSSFADE)
            self.stack.set_visible_child(self.pages[-1])
            later(SWITCH, lambda: self.stack.remove(box))
        self.welcome = box
        GLib.timeout_add(Loader.DRAW + 150, lambda: setattr(self, "welcome", None) or leave() or False)

    def volumes(self):
        return [v for d in self.drives for v in d.volumes if v.uuid]

    def _tick(self):
        self.refresh()
        return True

    def _closing(self, _):
        if self.running:
            self.confirm("Stop the work in progress?",
                         "Files already copied are safe and the rest is copied next time.",
                         "Close", self.destroy)
            return True
        GLib.source_remove(self.timer)
        return False

    def refresh(self, then=None):
        def done(found, error):
            listing, service = found or ([], self.service)
            fresh = (listing, str(error or ""), service, config.load(), config.history(5), set(self.running))
            if fresh != getattr(self, "_shown", None):
                self._shown = fresh
                before, (self.drives, self.problem, self.service) = self.drives, fresh[:3]
                self.home.fill()
                for page in self.pages if self.drives != before else ():
                    page.drives_changed()
            if then:
                then()
        background(lambda: (drives.external(), daemon.service_state()), done)

    def open(self, page):
        self.push(page(self))

    def setup(self):
        self.open(SetupPage)

    def push(self, page):
        self.pages.append(page)
        self.stack.add_child(page)
        if not getattr(self, "welcome", None):  # otherwise it is shown after the logo
            self.stack.set_transition_type(Gtk.StackTransitionType.SLIDE_LEFT)
            self.stack.set_visible_child(page)

    def pop(self):
        if len(self.pages) > 1:
            old = self.pages.pop()
            self.stack.set_transition_type(Gtk.StackTransitionType.SLIDE_RIGHT)
            self.stack.set_visible_child(self.pages[-1])
            later(SWITCH, lambda: self.stack.remove(old))

    def back(self, message):
        while len(self.pages) > 1:
            self.pop()
        self.toast(message)
        self.refresh()

    def toast(self, text):
        """Messages come one after the other. One that lies under the mouse would stay until it is moved."""
        def over(toast):
            self.said.remove(toast)
            if self.said:
                watch(self.said[0])

        def watch(toast):
            GLib.timeout_add_seconds(8, lambda: toast in self.said and toast.dismiss() and False)
        toast = Adw.Toast(title=GLib.markup_escape_text(clean(text)))
        toast.connect("dismissed", over)
        self.said.append(toast)
        self.toasts.add_toast(toast)
        if len(self.said) == 1:
            watch(toast)

    def tell(self, title, text):
        ask(self, title, text)

    def confirm(self, title, text, action, run):
        ask(self, title, text, action, run, danger=True)

    def wait(self, text, work, done):
        """Show that the drive is busy, unless it answers at once."""
        shown = []

        def show():
            # Not while the system asks for permission, which takes the focus away. Ubuntu's desktop would then
            # lose track of the mouse, and ignore clicks until it moves.
            if WINDOWS or self.is_active():
                shown.append(busy(self, text))
            return not shown
        timer = GLib.timeout_add(250, show)

        def finish(result, error):
            if shown:
                shown[0].destroy()
            else:
                GLib.source_remove(timer)
            done(result, error)
        background(work, finish)

    def work(self, key, name, action, failed=None):
        if key in self.running:
            self.toast(f"{name} is already running")
            return
        self.running.add(key)
        self.refresh()

        def done(result, error):
            self.running.discard(key)
            if error is None:
                self.toast(f"{name}: {result.copied} copied"
                           + (f", {len(result.problems)} not handled" if result.problems else ""))
            elif not (failed and failed(error)):
                self.tell(f"{name} did not finish", said(error))
            self.refresh()
        background(action, done)

    def run_job(self, job, allow_deletes=False):
        window = []

        def show(state):
            if not window:
                window.append(ProgressWindow(job["name"], job["drive_label"], transient_for=self))
                window[0].present()
            window[0].update(state)

        def work():
            result = jobs.run(job["id"], allow_deletes,
                              meter=throttled(lambda s: GLib.idle_add(lambda: show(s) and False)))
            if job["type"] == "backup":
                GLib.idle_add(lambda: show({"phase": "done", "ok": True, "text": result_text(result)}))
            return result

        def failed(error):
            if window:
                window[0].close()
            if isinstance(error, jobs.Busy):
                self.toast(f"{job['name']} is already running")
                return True
            if isinstance(error, sync.TooManyDeletions):
                self.confirm("Delete these files on the other side too?",
                             f"{error.count} files are missing from the {error.side}. If you go on, "
                             "the other copies move to the Archive folder on the drive.",
                             "Delete", lambda: self.run_job(job, True))
                return True
            return False
        self.work(job["id"], job["name"], work, failed)

    def pause_job(self, job):
        try:
            jobs.pause(job["id"], not job.get("paused"))
        except (jobs.JobError, OSError) as error:
            self.tell("That did not work", said(error))
        self.refresh()

    def health(self, drive):
        self.wait("Asking the drive", lambda: security.request("health", drive.path, serial=drive.serial), lambda found, error: self.tell(
            drive.name, said(error) if error else "\n".join(health.describe(found))))

    def remove_job(self, job):
        def go():
            jobs.remove(job["id"])
            self.refresh()
        self.confirm(f"Remove {job['name']}?", "The job stops. No files are deleted.", "Remove", go)

    def switch_theme(self, name):
        apply_theme(name)
        with config.edit() as data:
            data["theme"] = name

    def switch_progress(self, on):
        with config.edit() as data:
            data["progress"] = on

    def switch_keep_awake(self, on):
        with config.edit() as data:
            data["keep_awake"] = on

    def switch_auto_open(self, on):
        with config.edit() as data:
            data["auto_open"] = on

    def switch_service(self, on):
        if on == (self.service == "active"):
            return
        self.service = "active" if on else "inactive"

        def done(_, error):
            if error:
                self.tell("Background service", said(error))
                self._shown = None
            self.refresh()
        background(lambda: daemon.service_switch(on), done)

    def mount(self, volume):
        background(lambda: drives.mount(volume),
                   lambda _, e: self.tell("Could not mount", said(e)) if e else self.refresh())

    def eject(self, drive):
        def done(_, error):
            if error:
                self.tell("Could not eject", said(error))
            else:
                self.toast("It is safe to unplug the drive")
            self.refresh()
        background(lambda: drives.eject(drive), done)


class App(Adw.Application):
    def __init__(self):
        # Windows has no session bus to find an open window with; see main().
        super().__init__(application_id=APP_ID, flags=Gio.ApplicationFlags.NON_UNIQUE if WINDOWS else
                         Gio.ApplicationFlags.FLAGS_NONE)

    def do_activate(self):
        animate_windows()
        apply_theme(config.load()["theme"])
        Gtk.Window.set_default_icon_name("stowlock")
        (self.get_active_window() or Window(self)).present()


def main(arrived=False):
    app = App()
    if WINDOWS:
        from ..windows import service
        if not service.when_shown(lambda: GLib.idle_add(lambda: app.activate() and False)):
            return 0
        if arrived:  # opened by the background program, which may not put it in front by itself
            GLib.timeout_add(600, lambda: service.lift() and False)
    return app.run(sys.argv[:1])
