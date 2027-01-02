"""How far a backup is: in a small window of its own, or at the bottom of the main window."""
import json
import os
import subprocess
import sys
import threading
import time

from .. import popup, status
from ..popup import NO_WINDOW, TimeLeft

try:
    from .widgets import (NO_HYPHENS, SWITCH, Adw, Gdk, GLib, Gtk, Loader, Pango, Smooth, animate_windows, apply_theme,
                          button, clean, later, name_for_screen_readers)
except (ImportError, ValueError):
    if __name__ == "__main__":
        sys.exit(NO_WINDOW)
    raise

from .. import config  # noqa: E402
from ..cli import size  # noqa: E402
from ..system import WINDOWS, command  # noqa: E402


def time_left(seconds):
    if seconds < 60:
        return "less than a minute left"
    minutes = round(seconds / 60)
    if minutes < 60:
        return f"about {minutes} min left"
    return f"about {minutes // 60} h {minutes % 60} min left"


WAITS = {"look": "Looking for changes", "check": "Checking earlier copies"}


class Meter(Gtk.Box):
    """A bar with the numbers of one backup under it."""

    def __init__(self, name, drive, spacing=12, doing="Backing up"):
        super().__init__(orientation=Gtk.Orientation.VERTICAL, spacing=spacing)
        self.name, self.phase = name, ""
        self.drive = f"from {drive}" if doing == "Restoring" else f"to {drive}"
        long = dict(wrap=True, wrap_mode=Pango.WrapMode.WORD_CHAR, xalign=0,  # also a name without any space
                    attributes=NO_HYPHENS)
        self.heading = Gtk.Label(label=clean(f"{doing} {name}"), **long)
        self.bar = Gtk.ProgressBar(show_text=True, text="", pulse_step=0.02)
        name_for_screen_readers(self.bar, "Backup progress")
        self.smooth = Smooth(self.bar)
        self.amount = Gtk.Label(**long)
        self.file = Gtk.Label(label="", xalign=0, ellipsize=Pango.EllipsizeMode.MIDDLE, max_width_chars=44)
        self.file.add_css_class("dim-label")
        for item in (self.bar, self.amount, self.file):
            self.append(item)
        self._wait("look")

    def _wait(self, phase):
        """While it is not known how long something takes."""
        self.phase, self.left = phase, TimeLeft()
        self.smooth.stop()
        self.amount.set_label(WAITS[phase])
        for text in (self.bar.set_text, self.file.set_label):
            text("")
        GLib.timeout_add(25, self._pulse, phase)

    def _pulse(self, phase):
        if self.phase != phase:
            return False
        self.bar.pulse()
        return True

    def update(self, state):
        before, self.phase = self.phase, state["phase"]
        if self.phase in WAITS and self.phase != before:
            self._wait(self.phase)  # also once more, if the folders have changed
        if self.phase != "copy":
            return
        done, total = state["done"], state["total"]
        share = min(1.0, done / total) if total else state["number"] / max(1, state["count"])
        self.smooth.to(share)
        self.bar.set_text(f"{int(share * 100)}%")
        text = (f"File {state['number']:,} of {state['count']:,} {self.drive} · "
                f"{size(done)} of {size(total)}")
        seconds = self.left.update(state, time.monotonic())
        if seconds is not None:
            text += " · " + time_left(seconds)
        self.amount.set_label(clean(text))
        self.file.set_label(clean(state["name"]))


class Strip(Gtk.Revealer):
    """The backups that run now, at the bottom of the main window on every page."""

    def __init__(self):
        super().__init__(transition_type=Gtk.RevealerTransitionType.SLIDE_UP, transition_duration=SWITCH)
        self.meters = {}
        self.box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=12, margin_top=10, margin_bottom=12,
                           margin_start=18, margin_end=18)
        self.set_child(Gtk.ScrolledWindow(child=self.box, hscrollbar_policy=Gtk.PolicyType.NEVER, css_classes=["strip"],
                                          propagate_natural_height=True, max_content_height=230))

    def follow(self, states):
        """states: {job: how far it is}"""
        for key in set(self.meters) - set(states):
            old = self.meters.pop(key)
            old.phase = "gone"
            if self.meters or states:
                self.box.remove(old)
            else:
                later(SWITCH, lambda: self.box.remove(old))  # it slides away with it
        for key, state in states.items():
            if key not in self.meters:
                meter = self.meters[key] = Meter(state["title"], state["drive"], 4, state.get("doing", "Backing up"))
                meter.heading.add_css_class("heading")
                meter.prepend(meter.heading)
                self.box.append(meter)
            self.meters[key].update(state)
        self.set_reveal_child(bool(states))


