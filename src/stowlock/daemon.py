"""Background service: runs schedules, live syncs and automatic imports."""
import contextlib
import html
import os
import shutil
import signal
import subprocess
import time
from datetime import datetime, timedelta

from . import config, drives, fsops, jobs, security, status, sync
from .popup import Popup, files, open_window, result_text
from .system import WINDOWS, clean

if WINDOWS:
    from .windows import service as own
    from .windows.watch import Watcher
else:
    from .watch import Watcher

FULL_CHECK = 15 * 60   # live syncs are also fully checked this often
RETRY = 10 * 60        # wait after a failure
SETTLE = 3             # seconds of quiet before a live sync starts
BLANK, KNOWN = 4, 2    # looks at a new drive before it counts as locked; fewer if it has a password


def notify(title, text):
    title, text = clean(title), clean(text)  # Ubuntu would show nothing at all
    if WINDOWS:
        own.notify(title, text)
        return
    if shutil.which("notify-send"):
        # The desktop reads the text as markup, and names from a drive are part of it.
        subprocess.run(["notify-send", "-a", "StowLock", "-i", "stowlock", "--", title, html.escape(text, quote=False)],
                       capture_output=True, timeout=10)


class Service:
    def __init__(self, clock=time.monotonic, tell=notify, popup=Popup, show=open_window, icon=lambda on: None):
        self.clock, self.tell, self.popup, self.show, self.icon = clock, tell, popup, show, icon
        self.attached, self.blank = None, {}
        self.arrived, self.served, self.begun = {}, set(), False
        self.watchers, self.dirty, self.checked, self.retry = {}, {}, {}, {}
        self.seen = set()
        self.told = {}
        self.problem = None

    def _run(self, key, name, action):
        try:
            result = action()
        except jobs.Busy:
            return False
        except (jobs.DriveAway, jobs.Stopped):
            return False
        except sync.TooManyDeletions as error:
            self._tell_once(key, f"{name} is paused", str(error))
        except Exception as error:
            self._tell_once(key, f"{name} did not finish", fsops.tell(error))
        else:
            self.retry.pop(key, None)
            self.told.pop(key, None)
            return result
        self.retry[key] = self.clock() + RETRY
        return False

    def _tell_once(self, key, title, text):
        if self.told.get(key) != text:
            self.told[key] = text
            self.tell(title, text)

    def _drop(self, key):
        for watcher in self.watchers.pop(key, (None, ()))[1]:
            watcher.close()
        self.checked.pop(key, None)
        self.dirty.pop(key, None)

    def step(self, now=None):
        now = now or datetime.now()
        data, listing = config.load(), drives.volumes()
        ready = {v.uuid: v for v in listing if v.mount and os.path.ismount(v.mount)}
        self._protected(data)
        self._arrivals(ready, data["jobs"], now)
        active, resting = set(), status.left()
        self.icon(any(j["drive"] in set(ready) - resting for j in data["jobs"]))
        for job in data["jobs"]:
            if job["drive"] not in ready or job["drive"] in resting or job.get("paused"):
                continue
            key = job["id"]
            waiting = self.retry.get(key, 0) > self.clock()
            if job["type"] == "backup":
                connected = self._just_connected(job, now)
                if not waiting and (connected or jobs.is_due(job, now)):
                    self._backup(job, ready[job["drive"]].label, data["progress"], connected)
            elif job["live"]:
                active.add(key)
                self._live(job, ready[job["drive"]].mount, waiting)
        for key in set(self.watchers) - active:
            self._drop(key)
        for rule in data["imports"]:
            card, drive = ready.get(rule["source"]), ready.get(rule["drive"])
            if card and drive and card.uuid not in self.seen and drive.uuid not in resting:
                done = self._run("import", f"Import from {card.label}",
                                 lambda: jobs.run_import(card, drive))
                if done and done.copied:
                    self.tell("Import finished", f"{files(done.copied)} copied from {card.label}")
                if done is not False:
                    self.seen.add(card.uuid)
        self.seen &= set(ready)

    def _protected(self, data):
        """Open the window when a locked drive is plugged in, as it takes the password."""
        before, found, ours = self.attached, drives.external(), data["protected"]
        self.attached = {d.serial: d.name for d in found}
        # A locked drive appears without any files and stays that way. That also shows a password which was
        # set on another computer or system. Each look counts, as the files of an open drive take a moment.
        self.blank = {d.serial: self.blank.get(d.serial, 0 if before is not None and d.serial not in before else BLANK) + 1
                      for d in found if d.usb and not d.volumes and (d.serial in ours or security.supported(d.name))}
        new = [s for s, looks in self.blank.items() if looks == (KNOWN if s in ours else BLANK)]
        if new and data["auto_open"] and not self.show():
            self.tell(f"{self.attached[new[0]]} connected",
                      "If it is locked, open StowLock to unlock it" if WINDOWS else
                      "If it is locked, unlock it with: stowlock security unlock")

    def _arrivals(self, ready, listed, now):
        # The window may start a first backup just before it starts this program.
        early, self.begun = timedelta(minutes=0 if self.begun else 1), True
        for uuid in set(ready) - set(self.arrived):
            self.arrived[uuid] = now.replace(microsecond=0) - early
            for job in listed:
                if job["drive"] == uuid:
                    self.retry.pop(job["id"], None)  # an unplugged run goes on at once
        for uuid in set(self.arrived) - set(ready):
            del self.arrived[uuid]
            self.served -= {job["id"] for job in listed if job["drive"] == uuid}
        resting = status.left()
        if resting - set(ready):
            status.leave(resting & set(ready))  # StowLock works again at the next connection

    def _just_connected(self, job, now):
        """Once per connection, unless it was already run by hand since."""
        if not job["schedule"]["connect"] or job["id"] in self.served:
            return False
        return not jobs.done_since(job, self.arrived[job["drive"]], now)

    def _backup(self, job, label, show, connected):
        key, name = job["id"], job["name"]
        often = not connected and job["schedule"]["every"] in jobs.MINUTES  # it only speaks up about problems
        show = show and not often
        # A scheduled run, or a repeat after a failure, only shows up if it copies something.
        window = self.popup(name, label, connected and key not in self.told, lambda: self.tell(
            f"Backup started: {name}", f"Backing up to {label}. You will be told when it is complete"))
        try:
            result = self._run(key, name, lambda: jobs.run(key, quiet=often, meter=window.report if show else None,
                                                           last=job.get("last_ok"), stop=self._stop(job)))
            if result is False:
                if key in self.told:
                    window.finish(False, self.told[key])
                return
            self.served.add(key)
            window.finish(True, result_text(result))
            if not often and (connected or result.changed or result.problems):
                self.tell(f"Backup complete: {name}", result_text(result))
            elif often and result.problems:
                self._tell_once((key, "files"), f"{name} is not complete",
                                f"{files(len(result.problems))} could not be copied. See Reports in StowLock")
            if not result.problems:
                self.told.pop((key, "files"), None)
        finally:
            window.close()

    @staticmethod
    def _stop(job):
        """Ends what runs once the user exits StowLock."""
        return lambda: job["drive"] in status.left()

    def _live(self, job, mount, waiting):
        key, now = job["id"], self.clock()
        paths = job["path"], jobs.folder(job, mount)
        if key in self.watchers and (self.watchers[key][0] != paths or any(w.lost for w in self.watchers[key][1])):
            self._drop(key)
        if key not in self.watchers:
            self.watchers[key] = (paths, [Watcher(p) for p in paths if os.path.isdir(p)])
            self.dirty[key] = now - SETTLE  # first run after the drive appears
        if any([w.changed() for w in self.watchers[key][1]]):
            self.dirty[key] = now
        quiet = key in self.dirty and now - self.dirty[key] >= SETTLE
        if (quiet or now - self.checked.get(key, now) >= FULL_CHECK) and not waiting:
            self.dirty.pop(key, None)
            self.checked[key] = now
            self._run(key, job["name"], lambda: jobs.run(key, quiet=True, stop=self._stop(job)))
        self.checked.setdefault(key, now)

    def close(self):
        for key in list(self.watchers):
            self._drop(key)


