"""The StowLock window (GTK 4 and libadwaita)."""
import contextlib
import itertools
import os
import sys
import threading
from datetime import datetime, timedelta, timezone

import gi

gi.require_version("Gtk", "4.0")
gi.require_version("Adw", "1")
from gi.repository import Adw, Gdk, Gio, GLib, Gtk  # noqa: E402

from .. import (  # noqa: E402
    __version__, config, daemon, drives, fsops, google, health, jobs, prepare, security, status, sync)
from ..backup import STAMP  # noqa: E402
from ..cli import FINISHED, describe, size  # noqa: E402
from ..opal import recovery  # noqa: E402
from ..opal.drive import SecurityError, sid_bytes  # noqa: E402
from ..popup import files  # noqa: E402
from ..system import WINDOWS  # noqa: E402
from .progress import Strip  # noqa: E402
from .widgets import (  # noqa: E402
    SWITCH, THEMES, EntryRow, Glide, Loader, NumberRow, SwitchRow, animate_windows, apply_theme, ask, busy, button,
    choose_folder, clean, dress, later, loading, logo, moving, row)

if WINDOWS:
    from ..windows import service as own

APP_ID = "io.github.agnibha11.StowLock"
ACTIONS = ("security", "google", "drive", "service")  # reports that are not about copying files
RIGHT_AWAY = "Copy changes right away", "Otherwise only when you start it"


def when(stamp):
    moment = datetime.strptime(stamp, STAMP).replace(tzinfo=timezone.utc).astimezone()
    return moment.strftime("%d %b %Y, %H:%M:%S")


def sentence(text):
    return text[:1].upper() + text[1:]


def said(error):
    """An error as a sentence of its own."""
    return sentence(fsops.tell(error) or type(error).__name__)


def bad(record):
    """Whether a report needs attention."""
    return not record.get("ok", True) or bool(record.get("problems"))


def key_of(record):
    return f"{record.get('time')} {record.get('job')}"


def unseen(records, seen):
    """How many reports about problems have come since the newest one that was seen."""
    fresh = list(itertools.takewhile(lambda r: key_of(r) != seen, records))
    return sum(map(bad, fresh))


def outcome(record):
    """A report in one line."""
    copied, moved, removed, problems = (record.get(part) or 0 for part in ("copied", "moved", "removed", "problems"))
    if not record.get("ok", True):
        return sentence(str(record.get("error") or "It did not finish"))
    parts = [f"{files(copied)} copied ({size(record.get('bytes') or 0)})"] if copied else []
    parts += [f"{files(moved)} renamed"] if moved else []
    parts += [f"{files(removed)} archived"] if removed else []
    parts += [f"{files(len(problems))} with problems"] if problems else []
    if record.get("note"):
        parts.insert(0, record["note"])
    return " · ".join(parts) or ("Done" if record.get("job") in ACTIONS else "Up to date")


def moment(record):
    """When a report was made, or None if that is damaged."""
    try:
        return datetime.fromisoformat(record["time"])
    except (KeyError, TypeError, ValueError):
        return None