class ProgressWindow(Adw.Window):
    def __init__(self, name, drive, **properties):
        super().__init__(title="StowLock", default_width=420, resizable=False, **properties)
        self.meter, self.logo = Meter(name, drive), Loader(44)
        self.meter.heading.add_css_class("title-3")
        self.open_button = button("Open StowLock", run=self.open)
        self.close_button = button("Hide", run=self.close)
        top = Gtk.Box(spacing=12)
        top.append(self.logo)
        top.append(self.meter.heading)
        buttons = Gtk.Box(spacing=12, halign=Gtk.Align.END)
        buttons.append(self.open_button)
        buttons.append(self.close_button)
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=12, margin_top=6, margin_bottom=18,
                      margin_start=18, margin_end=18)
        for item in (top, self.meter, buttons):
            box.append(item)
        whole = Gtk.Box(orientation=Gtk.Orientation.VERTICAL)
        whole.append(Adw.HeaderBar(css_classes=["flat"], **({"decoration_layout": ":close"} if WINDOWS else {})))
        whole.append(box)
        self.set_content(whole)
        self.add_css_class("stowlock")

    def open(self):
        """Open the main window. This one closes as soon as that one is there."""
        self.open_button.set_sensitive(False)
        later(5000, lambda: self.open_button.set_sensitive(True))
        try:
            token = Gdk.Display.get_default().get_app_launch_context().get_startup_notify_id(None, [])
        except (AttributeError, TypeError):
            token = None  # not on this desktop

        def start():
            if not popup.open_window(token):
                subprocess.Popen(command("gui"), start_new_session=True, cwd=os.path.abspath(os.sep),
                                 stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        threading.Thread(target=start, daemon=True).start()

    def update(self, state):
        meter = self.meter
        meter.update(state)
        if meter.phase != "done":
            return
        self.logo.stop()
        if state["ok"]:
            meter.smooth.to(1.0)
            meter.bar.set_text("100%")
        else:
            meter.bar.set_text("Stopped")
        meter.heading.set_label(clean(f"Backup complete: {meter.name}" if state["ok"]
                                      else f"Backup did not finish: {meter.name}"))
        meter.amount.set_label(clean(state["text"]))
        meter.file.set_visible(False)
        self.close_button.set_label("Close")
        self.close_button.add_css_class("suggested-action")


def main(name, drive):
    if not Gtk.init_check() or not Gdk.Display.get_default():  # only the first call would tell, and the import makes it
        return NO_WINDOW
    Adw.init()
    animate_windows()
    apply_theme(config.load()["theme"])
    GLib.set_prgname("io.github.agnibha11.StowLock")  # gives the window StowLock's icon
    loop = GLib.MainLoop()
    window = ProgressWindow(name, drive)
    window.connect("close-request", lambda _: loop.quit())

    def listen():
        for line in sys.stdin.buffer:
            state = json.loads(line)
            GLib.idle_add(lambda s=state: window.update(s))
        # The service went away without a result, for example at shutdown.
        GLib.idle_add(lambda: window.meter.phase != "done" and loop.quit())

    def look():
        if status.window_shown():  # the main window shows it now
            loop.quit()
        return True
    threading.Thread(target=listen, daemon=True).start()
    GLib.timeout_add(400, look)
    window.present()
    loop.run()
    return 0


def run(name, drive):
    code = main(name, drive)
    if sys.stdout:
        sys.stdout.flush()
    os._exit(code)  # the reader thread may still hold standard input


if __name__ == "__main__":
    run(*sys.argv[1:3])