def _files():
    """Changes when an update replaces StowLock's own files."""
    try:
        return os.stat(os.path.join(os.path.dirname(__file__), "__init__.py")).st_mtime_ns
    except OSError:
        return None  # it was removed


def _serve(service):
    try:
        service.step()
        service.problem = None
    except Exception as error:  # keep serving other jobs; the journal has the reason
        if str(error) != service.problem:
            service.problem = str(error)
            print(f"problem: {error}", flush=True)
            with contextlib.suppress(OSError):
                config.report("service", "Background jobs", error=error)


def main():
    if WINDOWS:
        end = own.Stop()
        if end.second:
            return 0
        own.log_to_file()
        status.leave(())
        service = Service(icon=lambda working: own.tray.show(working or own.window_open()))
        own.tray.leave = lambda: status.leave(list(service.arrived))
        while not end.wait(2):
            _serve(service)
        service.close()
        own.tray.show(False)
        end.close()
        return 0
    stop = []
    for number in (signal.SIGTERM, signal.SIGINT):
        signal.signal(number, lambda *_: stop.append(1))
    status.leave(())
    service, began = Service(), _files()
    print("StowLock service started", flush=True)
    while not stop and _files() == began:
        _serve(service)
        for _ in range(4):
            if not stop:
                time.sleep(0.5)
    service.close()
    # systemd starts it again after a failure, and then the new version runs.
    return 75 if not stop and _files() else 0


def service_command(*args):
    command = ["systemctl", "--user", *args, "stowlock.service"]
    try:
        return subprocess.run(command, capture_output=True, text=True)
    except OSError as error:  # no systemd, for example in a container
        return subprocess.CompletedProcess(command, 1, "", f"systemctl: {error.strerror}")


def service_state():
    if WINDOWS:
        return own.state()
    return service_command("is-active").stdout.strip() or "unknown"


def service_switch(on):
    if on:
        status.leave(())
    if WINDOWS:
        own.switch(on)
        return
    done = service_command(*(("enable", "--now") if on else ("disable", "--now")))
    if done.returncode:
        raise jobs.JobError("could not change the background service: " + done.stderr.strip())