def background(work, done):
    """Run work() in a thread, then done(result, error) in the window."""
    def target():
        try:
            outcome = (work(), None)
        except Exception as error:
            outcome = (None, error)
        GLib.idle_add(lambda: done(*outcome) and False)
    threading.Thread(target=target, daemon=True).start()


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

    def gradually(self, steps, first=12, more=4):
        """Take the first of many small steps now, and the others once the page has come to rest."""
        body = self.body
        for _ in itertools.islice(steps, first):
            pass

        def go_on():
            return self.body is body and len(list(itertools.islice(steps, more))) == more

        def start():
            GLib.timeout_add(8, go_on, priority=GLib.PRIORITY_LOW)
        GLib.idle_add(lambda: self.window.settled(start) and False)  # by then, the page is on its way in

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
        plan = plan or jobs.schedule(connect=True)
        self.connect = SwitchRow(title="Back up when connected", active=plan["connect"])
        self.every = Adw.ComboRow(title="Frequency", model=Gtk.StringList.new(
            [text.capitalize() for text in jobs.EVERY.values()]))
        self.every.set_selected(list(jobs.EVERY).index(plan["every"]))
        self.at = EntryRow(title="Time (24-hour)", text=plan["at"])
        self.day = Adw.ComboRow(title="Day", model=Gtk.StringList.new(
            [d.capitalize() for d in jobs.DAYS]))
        self.day.set_selected(jobs.DAYS.index(plan["day"]))
        for item in (self.connect, self.every, self.at, self.day):
            group.add(item)
        self.every.connect("notify::selected", lambda *_: self._show())
        self._show()

    def _show(self):
        every = list(jobs.EVERY)[self.every.get_selected()]
        self.at.set_visible(every in ("daily", "weekly", "monthly"))
        self.day.set_visible(every == "weekly")

    def plan(self):
        return jobs.schedule(list(jobs.EVERY)[self.every.get_selected()], self.at.get_text().strip(),
                             jobs.DAYS[self.day.get_selected()], self.connect.get_active())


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
                item = row(drive.name, "Locked or not readable",
                           "drive-harddisk-usb-symbolic")
                item.add_suffix(button("Unlock", run=lambda: window.open(SecurityPage)))
                group.add(item)
        if not window.drives:
            group.add(row("No external drive connected", icon="drive-harddisk-usb-symbolic"))

        group = self.group("Activities")
        for title, text, icon, page in (
                ("Backup plan", "Back up folders automatically", "document-save-symbolic", NewBackupPage),
                ("Restore", "Get files back", "document-revert-symbolic", RestorePage),
                ("Sync", "Keep a folder the same on both sides", "view-refresh-symbolic", NewSyncPage),
                ("Import", "From a card or USB stick", "media-flash-symbolic", ImportPage),
                ("Security", "Drive password and recovery", "system-lock-screen-symbolic", SecurityPage),
                ("Reports", f"{window.problems} new problem{'s' * (window.problems != 1)}" if window.problems else
                 "Results and error messages", "dialog-warning-symbolic" if window.problems else
                 "view-list-symbolic", ReportsPage)):
            item = row(title, text, icon)
            item.set_activatable(True)
            item.add_suffix(Gtk.Image(icon_name="go-next-symbolic"))
            item.connect("activated", lambda _, p=page: window.open(p))
            group.add(item)

        group = self.group("Your jobs")
        for job in data["jobs"]:
            group.add(self.job_row(job))
        if not data["jobs"]:
            group.add(row("No jobs yet"))

        group = self.group("This computer")
        profile = data["profile"] or {"name": "No profile", "email": ""}
        item = row(profile["name"], profile["email"] or "Local profile", "avatar-default-symbolic")
        item.add_suffix(button("Set up", run=window.setup))
        group.add(item)
        switch = SwitchRow(title="Run jobs in the background",
                               subtitle="Until you close StowLock",
                               active=window.service == "active")
        switch.on_change(window.switch_service)
        group.add(switch)
        bar = SwitchRow(title="Show backup progress", subtitle="In a small window", active=data["progress"])
        bar.on_change(window.switch_progress)
        group.add(bar)
        awake = SwitchRow(title="Keep the computer awake while copying",
                          subtitle="Except on battery", active=data["keep_awake"])
        awake.on_change(window.switch_keep_awake)
        group.add(awake)
        opener = SwitchRow(title="Open when a locked drive is connected",
                           subtitle="Needs background jobs",
                           active=data["auto_open"])
        opener.on_change(window.switch_auto_open)
        group.add(opener)
        theme = Adw.ComboRow(title="Theme", model=Gtk.StringList.new([t[0] for t in THEMES.values()]))
        theme.set_selected(list(THEMES).index(data["theme"]) if data["theme"] in THEMES else 0)
        theme.connect("notify::selected", lambda r, _: window.switch_theme(list(THEMES)[r.get_selected()]))
        group.add(theme)

    def job_row(self, job):
        window, working = self.window, self.window.working(job)
        kind = (f"Backup, {jobs.when(job['schedule'])}" if job["type"] == "backup"
                else "Live sync" if job["live"] else "Manual sync")
        text = f"{kind} · {job['drive_label']}"
        if working:
            text += " · stopping" if job.get("halted") else " · working"
        elif job.get("paused"):
            text += " · paused"
        elif not any(v.uuid == job["drive"] and v.mount for v in window.volumes()):
            text += " · " + jobs.away(job, window.volumes())
        else:
            text += " · last run " + (job["last_ok"] or "never").replace("T", " ")
        item = row(job["name"], text)
        if working:
            item.add_suffix(Gtk.Spinner(spinning=True))
        else:
            item.add_suffix(button("Run now", run=lambda: window.run_job(job)))
        resume = job.get("paused") and not working
        if resume or (not job.get("halted") if working else jobs.automatic(job)):
            item.add_suffix(button(
                icon="media-playback-start-symbolic" if resume else "media-playback-pause-symbolic",
                tip=f"{'Resume' if resume else 'Pause'} {clean(job['name'])}", style="flat",
                run=lambda: window.pause_job(job)))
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
            self.group().add(row("Connect and mount a drive first"))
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
        group = self.group(text="Older versions are kept on the drive.")
        self.name = EntryRow(title="Name", text="My backup")
        self.keep = NumberRow("Versions to keep", "0 keeps all", jobs.KEEP, 1000)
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
        if jobs.automatic(job):
            self.window.switch_service(True)  # plans cannot start by themselves without it
        return f"{job['name']} created"


class EditPage(Page):
    """Change a backup plan or sync."""

    def __init__(self, window, job):
        self.job = job
        super().__init__(window, "Edit")

    def build(self):
        job, backup = self.job, self.job["type"] == "backup"
        group = self.group(text="Removed folders stay on the drive as an older version." if backup else
                           "A new folder is merged with the one on the drive.")
        self.name = EntryRow(title="Name", text=job["name"])
        group.add(self.name)
        if backup:
            self.times = ScheduleRows(group, job["schedule"])
            self.keep = NumberRow("Versions to keep", "0 keeps all", job["keep"], 1000)
            group.add(self.keep)
        else:
            self.live = SwitchRow(*RIGHT_AWAY, active=job["live"])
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


