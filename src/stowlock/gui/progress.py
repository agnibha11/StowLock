"""The small window with a progress bar that appears during a backup."""
import json
import os
import sys
import threading
import time

from ..popup import NO_WINDOW

try:
    from .widgets import Adw, GLib, Gtk, apply_theme, button, clean, logo
except (ImportError, ValueError):
    if __name__ == "__main__":
        sys.exit(NO_WINDOW)
    raise

from .. import config  # noqa: E402
from ..cli import size  # noqa: E402


def time_left(seconds):
    if seconds < 60:
        return "less than a minute left"
    minutes = round(seconds / 60)
    if minutes < 60:
        return f"about {minutes} min left"
    return f"about {minutes // 60} h {minutes % 60} min left"


class ProgressWindow(Adw.Window):
    def __init__(self, name, drive, **properties):
        super().__init__(title="StowLock", default_width=420, resizable=False, **properties)
        self.started = None
        self.heading = Gtk.Label(label=clean(f"Backing up {name}"), wrap=True, xalign=0)
        self.heading.add_css_class("title-3")
        self.bar = Gtk.ProgressBar(show_text=True, text="")
        self.bar.update_property([Gtk.AccessibleProperty.LABEL], ["Backup progress"])
        self.amount = Gtk.Label(label=clean(f"Looking through your folders for changes on {drive}"),
                                wrap=True, xalign=0)
        self.file = Gtk.Label(label="", xalign=0, ellipsize=2, max_width_chars=44)  # 2: in the middle
        self.file.add_css_class("dim-label")
        self.close_button = button("Hide", run=self.close)
        self.close_button.set_halign(Gtk.Align.END)
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=12, margin_top=6, margin_bottom=18,
                      margin_start=18, margin_end=18)
        top = Gtk.Box(spacing=12)
        top.append(logo(40))
        top.append(self.heading)
        for item in (top, self.bar, self.amount, self.file, self.close_button):
            box.append(item)
        whole = Gtk.Box(orientation=Gtk.Orientation.VERTICAL)
        whole.append(Adw.HeaderBar(css_classes=["flat"]))
        whole.append(box)
        self.set_content(whole)
        self.name, self.drive, self.phase = name, drive, "look"
        self.timer = GLib.timeout_add(120, self._pulse)

    def _pulse(self):
        if self.phase != "look":
            return False
        self.bar.pulse()
        return True

    def update(self, state):
        self.phase = state["phase"]
        if self.phase == "copy":
            done, total = state["done"], state["total"]
            share = min(1.0, done / total) if total else state["number"] / max(1, state["count"])
            self.bar.set_fraction(share)
            self.bar.set_text(f"{int(share * 100)}%")
            text = (f"File {state['number']:,} of {state['count']:,} to {self.drive} · "
                    f"{size(done)} of {size(total)}")
            now = time.monotonic()
            self.started = self.started or (now, done)
            spent, moved = now - self.started[0], done - self.started[1]
            if spent > 5 and moved > 0:
                text += " · " + time_left((total - done) * spent / moved)
            self.amount.set_label(clean(text))
            self.file.set_label(clean(state["name"]))
        elif self.phase == "done":
            if state["ok"]:
                self.bar.set_fraction(1)
                self.bar.set_text("100%")
            else:
                self.bar.set_text("Stopped")
            self.heading.set_label(clean(f"Backup complete: {self.name}" if state["ok"]
                                         else f"Backup did not finish: {self.name}"))
            self.amount.set_label(clean(state["text"]))
            self.file.set_visible(False)
            self.close_button.set_label("Close")
            self.close_button.add_css_class("suggested-action")


def main(name, drive):
    if not Gtk.init_check():
        return NO_WINDOW
    Adw.init()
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
        GLib.idle_add(lambda: window.phase != "done" and loop.quit())
    threading.Thread(target=listen, daemon=True).start()
    window.present()
    loop.run()
    return 0


if __name__ == "__main__":
    code = main(*sys.argv[1:3])
    sys.stdout.flush()
    os._exit(code)  # the reader thread may still hold standard input