class NewSyncPage(FormPage):
    heading = "New sync"

    def form(self):
        group = self.group(text="Deletions apply to both sides. Deleted and replaced files go to Archive on the drive.")
        self.name = EntryRow(title="Name", text=jobs.free_name("My sync"))
        self.live = SwitchRow(*RIGHT_AWAY, active=True)
        for item in (self.name, self.drive, self.live):
            group.add(item)
        self.folder = FolderPicker(self.window, "Folder on this computer", False, jobs.sync_folder())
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
        group = self.group(text="Only new files are copied.")
        self.source = DriveChoice(mounted, "From")
        self.drive.set_title("To")
        if len(mounted) > 1:
            self.drive.set_selected(1)
        self.auto = SwitchRow(title="Import from this card automatically")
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
        group = self.group("Backups")
        waiting = loading("Looking for backups")
        group.add(waiting)

        def done(found, error):
            group.remove(waiting)
            if error or not found:
                group.add(row("No backups found", said(error) if error else
                              "Connect the drive with your backup"))
                return
            for item in found:
                line = row(item["name"], f"{item['computer']} · {item['drive']} · "
                                         f"{len(item['runs'])} version{'s' * (len(item['runs']) != 1)}")
                line.set_activatable(True)
                line.add_suffix(Gtk.Image(icon_name="go-next-symbolic"))
                line.connect("activated", lambda _, i=item: self.window.push(
                    RestoreVersionPage(self.window, i)))
                group.add(line)
        background(jobs.backup_sets, done)


class RestoreVersionPage(Page):
    """Everything with one button, or chosen files to where they are wanted."""
    SHOWN = 100  # more rows at once would be slow
    FIRST, MORE = 12, 4  # rows that are made at once, and then in each pause of the window

    def __init__(self, window, item):
        self.item, self.runs = item, item["runs"][::-1]
        super().__init__(window, clean(item["name"]))

    def build(self):
        self.ticks, self.ticked, self.sizes, self.found = {}, set(), {}, []
        self.lines, self.shown, self.turn, self.ready = [], [], 0, False
        group = self.group()
        self.version = Adw.ComboRow(title="Version", model=Gtk.StringList.new([when(r) for r in self.runs]))
        self.version.connect("notify::selected", lambda *_: self.load())
        group.add(self.version)
        self.whole = row("All files", "")
        self.everything = button("Restore everything", style="suggested-action", run=lambda: self.in_place(()))
        self.whole.add_suffix(self.everything)
        group.add(self.whole)

        group = self.group("Choose files")
        self.all = Gtk.CheckButton(label="Select all")
        self.all.connect("toggled", self.tick_all)
        group.set_header_suffix(self.all)
        self.search = EntryRow(title="Find a file or folder")
        self.search.on_change(self.show_files)
        group.add(self.search)
        self.chosen = row("None selected", "")
        self.original = button("To original folders", run=lambda: self.in_place(self.choice()))
        self.elsewhere = button("To another folder", run=self.ask_folder)
        self.chosen.add_suffix(self.original)
        self.chosen.add_suffix(self.elsewhere)
        group.add(self.chosen)
        self.files = self.group()
        self.waiting = None
        self.list = Gtk.ListBox(selection_mode=Gtk.SelectionMode.NONE, css_classes=["boxed-list", "rise"], visible=False)
        self.more = row("", "Search to narrow the list")
        self.list.append(self.more)
        self.files.add(self.list)
        self.load()

    @property
    def run_name(self):
        return self.runs[self.version.get_selected()]

    def load(self):
        wanted, self.ready = self.run_name, False
        if not self.sizes and not self.waiting:
            self.waiting = loading("Reading the list of files")
            self.files.add(self.waiting)
        self.turn += 1
        self.ticked, self.sizes, self.names, self.found, self.why, self.total = set(), {}, [], [], "", 0
        self.some = self.amount = 0
        self.count()

        def read():
            sizes, sources = self.item["store"].contents(wanted)
            return sizes, sources, [(name, name.casefold()) for name in sizes], sum(sizes.values())

        def done(data, error):
            if wanted != self.run_name:
                return
            self.sizes, sources, self.names, self.total = data or ({}, [], [], 0)
            self.why = said(error) if error else jobs.no_way_back(self.item, sources)
            if self.waiting:
                self.files.remove(self.waiting)
                self.waiting = None
            self.show_files()
        background(read, lambda *found: self.window.settled(lambda: done(*found)))

    def show_files(self):
        """Fill the rows with what the search finds, the chosen files first. A few at a time, so that nothing stutters."""
        text, self.turn, self.ready = self.search.get_text().casefold(), self.turn + 1, False
        self.found = [name for name, folded in self.names if text in folded]
        chosen = list(itertools.islice((n for n in self.found if n in self.ticked), self.SHOWN)) if self.ticked else []
        first = set(chosen)
        self.shown = chosen + list(itertools.islice((n for n in self.found if n not in first), self.SHOWN - len(chosen)))
        self.ticks = {}
        self.list.set_visible(bool(self.shown))
        over = len(self.found) - len(self.shown)
        self.more.set_title(f"{over:,} more")
        self.more.set_visible(over > 0)
        for line, _ in self.lines[len(self.shown):]:
            line.set_visible(False)
        self.some = len(self.found) if len(self.ticked) == len(self.sizes) else sum(
            n in self.ticked for n in self.found) if self.ticked else 0
        self.count()
        turn = self.turn
        if self._fill(self.FIRST):
            GLib.timeout_add(8, lambda: turn == self.turn and self._fill(self.MORE), priority=GLib.PRIORITY_LOW)

    def _fill(self, number):
        """Show the next few files. Returns whether there are more."""
        for name in self.shown[len(self.ticks):len(self.ticks) + number]:
            if len(self.ticks) == len(self.lines):
                line, tick = row(""), Gtk.CheckButton(valign=Gtk.Align.CENTER)
                tick.connect("toggled", self.tick, len(self.lines))
                line.add_prefix(tick)
                line.set_activatable_widget(tick)
                self.list.insert(line, len(self.lines))
                self.lines.append((line, tick))
            line, tick = self.lines[len(self.ticks)]
            dress(line, os.path.basename(name), os.path.dirname(name))
            self.ticks[name] = tick
            self.counting = True
            tick.set_active(name in self.ticked)
            self.counting = False
            line.set_visible(True)
        self.ready = len(self.ticks) == len(self.shown)
        return not self.ready

    def tick(self, button, number):
        name, on = self.shown[number], button.get_active()
        if self.counting or name not in self.sizes:  # another version is on its way
            return
        (self.ticked.add if on else self.ticked.discard)(name)
        self.some += 1 if on else -1
        self.amount += self.sizes[name] if on else -self.sizes[name]
        self.count()

    def tick_all(self, button):
        """Everything that the search finds, also what the list has no room for."""
        if self.counting:
            return
        (self.ticked.update if button.get_active() else self.ticked.difference_update)(self.found)
        self.some = len(self.found) if button.get_active() else 0
        self.amount = self.total if len(self.ticked) == len(self.sizes) else sum(self.sizes[n] for n in self.ticked)
        self.counting = True
        for name, tick in self.ticks.items():
            tick.set_active(name in self.ticked)
        self.counting = False
        self.count()

    counting = False

    def count(self):
        """Say how much is chosen, and offer only what is possible."""
        self.counting = True
        self.all.set_active(bool(self.some) and self.some == len(self.found))
        self.all.set_inconsistent(0 < self.some < len(self.found))
        self.all.set_sensitive(bool(self.found))
        self.counting = False
        number, possible = len(self.ticked), bool(self.sizes) and not self.why
        self.whole.set_subtitle(GLib.markup_escape_text(
            self.why or (f"{files(len(self.sizes))} ({size(self.total)}), to the original folders"
                         if self.sizes else "")))
        self.everything.set_sensitive(possible)
        self.chosen.set_title(f"{files(number)} selected" if number else "None selected")
        self.chosen.set_subtitle(size(self.amount) if number else "")
        self.original.set_sensitive(possible and number > 0)
        self.elsewhere.set_sensitive(number > 0)

    def choice(self):
        """The ticked files, or nothing for all of them."""
        return () if len(self.ticked) == len(self.sizes) else sorted(self.ticked)

    def ask_folder(self):
        choose_folder(self.window, "Restore into", lambda folder: self.start(self.choice(), folder))

    def in_place(self, only):
        self.window.confirm(f"Restore {files(len(only) or len(self.sizes))}?",
                            "Files in the original folders that differ are kept and renamed.", "Restore",
                            lambda: self.start(only, None))

    def start(self, only, target):
        item, run = self.item, self.run_name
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
        group = self.group(text="For self-encrypting drives, such as One Touch with Password.")
        if not found:
            group.add(row("No USB drive connected"))
        for drive in found:
            item = row(drive.name, drive.path.replace("\\\\.\\PhysicalDrive", "Disk "), "drive-harddisk-usb-symbolic")
            item.add_suffix(button("Check", run=lambda d=drive: self.ask("status", d)))
            item.add_suffix(button("Unlock", style="suggested-action",
                                   run=lambda d=drive: self.password("Unlock", d, "unlock")))
            group.add(item)
        if found:
            group = self.group("Forgot the password?", "Without the password or the recovery code, the files are lost "
                               "for good.")
            for drive in found:
                item = row(drive.name, icon="dialog-password-symbolic")
                item.add_suffix(button("Use recovery code", run=lambda d=drive: self.recover(d)))
                group.add(item)
        if found and google.available():
            group = self.group("Google recovery", "Your recovery code in your own Google account, locked with the PSID.")
            for drive in found:
                item = row(drive.name, icon="dialog-password-symbolic")
                item.add_suffix(button("Save", run=lambda d=drive: self.google_save(d)))
                item.add_suffix(button("Forgot password?", run=lambda d=drive: self.google_recover(d)))
                item.add_suffix(button(icon="user-trash-symbolic", tip=f"Delete the copy for {clean(drive.name)}",
                                       style="flat", run=lambda d=drive: self.google_delete(d)))
                group.add(item)
        for drive in found:
            group = self.group(f"Password of {clean(drive.name)}")
            if not security.supported(drive.name):
                group.add(row("Not a self-encrypting drive", "Everything except the password works"))
                continue
            for title, text, label, run in (
                    ("Set a password", "", "Set", self.set_password),
                    ("Change the password", "", "Change", self.change_password),
                    ("New recovery code", "Replaces the current code", "Create", self.new_code),
                    ("Remove the password", "Anyone can then open the drive", "Remove", self.remove_password)):
                item = row(title, text)
                item.add_suffix(button(label, run=lambda r=run, d=drive: r(d)))
                group.add(item)
            group = self.group("Coming from Seagate Toolkit?", "Only for drives that ever had a Toolkit password. They "
                               "need one reset first.")
            item = row("Switch to StowLock", "Erases everything on the drive")
            item.add_suffix(button("Start", run=lambda d=drive: self.window.push(SwitchPage(self.window, d, self))))
            group.add(item)

    def password(self, title, drive, action):
        entry = Gtk.PasswordEntry(show_peek_icon=True, activates_default=True)
        entry.update_property([Gtk.AccessibleProperty.LABEL], ["Drive password"])

        def go():
            secret = entry.get_text()
            entry.set_text("")
            self.ask(action, drive, password=secret)
        ask(self.window, f"{title} {drive.name}", "After a few wrong tries, the drive must be unplugged first.", title,
            go, extra=entry, check=lambda: "" if entry.get_text() else "Type the password")

    def form(self, title, text, action, names, go, code="", copy=False):
        """Ask for these texts. go() checks them and returns what to do; until they are right, the form stays."""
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

        ready = []

        def check():
            try:
                if copy and not tick.get_active():
                    raise ValueError("tick the box once your files are also somewhere else")
                ready[:] = [go(*(f.get_text() for f in fields))]
            except (ValueError, SecurityError, google.GoogleError) as error:
                return said(error)

        def send():
            for field in fields:
                field.set_text("")
            ready.pop()()
        ask(self.window, title, text, action, send, extra=box, check=check)

    def recover(self, drive):
        def go(code, new, again):
            code = recovery.parse(code)
            security.check_new(new, again)
            return lambda: self.ask("recover", drive, recovery_code=code, new_password=new)
        self.form(f"Recover {drive.name}", "", "Recover", ("Recovery code", "New password", "Repeat the new password"), go)

    def set_password(self, drive):
        def go(sid, new, again):
            security.check_new(new, again)
            if sid:
                sid_bytes(sid)
            return lambda: self.show_code(drive, lambda code: self.change(
                "enable", drive, sid=sid, password=new, recovery_code=code))
        self.form(f"Set a password for {drive.name}", security.UNTESTED, "Next", (
            "8-character SID, if the label has one", "New password", "Repeat the new password"), go, copy=True)

    def change_password(self, drive):
        def go(old, new, again):
            security.password_bytes(old)
            security.check_new(new, again)
            return lambda: self.change("change", drive, password=old, new_password=new)
        self.form(f"Change the password of {drive.name}", security.UNTESTED, "Change",
                  ("Current password", "New password", "Repeat the new password"), go, copy=True)

    def new_code(self, drive):
        def go(old):
            security.password_bytes(old)
            return lambda: self.show_code(drive, lambda code: self.change(
                "recovery-code", drive, password=old, recovery_code=code))
        self.form(f"New recovery code for {drive.name}", security.UNTESTED, "Next", ("Current password",), go, copy=True)

    def remove_password(self, drive):
        def go(old):
            security.password_bytes(old)
            return lambda: self.change("disable", drive, password=old)
        self.form(f"Remove the password of {drive.name}", security.UNTESTED, "Remove", ("Current password",), go,
                  copy=True)

    def show_code(self, drive, go):
        """Show a code and make sure it was saved, before the drive is touched."""
        code = recovery.new()

        def check(typed):
            if typed.strip().upper() != code[-5:]:
                raise ValueError("these are not the last five characters")
            return lambda: go(code)
        self.form("Save your recovery code", "Write it down now, and keep it away from the drive. "
                  "Without the password or this code, your files are lost for good.", "I saved it", ("Last five characters of the code",), check, code=code)

    def change(self, action, drive, **extra):
        self.ask(action, drive, has_copy=True, **extra)

    def online(self, name, work, then):
        def done(found, error):
            self.window.keep(name, error, "google")
            if error:
                self.window.tell("That did not work", said(error))
            else:
                then(found)
        background(work, done)

    def google_save(self, drive):
        def go(code, psid, again):
            code, psid = recovery.parse(code), google.clean_psid(psid)
            if google.clean_psid(again) != psid:
                raise ValueError("the two PSIDs do not match")

            def save():
                self.window.toast("Sign in to Google in your browser")
                self.online("Save to Google", lambda: google.save(code, psid, drive.serial), lambda _: self.window.tell(
                    "Saved to your Google account", "You need the PSID to use it, so keep a copy on paper."))
            return save
        self.form(f"Save recovery for {drive.name}", "Encrypted with the PSID before it leaves this computer.",
                  "Sign in to Google", ("Recovery code", "PSID from the label", "Repeat the PSID"), go)

    def google_recover(self, drive):
        def go(psid, new, again):
            psid = google.clean_psid(psid)
            security.check_new(new, again)

            def fetch():
                self.window.toast("Sign in to Google in your browser")
                self.online("Recover from Google", lambda: google.fetch(psid, drive.serial), lambda code: self.ask(
                    "recover", drive, recovery_code=code, new_password=new))
            return fetch
        self.form(f"Recover {drive.name}", "", "Sign in to Google", ("PSID from the label", "New password", "Repeat the new password"), go)

    def google_delete(self, drive):
        def go():
            self.window.toast("Sign in to Google in your browser")
            self.online("Delete from Google", lambda: google.forget(drive.serial), lambda found: self.window.tell(
                "The copy is deleted" if found else "There was no copy for this drive", "Your recovery code still works."))
        self.window.confirm("Delete the copy in your Google account?", "If you forget the password, only the recovery "
                            "code you wrote down will help.", "Delete", go)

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
            group = self.group("3. Set your new password")
            item = row(self.drive.name, icon="object-select-symbolic")
            item.add_suffix(button("Set a password", style="suggested-action", run=self.set_password))
            group.add(item)
            group = self.group("4. Copy your files back", "Old backup plans and syncs no longer run, so make "
                               "new ones.")
            group.add(button("Done", run=lambda: self.window.back("You are all set")))
            return
        group = self.group("1. Copy your files off the drive", "The reset erases everything. "
                           "If the drive is locked, unlock it in Toolkit first.")
        self.copied = SwitchRow(title="I have a copy of everything I need", subtitle=self.on_it())
        group.add(self.copied)
        group = self.group("2. Reset the drive once", "The PSID is the 32-character code on the drive's label.")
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
                raise ValueError("copy your files first, then turn on the switch")
            google.clean_psid(psid)
            prepare.check(label)
        except (ValueError, drives.DriveError, google.GoogleError) as error:
            self.window.tell("Please check", said(error))
            return
        entry = Gtk.Entry(activates_default=True, placeholder_text="ERASE")
        entry.update_property([Gtk.AccessibleProperty.LABEL], ["Type ERASE"])
        ask(self.window, f"Erase {self.drive.name}?", f"{self.on_it()}. Every file on it is destroyed for good. "
            "Type ERASE to go on.", "Erase everything", lambda: self.reset(psid, label, entry.get_text().strip()),
            danger=True, extra=entry, check=lambda: "" if entry.get_text().strip() == "ERASE" else
            "Type ERASE in capital letters")

    def reset(self, psid, label, word):
        def done(_, error):
            self.window.refresh()
            if error:
                self.window.tell("That did not work", said(error))
                return
            self.ready = True
            self.fill()
        self.window.wait("Resetting the drive. Do not unplug it", lambda: security.request(
            "erase", self.drive.path, serial=self.drive.serial, psid=psid, label=label, confirm=word), done)

    def set_password(self):
        self.window.pop()
        self.security.set_password(self.drive)


class ReportsPage(Page):
    """What ran and what came of it, newest first."""
    MOST = 100

    def __init__(self, window):
        self.only = False
        super().__init__(window, "Reports")

    def build(self):
        records, group = config.history(2000), self.group()
        if records and key_of(records[0]) != config.load()["reports_seen"]:
            with config.edit() as data:
                data["reports_seen"] = key_of(records[0])
        self.newest = records[:1]
        show = SwitchRow(title="Problems only", active=self.only)
        show.on_change(self.choose)
        group.add(show)
        chosen = [r for r in records if bad(r) or not self.only]
        if not chosen:
            group.add(row("No problems" if records else "No reports yet"))
        self.gradually(self._add(chosen[:self.MOST]))

    def _add(self, records):
        today = datetime.now().date()
        for day, found in itertools.groupby(records, lambda r: moment(r) and moment(r).date()):
            group = self.group("Earlier" if day is None else "Today" if day == today else
                               "Yesterday" if day == today - timedelta(days=1) else f"{day:%d %B %Y}".lstrip("0"))
            for record in found:
                at = moment(record)
                item = row(record.get("name", ""), (f"{at:%H:%M} · " if at else "") + outcome(record),
                           "dialog-warning-symbolic" if bad(record) else "media-playback-pause-symbolic"
                           if record.get("note") else "object-select-symbolic")
                item.set_activatable(True)
                item.add_suffix(Gtk.Image(icon_name="go-next-symbolic"))
                item.connect("activated", lambda _, r=record: self.window.push(ReportPage(self.window, r)))
                group.add(item)
                yield

    def choose(self, only):
        self.only = only
        self.fill()

    def reports_changed(self, newest):
        if newest != self.newest:
            self.fill()


class ReportPage(Page):
    """One report with everything that went wrong."""
    MOST = 200

    def __init__(self, window, record):
        self.record = record
        super().__init__(window, "Report")

    def build(self):
        record, at = self.record, moment(self.record)
        group = self.group(clean(record.get("name", "")), f"{at:%d %B %Y, %H:%M:%S}".lstrip("0") if at else "")
        group.set_header_suffix(button("Copy", tip="Copy this report", run=self.copy))
        self.lines = [("Result", "Did not finish" if not record.get("ok", True) else record.get("note") or "Finished")]
        if not record.get("ok", True):
            self.lines.append(("Error", outcome(record)))
        if record.get("job") not in ACTIONS:
            self.lines.append(("Copied", f"{files(record.get('copied') or 0)}, {size(record.get('bytes') or 0)}"))
        if record.get("moved"):
            self.lines.append(("Renamed", files(record["moved"])))
        if record.get("removed"):
            self.lines.append(("Archived", files(record["removed"])))
        for title, text in self.lines:
            group.add(row(title, text))
        parts = (("Problems", [(path, sentence(why)) for path, why in record.get("problems") or ()]),
                 ("Both versions kept", [(path, "") for path in record.get("conflicts") or ()]))
        self.lines += [(title, f"{path} {why}".strip()) for title, found in parts for path, why in found]
        self.gradually(self._add(parts))

    def _add(self, parts):
        for title, found in parts:
            if found:
                group = self.group(title)
                for path, why in found[:self.MOST]:
                    group.add(row(path, why))
                    yield
                if len(found) > self.MOST:
                    group.add(row(f"{len(found) - self.MOST:,} more", "Copy the report to see all"))

    def copy(self):
        text = [f"StowLock {__version__}", f"{self.record.get('time', '')} {self.record.get('name', '')}",
                *(f"{title}: {text}" for title, text in self.lines)]
        self.window.get_clipboard().set(clean("\n".join(text)))
        self.window.toast("Report copied")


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
                               f"{clean(' and '.join(card['computers']))}. This system gets its own backups.")
        group = self.group("About you", "Kept on this computer and your drives, never online.")
        self.name = EntryRow(title="Name", text=old["name"])
        self.email = EntryRow(title="Email (optional)", text=old["email"])
        group.add(self.name)
        group.add(self.email)
        self.drive = None
        if mounted:
            group = self.group("Your drive")
            self.drive = DriveChoice(mounted)
            self.backup = SwitchRow(title="Back up my folders", active=True)
            self.sync = SwitchRow(title="Create a Sync folder", subtitle="The same on this computer and the drive")
            group.add(self.drive)
            group.add(self.backup)
            group.add(self.sync)
            self.times = ScheduleRows(group)
            self.service = SwitchRow(title="Run jobs in the background", active=True)
            group.add(self.service)
            self.folders = FolderPicker(self.window, "Folders to back up", True, usual_folders())
            self.body.add(self.folders)
        else:
            group = self.group("Your drive")
            item = row("No drive connected", "You can add one later")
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
                if self.sync.get_active() and "My sync" not in taken:
                    made.append(jobs.add_sync("My sync", "~/Sync", volume))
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
        self.live, self.own, self.problems = {}, set(), 0  # backups of all programs, and which of them run in this one
        self.pages, self.said, self.tucked = [], [], []
        status.leave(())
        self.add_css_class("stowlock")
        self.toasts = Adw.ToastOverlay(vexpand=True)
        self.stack, self.strip = Gtk.Stack(transition_duration=SWITCH), Strip()
        self.toasts.set_child(self.stack)
        whole = Gtk.Box(orientation=Gtk.Orientation.VERTICAL)
        whole.append(self.toasts)
        whole.append(self.strip)
        self.set_content(whole)
        self.home = HomePage(self)
        self.push(self.home)
        self.refresh()
        if moving():
            self._welcome()
        self.timers = GLib.timeout_add_seconds(5, self._tick), GLib.timeout_add(300, self._follow)
        self.connect("close-request", self._closing)
        self.notice = status.Window()
        self.connect("map", lambda _: self.get_surface().connect("notify::state", lambda *_: self._show()) and self._show())
        self.connect("unmap", lambda _: self.notice.show(False))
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
        self._icon()
        return True

    def _closing(self, _):
        if self.running or self.live:
            self.confirm("Exit StowLock?", "The restore in progress stops." if "restore" in self.running else
                         "The copy in progress stops. The rest is copied next time.", "Exit", self.exit)
        else:
            self.exit()
        return True

    def exit(self):
        """Also ends the background jobs, until the drive is connected again or StowLock is opened."""
        working = {job["drive"] for job in config.load()["jobs"] if self.working(job)}
        status.leave(working | {v.uuid for v in self.volumes()})
        for timer in self.timers:
            GLib.source_remove(timer)
        self.tucked = []
        self._icon()
        self.destroy()

    def minimized(self):
        surface = self.get_surface()
        return bool(surface and surface.get_state() & Gdk.ToplevelState.MINIMIZED)

    def _show(self):
        """Backups that start while nobody can see this window show their progress in a small one."""
        surface = self.get_surface()
        if not surface or not self.get_mapped():
            return  # it is closing
        hidden = Gdk.ToplevelState.MINIMIZED | getattr(Gdk.ToplevelState, "SUSPENDED", 0)
        self.notice.show(not surface.get_state() & hidden)
        if WINDOWS and self.minimized() and not self.tucked:
            later(250, self._tuck)  # after it has moved down
        elif self.tucked and not self.minimized():
            self.tucked = []
            self._icon()

    def _tuck(self):
        """Minimizing puts StowLock next to the clock on Windows, and not on the taskbar."""
        if self.get_mapped() and self.minimized() and not self.tucked:  # its state changes more than once
            self.tucked = own.tuck_away()
            self._icon()

    def _icon(self):
        """The background program shows the icon, if it runs."""
        if WINDOWS:
            own.tray.show(bool(self.tucked) and own.state() != "active")

    def come_back(self):
        if self.tucked:
            own.bring_back(self.tucked)
        self.present()

    def _follow(self):
        """Show how far all backups are, whichever program runs them."""
        before, self.live = self.live, status.running()
        self.strip.follow(self.live)
        self.own |= set(self.live) & self.running
        for key in set(before) - set(self.live):
            if key in self.own:
                self.own.discard(key)  # work() tells about it
            elif not before[key].get("quiet"):
                background(lambda key=key: config.history(1, key), lambda found, _, key=key: found and self._ended(found[0]))
        if set(before) != set(self.live):
            self.refresh()
        return True

    def _ended(self, record):
        name = record["name"]
        if not record["ok"]:
            self.toast(f"{name} did not finish. See Reports")
        elif not record.get("note"):
            self.toast(f"{name}: {outcome(record)}")

    def working(self, job):
        return job["id"] in self.running or job["id"] in self.live

    def refresh(self, then=None):
        def done(found, error):
            listing, service = found or ([], self.service)
            records, data = config.history(200), config.load()
            self.problems = unseen(records, data["reports_seen"])
            fresh = (listing, str(error or ""), service, data, self.problems, set(self.running), set(self.live))
            if fresh[1] and fresh[1] != self.problem:
                self.keep("List the drives", error)
            if fresh != getattr(self, "_shown", None):
                self._shown = fresh
                before, (self.drives, self.problem, self.service) = self.drives, fresh[:3]
                self.home.fill()
                for page in self.pages if self.drives != before else ():
                    page.drives_changed()
            if isinstance(self.pages[-1], ReportsPage):
                self.pages[-1].reports_changed(records[:1])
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

    def settled(self, run):
        """Run this once no page slides any more, as making many rows would hold up the movement."""
        if self.stack.get_transition_running():
            GLib.timeout_add(16, lambda: self.settled(run) and False)
        else:
            run()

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

    def keep(self, name, error=None, kind="drive"):
        """Remember for the reports what came of something."""
        with contextlib.suppress(OSError):
            config.report(kind, name, error=error)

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
                self.toast(f"{name}: {outcome(result.as_dict())}")
            elif not (failed and failed(error)):
                self.tell(f"{name} did not finish", said(error))
            self.refresh()
        background(action, done)

    def run_job(self, job, allow_deletes=False):
        def failed(error):
            if isinstance(error, jobs.Busy):
                self.toast(f"{job['name']} is already running")
            elif isinstance(error, sync.TooManyDeletions):
                self.confirm("Delete these files on the other side too?",
                             f"{error.count} files are missing from the {error.side}. The other copies "
                             "move to Archive on the drive.",
                             "Delete", lambda: self.run_job(job, True))
            return isinstance(error, (jobs.Busy, jobs.Stopped, sync.TooManyDeletions))
        self.work(job["id"], job["name"], lambda: jobs.run(job["id"], allow_deletes), failed)

    def pause_job(self, job):
        """Pause a job, which also stops it where it runs, or go on with it."""
        working = self.working(job)
        resume = job.get("paused") and not working
        try:
            jobs.pause(job["id"], not resume, halted=working)
        except (jobs.JobError, OSError) as error:
            self.tell("That did not work", said(error))
        else:
            if resume and job.get("halted"):
                self.run_job(job)
        self.refresh()

    def health(self, drive):
        self.wait("Asking the drive", lambda: security.request("health", drive.path, serial=drive.serial), lambda found, error: self.tell(
            drive.name, said(error) if error else "\n".join(health.describe(found))))

    def remove_job(self, job):
        def go():
            jobs.remove(job["id"])
            self.refresh()
        self.confirm(f"Remove {job['name']}?", "The copy in progress stops. No files are deleted."
                     if self.working(job) else "No files are deleted.", "Remove", go)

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
                self.keep("Background jobs", error, "service")
                self.tell("Background service", said(error))
                self._shown = None
            self.refresh()
        background(lambda: daemon.service_switch(on), done)

    def mount(self, volume):
        def done(_, error):
            self.keep(f"Mount {volume.label}", error)
            if error:
                self.tell("Could not mount", said(error))
            self.refresh()
        background(lambda: drives.mount(volume), done)

    def eject(self, drive):
        def done(_, error):
            self.keep(f"Eject {next((v.label for v in drive.volumes), drive.name)}", error)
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
        sys.setswitchinterval(0.001)  # a thread that reads a long list would hold up each picture of an animation

    def do_activate(self):
        animate_windows()
        apply_theme(config.load()["theme"])
        Gtk.Window.set_default_icon_name("stowlock")
        (self.window() or Window(self)).come_back()

    def window(self):
        return next((w for w in self.get_windows() if isinstance(w, Window)), None)


def main(arrived=False):
    if not Gtk.init_check() or not Gdk.Display.get_default():
        raise jobs.JobError("the window needs a desktop. All commands work without it")
    app = App()
    if WINDOWS:
        if not own.when_shown(lambda: GLib.idle_add(lambda: app.activate() and False)):
            return 0
        own.listen(own.LEAVE, lambda: GLib.idle_add(lambda: app.window() and app.window().exit() and False))
        if arrived:  # opened by the background program, which may not put it in front by itself
            GLib.timeout_add(600, lambda: own.lift() and False)
    return app.run(sys.argv[:1])
