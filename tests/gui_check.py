"""Drive the real window with a pretend drive. Not run by pytest:

    xvfb-run -a dbus-run-session -- python3 tests/gui_check.py [SCREENSHOT_FOLDER]
"""
import dataclasses
import os
import subprocess
import sys
import tempfile
import time
import traceback

home = os.path.realpath(tempfile.mkdtemp(prefix="stowlock-gui-"))  # without the short names of Windows
os.environ.update(HOME=home, XDG_CONFIG_HOME=home + "/c", XDG_STATE_HOME=home + "/s",
                  GTK_A11Y="none")
WINDOWS = os.name == "nt"
if not WINDOWS:
    os.environ.update(GDK_BACKEND="x11", GSK_RENDERER="cairo")
if os.path.isdir(os.path.join(os.path.dirname(__file__), "..", "src")) and "--installed" not in sys.argv:
    sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "src"))

from stowlock import config, daemon, drives, jobs, popup, security, status  # noqa: E402
from stowlock.gui import app as gui  # noqa: E402
from stowlock.gui.progress import ProgressWindow  # noqa: E402
from stowlock.opal import recovery  # noqa: E402
from gi.repository import GdkPixbuf, GLib, Gtk  # noqa: E402

shots = next((a for a in sys.argv[1:] if not a.startswith("-")), None)
docs, usb = os.path.join(home, "Documents"), os.path.join(home, "usb")
INNER = "/Tom & Jerry" if WINDOWS else "/Tom & <b>Jerry</b>"
os.makedirs(docs + INNER)
os.makedirs(usb)
with open(docs + INNER + "/note.txt", "w") as f:
    f.write("first")
with open(docs + "/odd.txt" if WINDOWS else os.fsencode(docs) + b"/not-text-\xff.txt", "w") as f:
    f.write("odd name")
volume = drives.Volume("/dev/sdx1", "U-1", "Photos & <Docs>", "exfat", 2 * 10**12, 10**12, usb)
drives.external = lambda: [drives.Drive("/dev/sdx", "Seagate One Touch HDD", "x", 2 * 10**12, True, [volume])]
os.path.ismount = lambda p: p == usb
if WINDOWS:
    drives.condition = lambda v: ""  # it is only a folder
    os.environ["PYTHONPATH"] = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "src")
daemon.service_state = lambda: "inactive"
daemon.service_switch = lambda on: None
gui.usual_folders = lambda: [docs]
asked = []
HEALTH = {"state": "warning", "notes": ["8 damaged sectors replaced"], "temperature": 34, "hours": 5120}
gui.prepare.shutil = type("", (), {"which": staticmethod(lambda *a, **k: "/bin/true")})
serials = []
security.request = lambda action, device, serial="", **extra: serials.append(serial) or asked.append((action, extra)) or (HEALTH if action == "health" else dict(
    supported=True, locking_enabled=True, locked=False, tested=False))

strong = "correct horse battery staple"
failures = []


def caught(*error):
    failures.append("".join(traceback.format_exception(*error)))
    print(failures[-1], file=sys.stderr, flush=True)


sys.excepthook = caught
app = gui.App()


def missing_icons():
    """A name that the icon theme does not know shows an empty sheet of paper, and nothing else says so."""
    import re
    from gi.repository import Gdk
    theme, used = Gtk.IconTheme.get_for_display(Gdk.Display.get_default()), set()
    for name in ("app", "progress", "widgets"):
        with open(os.path.join(os.path.dirname(gui.__file__), name + ".py"), encoding="utf-8") as file:
            used |= set(re.findall(r'"([a-z-]+-symbolic)"', file.read()))
    return sorted(name for name in used if not theme.has_icon(name))


def walk(widget):
    yield widget
    child = widget.get_first_child()
    while child:
        yield from walk(child)
        child = child.get_next_sibling()


def press(label, root=None):
    root = root or app.get_active_window().pages[-1]
    for widget in walk(getattr(root, "body", root)):  # not the rows that are just fading out
        if isinstance(widget, Gtk.Button) and widget.get_label() == label:
            widget.emit("clicked")
            return
    raise AssertionError(f"no button {label!r}")


def picture(widget):
    end = time.monotonic() + 5
    while True:
        snapshot = Gtk.Snapshot()
        Gtk.WidgetPaintable.new(widget).snapshot(snapshot, widget.get_width(), widget.get_height())
        node = snapshot.to_node()
        if node or time.monotonic() > end:
            return widget.get_native().get_renderer().render_texture(node, None)
        GLib.MainContext.default().iteration(True)  # it is empty until a changed window is laid out again


def painted(widget):
    """The colour really drawn near the left edge of a widget."""
    if Gtk.get_minor_version() < 8:  # Ubuntu 22.04's Python bindings crash on render nodes
        color = widget.get_style_context().lookup_color("accent_bg_color")[1]
        return "#" + "".join(f"{round(part * 255):02x}" for part in (color.red, color.green, color.blue))
    picture(widget).save_to_png(home + "/widget.png")
    image = GdkPixbuf.Pixbuf.new_from_file(home + "/widget.png")
    at = image.get_height() // 2 * image.get_rowstride() + 5 * image.get_n_channels()
    return "#" + bytes(image.get_pixels()[at:at + 3]).hex()


def dialog():
    return [w for w in Gtk.Window.list_toplevels() if w.get_modal() and w.get_visible()][-1]


def ready_to_type(box):
    """The cursor is in the first field of a question."""
    first = next(w for w in walk(box) if isinstance(w, (Gtk.PasswordEntry, Gtk.Entry)))
    assert box.get_focus() and box.get_focus().is_ancestor(first), (box.get_title(), box.get_focus())


def stays_open(box, texts, words):
    """A typing mistake is explained in the question itself, which keeps what was typed."""
    assert dialog() is box, "the question stays open"
    assert [w.get_text() for w in walk(box) if isinstance(w, (Gtk.PasswordEntry, Gtk.Entry))] == list(texts)
    shown, = (w.get_label() for w in walk(box) if isinstance(w, Gtk.Label) and w.has_css_class("error") and w.get_mapped())
    assert words in shown, shown
    press("Cancel", box)


def shown_windows():
    return [w for w in Gtk.Window.list_toplevels() if w.get_visible()]


def tip(text):
    """The button with this tooltip on the home page, or None."""
    return next((w for w in walk(app.get_active_window().home.body) if isinstance(w, Gtk.Button)
                 and w.get_tooltip_text() == text), None)


def subtitle(title, page):
    return next(w.get_subtitle() for w in walk(page.body) if isinstance(w, gui.Adw.ActionRow) and w.get_title() == title)


def until(ready, tries=60):
    """Wait for something that takes longer on a busy computer."""
    for _ in range(tries):
        if ready():
            return
        yield 200
    raise AssertionError("waited too long")


def shoot(name):
    if shots:
        os.makedirs(shots, exist_ok=True)
        if WINDOWS:
            for number, window in enumerate(w for w in Gtk.Window.list_toplevels() if w.get_mapped()):
                picture(window).save_to_png(f"{shots}/{name}{number or ''}.png")
            return
        subprocess.run(["import", "-window", "root", f"{shots}/{name}.png"], check=True)


def script():
    window = app.get_active_window()
    yield 700
    shoot("0-start")
    yield 1100
    assert isinstance(window.pages[-1], gui.SetupPage), "setup opens on first start"
    assert window.stack.get_visible_child() is window.pages[-1], "the logo makes way"
    assert not missing_icons(), missing_icons()
    shoot("1-setup")
    page = window.pages[-1]
    page.name.entry.set_text("Asha & Co")
    page.email.entry.set_text("wrong")
    press("Finish")
    yield 300
    shoot("2-message")
    assert dialog().get_focus().get_label() == "OK"
    press("OK", dialog())
    page.email.entry.set_text("")
    page.sync.switch.set_active(True)
    press("Finish")
    yield 1500
    for _ in range(100):  # a busy disk needs longer
        if len(config.history()) == 2 and not window.running:
            break
        yield 300
    assert [j["name"] for j in config.load()["jobs"]] == ["My backup", "My sync"]
    assert not window.running and len(config.history()) == 2, config.history()
    assert all(r["ok"] and not r["problems"] for r in config.history()), config.history()
    assert jobs.get("My backup")["schedule"] == jobs.schedule("daily", "18:00", connect=True), jobs.get("My backup")
    assert jobs.get("My backup")["keep"] == 15
    assert shown_windows() == [window], "the main window shows the progress itself"
    yield from until(lambda: not window.strip.get_reveal_child())
    shoot("3-home")
    style = gui.Adw.StyleManager.get_default()
    for choice, name in ((2, "dark"), (1, "light"), (2, "dark"), (0, "system")):
        theme, = (w for w in walk(window.home.body) if isinstance(w, gui.Adw.ComboRow) and w.get_title() == "Theme")
        theme.set_selected(choice)
        yield 500
        assert config.load()["theme"] == name
        assert name == "system" or style.get_dark() == (name == "dark"), name
        shoot("3-" + name)
    if WINDOWS:
        yield from movement(window)
    window.open(gui.NewBackupPage)
    yield 500
    times = window.pages[-1].times
    assert times.connect.get_active() and times.every.get_title() == "Frequency"
    texts = [times.every.get_model().get_string(n) for n in range(times.every.get_model().get_n_items())]
    assert texts == ["Every 10 minutes", "Every 30 minutes", "Every hour", "Every day", "Every week", "Every month",
                     "No schedule"], texts
    for number, rows in ((0, (False, False)), (3, (True, False)), (4, (True, True)), (6, (False, False))):
        times.every.set_selected(number)
        assert (times.at.get_visible(), times.day.get_visible()) == rows, number
    times.every.set_selected(0)
    yield 400
    shoot("3-new-plan")
    assert times.plan() == jobs.schedule("10min", connect=True)
    window.pop()
    yield 400
    window.drives = [dataclasses.replace(window.drives[0], volumes=[dataclasses.replace(volume, uuid="U-2")])]
    window.home.fill()  # the drive was erased and has its old name again
    yield 300
    shoot("3-erased")
    assert sum("made for another drive named" in (w.get_subtitle() or "") for w in walk(window.home.body)
               if isinstance(w, gui.Adw.ActionRow)) == 2
    window.refresh()
    yield 300
    for paused, name in ((True, "Pause My backup"), (False, "Resume My backup")):
        tip(name).emit("clicked")
        yield 900
        assert bool(jobs.get("My backup").get("paused")) is paused
    for name in ("My backup", "My sync"):
        next(w for w in walk(window.home.body) if isinstance(w, Gtk.Button)
             and w.get_tooltip_text() == f"Edit {name}").emit("clicked")
        yield 400
        page = window.pages[-1]
        shoot("4-edit-" + name)
        if name == "My backup":
            page.keep.number.set_value(7)
            page.times.every.set_selected(1)
            page.times.connect.switch.set_active(False)
        press("Save", page)
        yield 600
        assert len(window.pages) == 1
    assert jobs.get("My backup")["keep"] == 7 and jobs.get("My backup")["schedule"] == jobs.schedule("30min")
    assert "Backup, every 30 minutes · " in subtitle("My backup", window.home), subtitle("My backup", window.home)
    for lines, length in ((30, 250), (30, 30), (1, 250)):  # the button to close a message stays on the screen
        window.tell("Not handled", "\n".join("x" * length + f"{n}: another program is using this file" for n in range(lines)))
        yield 400
        shoot(f"4-message-{lines}-{length}")
        assert 200 < dialog().get_height() < 600 and 250 < dialog().get_width() < 600, (
            lines, length, dialog().get_width(), dialog().get_height())
        press("OK", dialog())
        yield 300
    yield from during_a_run(window)
    yield from reports(window)
    bar = ProgressWindow("x" * 120, "y" * 120, transient_for=window)
    bar.present()
    copy = {"phase": "copy", "done": 1, "total": 2, "number": 1, "count": 2, "name": "a"}
    for state, percent, text in ((copy, "50%", "File 1 of 2"), ({"phase": "look"}, "", "Looking for changes"),
                                 (copy, "50%", "File 1 of 2")):  # it starts over when the folders change
        bar.update(state)
        yield 700
        assert bar.meter.bar.get_text() == percent and bar.meter.amount.get_label().startswith(text), text
    assert bar.meter.bar.get_fraction() == 0.5
    bar.update({"phase": "done", "ok": False, "text": "z" * 600})
    for _ in range(20):  # a busy computer with an older GTK takes longer
        yield 400
        if bar.get_width():
            break
    shoot("4-message-progress")
    assert 300 < bar.get_width() < 600 > bar.get_height(), (bar.get_width(), bar.get_height())
    bar.close()
    yield 300
    press("Health")
    yield 400
    shoot("5-health")
    assert asked.pop() == ("health", {})
    press("OK", dialog())
    yield 300
    for kind in (gui.NewBackupPage, gui.NewSyncPage, gui.ImportPage, gui.SecurityPage):
        window.open(kind)
        yield 400
        shoot("4-" + kind.__name__)
        if kind is gui.SecurityPage:
            unlock = next(w for w in walk(window.pages[-1]) if isinstance(w, Gtk.Button) and w.get_label() == "Unlock")
            for theme in ("dark", "light"):
                window.switch_theme(theme)
                yield 500
                red, green, blue = bytes.fromhex(painted(unlock)[1:])
                assert blue > 110 and blue - red > 60 and green < blue, (theme, painted(unlock))
                shoot("4-security-" + theme)
            if not WINDOWS:  # "Working" waits until the system has stopped asking for permission
                active, ended = [False], []
                window.is_active = lambda: active[0]
                before = len(Gtk.Window.list_toplevels())
                window.wait("Working", lambda: time.sleep(1.6), lambda *_: ended.append(1))
                yield 700
                assert len(Gtk.Window.list_toplevels()) == before
                active[0] = True
                yield 500
                assert len(Gtk.Window.list_toplevels()) == before + 1
                shoot("5-working")
                yield 900
                assert ended and len(Gtk.Window.list_toplevels()) == before
                window.wait("Working", lambda: None, lambda *_: ended.append(1))
                yield 500
                assert len(ended) == 2 and len(Gtk.Window.list_toplevels()) == before
            press("Unlock")
            yield 300
            box = dialog()
            shoot("5-password")
            ready_to_type(box)
            next(w for w in walk(box) if isinstance(w, Gtk.PasswordEntry)).set_text("secret")
            press("Unlock", box)
            yield 300
            assert asked == [("unlock", {"password": "secret"})], asked
            press("OK", dialog())
            press("Unlock")
            yield 300
            press("Unlock", dialog())
            yield 200
            stays_open(dialog(), [""], "Type the password")
            yield 200
            code = recovery.new()
            for typed, again, wrong in (("nonsense", strong, "not a complete recovery code"),
                                        (code, strong + "r", "do not match"), (code, strong, None)):
                press("Use recovery code")
                yield 300
                box = dialog()
                shoot("5-recover")
                ready_to_type(box)
                fields = [w for w in walk(box) if isinstance(w, Gtk.PasswordEntry)]
                for field, text in zip(fields, (typed, strong, again)):
                    field.set_text(text)
                press("Recover", box)
                yield 300
                assert len(asked) == (1 if wrong else 2), asked
                if wrong:
                    shoot("5-recover-mistyped")
                    stays_open(box, (typed, strong, again), wrong)
                else:
                    press("OK", dialog())
                yield 200
            assert asked[1] == ("recover", {"recovery_code": recovery.parse(typed), "new_password": strong})
            page = window.pages[-1]
            del asked[2:]
            new = strong
            for name, texts, ticked, action, sent in (
                    ("Set", ("aB3dE6g8", new, new), False, "Next", "Tick the box"),
                    ("Set", ("x" * 33, new, new), True, "Next", "secure code (SID)"),
                    ("Set", ("aB3dE6g8", "abc", "abc"), True, "Next", "too easy to guess"),
                    ("Set", ("aB3dE6g8", new, new + "s"), True, "Next", "do not match"),
                    ("Set", ("aB3dE6g8", new, new), True, "Next", ("enable", dict(sid="aB3dE6g8", password=new))),
                    ("Change", ("old", "12345678", "12345678"), True, "Change", "too easy to guess"),
                    ("Change", ("", new, new), True, "Change", "password is empty"),
                    ("Change", ("old", new, new), True, "Change", ("change", dict(password="old", new_password=new))),
                    ("Create", ("old",), True, "Next", ("recovery-code", dict(password="old"))),
                    ("Remove", ("old",), True, "Remove", ("disable", dict(password="old")))):
                press(name, page)
                yield 300
                box = dialog()
                shoot("5-password-" + name)
                ready_to_type(box)
                for field, text in zip([w for w in walk(box) if isinstance(w, Gtk.PasswordEntry)], texts):
                    field.set_text(text)
                next(w for w in walk(box) if isinstance(w, Gtk.CheckButton)).set_active(ticked)
                press(action, box)
                yield 400
                if isinstance(sent, str):
                    stays_open(box, texts, sent)
                    yield 200
                    assert not asked[2:], asked
                    continue
                if action == "Next":
                    box = dialog()
                    shoot("5-code")
                    code = next(w.get_label() for w in walk(box) if isinstance(w, Gtk.Label) and w.get_selectable()
                                and w.get_label().count("-") == 4)
                    sent[1]["recovery_code"] = code
                    last = next(w for w in walk(box) if isinstance(w, Gtk.PasswordEntry))
                    last.set_text("WRONG")
                    press("I saved it", box)
                    yield 200
                    assert dialog() is box and not asked[2:], "the code stays on the screen until it was typed"
                    last.set_text(code[-5:].lower())
                    press("I saved it", box)
                    yield 400
                press("OK", dialog())
                yield 200
                sent[1]["has_copy"] = True
                assert asked[2:] == [sent], (name, asked)
                del asked[2:]
            one, window.drives = window.drives, [drives.Drive("/dev/sdy", "SanDisk Ultra", "y", 10**10, True, [volume])]
            page.drives_changed()  # the page follows when drives are swapped while it is open
            yield 300
            shoot("5-other-drive")
            labels = [w.get_label() for w in walk(page.body) if isinstance(w, Gtk.Label)]
            assert "Not a self-encrypting drive" in labels
            assert not {"Set", "Change", "Start"} & {w.get_label() for w in walk(page.body) if isinstance(w, Gtk.Button)}
            window.drives = one
            page.fill()
            yield 300
            press("Start", page)
            yield 500
            page = window.pages[-1]
            assert isinstance(page, gui.SwitchPage)
            shoot("5-switch")
            # What it says about the files must be true at this very moment, as the next step erases them.
            locked = drives.Drive("/dev/sdx", "Seagate One Touch HDD", "x", 2 * 10**12, True, [])
            other = drives.Drive("/dev/sdx", "Seagate One Touch HDD", "y", 2 * 10**12, True, [volume])
            for there, said in (([locked], "cannot see"), ([other], "not connected"), ([], "not connected"),
                                (one, "1.0 TB is on the drive now")):
                window.drives = there
                page.drives_changed()
                assert said in page.copied.get_subtitle(), (said, page.copied.get_subtitle())
            psid = "ABCD1234EFGH5678JKLM9012NPQR3456"
            for copied, code, name, word, count in ((False, psid, "One", "", 0), (True, "short", "One", "", 0),
                                                    (True, psid, "far too long a name", "", 0),
                                                    (True, psid, "One", "erase", 0), (True, psid, "One", "ERASE", 1)):
                page.copied.switch.set_active(copied)
                page.psid.entry.set_text(code)
                page.label.entry.set_text(name)
                press("Reset the drive", page)
                yield 300
                if word:
                    shoot("5-switch-confirm")
                    ready_to_type(dialog())
                    box = dialog()
                    next(w for w in walk(box) if isinstance(w, Gtk.Entry)).set_text(word)
                    press("Erase everything", box)
                    yield 500
                    if not count:
                        stays_open(box, [word], "Type ERASE")
                        yield 200
                else:
                    press("OK", dialog())
                    yield 200
                assert len(asked) == 2 + count, (word, asked)
            assert asked.pop() == ("erase", dict(psid=psid, label="One", confirm="ERASE"))
            shoot("5-switch-ready")
            press("Set a password", page)
            yield 500
            press("Cancel", dialog())
            yield 200
            page = window.pages[-1]
            assert isinstance(page, gui.SecurityPage)
            offered = any(isinstance(w, Gtk.Button) and w.get_label() == "Forgot password?" for w in walk(page))
            assert offered == gui.google.available()  # only in a package with a key for it
            kept = []
            gui.google.available = lambda: True
            gui.google.save = lambda code, psid, serial: kept.append((code, psid, serial))
            gui.google.fetch = lambda psid, serial: kept[0][0]
            page.fill()
            yield 300
            shoot("5-google")
            psid = "ABCD1234EFGH5678JKLM9012NPQR3456"
            for name, texts, count, wrong in (
                    ("Save", (typed, psid, "1234"), 0, "PSID is 32 letters"),
                    ("Save", (typed, psid, psid[:-1] + "7"), 0, "do not match"),
                    ("Save", (typed, psid.lower(), psid), 1, None),
                    ("Forgot password?", (psid, strong, strong + "r"), 1, "do not match"),
                    ("Forgot password?", (psid, strong, strong), 1, None)):
                press(name, page)
                yield 300
                box = dialog()
                shoot("5-google-" + name.strip("?"))
                ready_to_type(box)
                for field, text in zip([w for w in walk(box) if isinstance(w, Gtk.PasswordEntry)], texts):
                    field.set_text(text)
                press("Sign in to Google", box)
                yield 400
                assert len(kept) == count, (name, kept)
                if wrong:
                    shoot("5-google-mistyped")
                    stays_open(box, texts, wrong)
                else:
                    press("OK", dialog())
                yield 200
            assert kept == [(recovery.parse(typed), psid, "x")], kept
            assert asked[2] == ("recover", {"recovery_code": recovery.parse(typed), "new_password": strong}), asked
            gui.google.forget = lambda serial: kept.append(serial) or len(kept) == 2
            for answer, text in (("Cancel", None), ("Delete", "The copy is deleted"), ("Delete", "There was no copy")):
                next(w for w in walk(page) if isinstance(w, Gtk.Button)
                     and (w.get_tooltip_text() or "").startswith("Delete the copy")).emit("clicked")
                yield 300
                press(answer, dialog())
                yield 400
                if text:
                    assert dialog().get_title().startswith(text), dialog().get_title()
                    press("OK", dialog())
                    yield 300
            assert kept[1:] == ["x", "x"], kept
        window.pop()
    with open(docs + INNER + "/note.txt", "w") as f:
        f.write("second version")
    window.run_job(jobs.get("My backup"))
    yield 1500
    for _ in range(100):
        if not window.running:
            break
        yield 300
    window.open(gui.RestorePage)
    yield 600
    window.push(gui.RestoreVersionPage(window, jobs.backup_sets()[0]))
    yield 600
    page = window.pages[-1]
    assert not page.ready or not window.stack.get_transition_running()
    yield from until(lambda: page.ready)
    assert len(page.runs) == 3 and len(page.sizes) == 122, (page.runs, page.sizes)
    assert page.whole.get_subtitle() == "122 files (142 B), to the original folders", page.whole.get_subtitle()
    shoot("6-restore")
    assert page.everything.get_sensitive() and not page.original.get_sensitive() and not page.elsewhere.get_sensitive()
    page.all.set_active(True)  # also those that the list has no room for
    assert len(page.ticked) == 122 and len(shown(page)) == 101 and page.choice() == ()
    assert shown(page)[-1].get_title() == "22 more"
    assert all(tick.get_active() for tick in page.ticks.values()) and page.chosen.get_title() == "122 files selected"
    list(page.ticks.values())[0].set_active(False)
    assert page.all.get_inconsistent() and not page.all.get_active() and len(page.choice()) == 121
    made = list(page.lines)
    page.search.entry.set_text("more/1")
    yield from until(lambda: page.ready)
    assert page.lines == made and len(shown(page)) == 11, "the rows are used again"
    assert page.all.get_active() and len(page.found) == 11, page.found  # only what the search finds
    page.all.set_active(False)
    assert len(page.ticked) == 110 and not page.all.get_inconsistent()
    page.search.entry.set_text("")
    page.all.set_active(True)
    page.all.set_active(False)
    assert not page.ticked and not page.original.get_sensitive()
    page.version.set_selected(1)
    page.lines[0][1].set_active(True)  # while the other list is read
    yield 500
    yield from until(lambda: page.ready)
    assert not page.ticked and not any(tick.get_active() for tick in page.ticks.values())
    page.search.entry.set_text("note")
    yield from until(lambda: page.ready)
    assert len(shown(page)) == 1
    page.all.set_active(True)
    yield 200
    shoot("6-restore-chosen")
    assert page.choice() == ["Documents" + INNER + "/note.txt"] and page.elsewhere.get_sensitive()
    folders, real = [], gui.choose_folder
    gui.choose_folder = lambda parent, title, run: folders.append(title) or run(home + "/out")
    press("To another folder", page)
    gui.choose_folder = real
    yield from until(lambda: not window.running)
    with open(home + "/out/Documents" + INNER + "/note.txt") as f:
        assert f.read() == "first"
    assert len(window.pages) == 1 and folders == ["Restore into"]
    window.push(gui.RestoreVersionPage(window, jobs.backup_sets()[0]))
    yield 600
    page = window.pages[-1]
    yield from until(lambda: page.ready)
    os.unlink(slow := docs + "/Slow/7")
    page.version.set_selected(1)
    yield 500
    yield from until(lambda: page.ready)
    press("Restore everything", page)
    yield 300
    shoot("6-restore-everything")
    assert dialog().get_title() == "Restore 122 files?", dialog().get_title()
    press("Restore", dialog())
    yield from until(lambda: not window.running)
    with open(docs + INNER + "/note.txt") as f:
        assert f.read() == "first" and os.path.exists(slow)
    kept, = (name for name in os.listdir(docs + INNER) if "before restore" in name)
    with open(docs + INNER + "/" + kept) as f:
        assert f.read() == "second version"
    with config.edit() as data:
        sources = next(j for j in data["jobs"] if j["name"] == "My backup")["sources"]
        taken, sources[:] = list(sources), [home]
    window.push(gui.RestoreVersionPage(window, jobs.backup_sets()[0]))
    yield 600
    page = window.pages[-1]
    yield from until(lambda: page.ready)
    shoot("6-restore-elsewhere")
    assert "not in a backup plan" in page.whole.get_subtitle() and not page.everything.get_sensitive()
    page.all.set_active(True)
    assert page.elsewhere.get_sensitive() and not page.original.get_sensitive()
    with config.edit() as data:
        next(j for j in data["jobs"] if j["name"] == "My backup")["sources"] = taken
    window.pop()
    yield 400
    service = popup.Popup("My files", "My Drive")  # the separate window of the background service
    service.report({"phase": "look"})
    assert service.process is None, "the main window is on the screen"
    window._show = lambda: None  # the small window takes the focus, which would show this one again
    window.notice.show(False)  # as if it was closed
    service = popup.Popup("My files", "My Drive")
    service.report({"phase": "look"})
    yield 2500
    service.report({"phase": "copy", "done": 1, "total": 2, "number": 1, "count": 2, "name": "a"})
    assert service.process.poll() is None, f"the progress window did not open: {service.process.poll()}"
    shoot("7-small-window")
    window.notice.show(True)
    yield from until(lambda: service.process.poll() == 0)  # it makes way for the main window
    window.notice.show(False)
    service = popup.Popup("My files", "My Drive")
    service.report({"phase": "look"})
    yield 2500
    service.finish(True, "Done")
    yield 300
    assert service.process.poll() is None, "the result must stay until it is closed"
    service.process.kill()
    service.process.wait()
    bar, calls, real = ProgressWindow("My files", "My Drive"), [], popup.open_window
    popup.open_window = lambda token=None: calls.append(token) or True
    bar.present()
    bar.update({"phase": "copy", "done": 6 * 10**9, "total": 14 * 10**9, "number": 412, "count": 968,
                "name": "Pictures/Holiday/beach.jpg"})
    yield 600
    shoot("7-small-window-copying")
    press("Open StowLock", bar)
    yield from until(lambda: calls)
    popup.open_window = real
    bar.close()
    del window._show
    window.notice.show(True)
    window.remove_job(jobs.get("My sync"))
    yield 300
    press("Remove", dialog())
    yield 500
    assert len(config.load()["jobs"]) == 1
    yield from leaving(window)


def leaving(window):
    """The X ends StowLock and its background jobs, and asks first while something is copied."""
    app.hold()  # the check itself goes on
    other = status.Note(jobs.get("My backup")["id"])
    other.write(dict(title="My backup", drive="One", phase="look"))
    yield from until(lambda: window.strip.meters)
    window.close()
    yield 400
    shoot("9-exit")
    assert dialog().get_title() == "Exit StowLock?"
    press("Cancel", dialog())
    yield 400
    assert window.get_visible() and not status.left()
    window.close()
    yield 400
    press("Exit", dialog())
    yield from until(lambda: app.window() is None)
    assert status.left() == {"U-1"} and not status.window_shown()
    other.close()
    app.activate()  # as from the list of apps
    yield 1500
    assert app.window() and app.window() is not window and not status.left()
    app.window().close()  # nothing is being copied
    yield from until(lambda: app.window() is None)
    assert status.left() == {"U-1"} and not shown_windows(), shown_windows()


def during_a_run(window):
    """Everything that can be done with a plan while it copies."""
    slow, real = os.path.join(docs, "Slow"), jobs._watched
    more = os.path.join(home, "More")
    for folder in (slow, more):
        os.makedirs(folder)
        for n in range(60):
            with open(f"{folder}/{n}", "w") as f:
                f.write("x")

    def watched(job, *calls):
        report = real(job, *calls)
        return lambda *args: time.sleep(0.05) or report(*args)
    jobs._watched = watched
    window.run_job(jobs.get("My backup"))
    yield from until(lambda: window.strip.get_reveal_child() and tip("Pause My backup"))
    yield 900
    shoot("3-strip")
    meter, = window.strip.meters.values()
    assert meter.heading.get_label() == "Backing up My backup" and meter.get_mapped(), meter.heading.get_label()
    assert meter.phase == "copy" and " to Photos & <Docs> · " in meter.amount.get_label(), meter.amount.get_label()
    assert shown_windows() == [window], "no second window"
    assert tip("Edit My backup") and tip("Remove My backup")
    window.open(gui.NewSyncPage)
    yield 500
    assert meter.get_mapped(), "it stays on the screen on every page"
    shoot("3-strip-other-page")
    window.pop()
    tip("Pause My backup").emit("clicked")
    yield from until(lambda: not window.running and tip("Resume My backup"))
    assert shown_windows() == [window] and not window.strip.get_reveal_child(), "a pause is no error"
    job = jobs.get("My backup")
    assert job["paused"] and job["halted"] and config.history()[0]["note"] == "Paused"
    shoot("3-paused")
    tip("Resume My backup").emit("clicked")
    yield from until(lambda: window.strip.meters and tip("Edit My backup") and tip("Pause My backup"))
    tip("Edit My backup").emit("clicked")
    yield 400
    page = window.pages[-1]
    page.folders._add(more)
    press("Save", page)
    yield from until(lambda: not window.running, 200)
    assert shown_windows() == [window] and len(window.pages) == 1
    done, job = config.history()[0], jobs.get("My backup")
    assert done["ok"] and "note" not in done and job["sources"][-1] == more and not job["paused"], done
    newest = jobs.backup_sets()[0]
    assert sum(name.startswith(("More/", "Documents/Slow/")) for name in newest["store"].files(newest["runs"][-1])) == 120
    extra = jobs.add_backup("Extra", [slow], volume, jobs.schedule("manual"))
    window.run_job(extra)
    yield from until(lambda: window.strip.meters and tip("Remove Extra") and tip("Pause Extra"))  # also without a schedule
    tip("Remove Extra").emit("clicked")
    yield 300
    assert "The copy in progress stops" in [w.get_label() for w in walk(dialog()) if isinstance(w, Gtk.Label)][1]
    press("Remove", dialog())
    yield from until(lambda: not window.running and not tip("Remove Extra"))
    assert shown_windows() == [window] and config.history()[0]["note"] == "Stopped, as the job was removed"
    jobs._watched = real
    yield from until(lambda: not window.strip.meters)

    other = status.Note(jobs.get("My backup")["id"])  # the background program runs it
    state = dict(title="My backup", drive="One", phase="look")
    other.write(state)
    yield from until(lambda: window.strip.meters and tip("Pause My backup"))
    meter, = window.strip.meters.values()
    other.write({**state, "phase": "copy", "done": 6 * 10**9, "total": 14 * 10**9, "number": 412, "count": 968,
                 "name": "Pictures/Holiday/beach.jpg"})
    yield from until(lambda: meter.bar.get_text() == "42%")
    assert meter.amount.get_label().startswith("File 412 of 968 to One · 6.0 GB of 14.0 GB"), meter.amount.get_label()
    yield 600
    shoot("3-strip-background")
    config.report(jobs.get("My backup")["id"], "My backup", error=OSError(19, "the drive was unplugged"))
    other.close()
    yield from until(lambda: not window.strip.get_reveal_child() and any(
        "My backup did not finish. See Reports" in (toast.get_title() or "") for toast in window.said))
    yield 600
    assert not list(window.strip.box), "nothing is left at the bottom"
    said, other = list(window.said), status.Note(jobs.get("My backup")["id"])
    other.write({**state, "quiet": True})  # one of those every 10 minutes
    yield from until(lambda: window.strip.get_reveal_child())
    other.close()
    yield from until(lambda: not window.strip.get_reveal_child())
    yield 400
    assert set(window.said) <= set(said), "no message about it, and none about the run before"


def shown(page):
    """The rows of the restore page that can be seen."""
    return [w for w in walk(page.list) if isinstance(w, gui.Adw.ActionRow) and w.get_visible()]


def reports(window):
    """The page with what ran and what went wrong."""
    yield from until(lambda: subtitle("Reports", window.home) == "1 new problem")
    shoot("8-home")
    config.report("x", "Pictures & <More>", gui.fsops.Result(copied=3, bytes=5000, problems=[
        [f"/home/a & b/{n}.jpg", "another program is using this file"] for n in range(250)]))
    window.open(gui.ReportsPage)
    yield 600
    shoot("8-reports")
    page = window.pages[-1]
    titles = [w.get_title() for w in walk(page.body) if isinstance(w, gui.Adw.ActionRow)]
    assert titles[1:3] == ["Pictures &amp; &lt;More&gt;", "My backup"], titles
    assert "the drive was unplugged" in subtitle("My backup", page).lower()
    assert "3 files copied (5.0 kB) · 250 files with problems" in subtitle(titles[1], page), subtitle(titles[1], page)
    page.choose(True)
    yield 500
    few = [w for w in walk(page.body) if isinstance(w, gui.Adw.ActionRow)]
    assert 3 <= len(few) < len(titles)
    shoot("8-problems")
    config.report("x", "Came meanwhile", error=ValueError("something new"))
    window.refresh()
    yield from until(lambda: any(w.get_title() == "Came meanwhile" for w in walk(page.body)
                                 if isinstance(w, gui.Adw.ActionRow)))
    next(w for w in walk(page.body) if isinstance(w, gui.Adw.ActionRow) and w.get_title() == titles[1]).emit("activated")
    yield 600
    shoot("8-report")
    page = window.pages[-1]
    assert isinstance(page, gui.ReportPage)
    yield from until(lambda: any(w.get_title() == "50 more" for w in walk(page.body) if isinstance(w, gui.Adw.ActionRow)))
    press("Copy")
    got = []
    window.get_clipboard().read_text_async(None, lambda board, answer: got.append(board.read_text_finish(answer)))
    yield from until(lambda: got)
    assert got[0].startswith("StowLock ") and "Pictures & <More>" in got[0] and got[0].count("Another program") == 250
    window.pop()
    yield 400
    window.pop()
    yield from until(lambda: subtitle("Reports", window.home) == "Results and error messages")


def movement(window):
    """What GTK leaves out on Windows: gliding with the mouse wheel, and the animations of the window itself."""
    assert os.environ.get("GSK_RENDERER") == "cairo", "GTK loses time with trying what it cannot use"
    window.set_default_size(640, 420)
    window.refresh()  # the theme has just changed, and the page is built again for that
    yield 800
    view = gui.view(window.home.body)
    place, seen = view.get_vadjustment(), []
    place.connect("value-changed", lambda a: seen.append(a.get_value()))
    wheel, = (c for c in list(view.get_child().observe_controllers()) if isinstance(c, Gtk.EventControllerScroll))
    step, end = place.get_page_size() ** (2 / 3), place.get_upper() - place.get_page_size()
    assert end > 3 * step, "the page is long enough to try this"
    for turns, goal in ((1, step), (1, 2 * step), (-1, step), (-9, 0), (99, end)):
        del seen[:]
        assert wheel.emit("scroll", 0, turns)
        yield 900
        assert abs(place.get_value() - goal) < 1, (turns, goal, place.get_value())
        assert len(seen) > 5 and seen == sorted(seen, reverse=turns < 0), (turns, seen)
    assert not wheel.emit("scroll", 0, 1), "at the end, the wheel is left to others"
    assert view is gui.view(window.home.body), "still the same page"
    for _ in range(3):  # quick turns add up
        wheel.emit("scroll", 0, -1)
    yield 30
    place.set_value(5)  # as with the scroll bar, while it still glides
    yield 400
    assert place.get_value() == 5
    window.set_default_size(640, 760)
    yield 400

    import ctypes
    from stowlock.windows import frame
    marks, real, user32 = [], frame.caption, ctypes.windll.user32
    frame.caption = lambda hwnd, on: marks.append((hwnd, on)) or real(hwnd, on)
    sizes = []
    for change in (window.maximize, window.unmaximize, window.minimize, app.activate):
        del marks[:]
        change()
        yield 700
        assert [on for _, on in marks] == [True, False], (change.__name__, marks)
        hwnd, outer, inner = ctypes.c_void_p(marks[0][0]), (ctypes.c_long * 4)(), (ctypes.c_long * 4)()
        user32.GetWindowRect(hwnd, outer)
        user32.GetClientRect(hwnd, inner)
        assert not user32.GetWindowLongW(hwnd, -16) & 0x800000, "no title bar of Windows is left behind"
        away = change == window.minimize
        assert bool(user32.IsWindowVisible(hwnd)) != away, "a minimized window is not on the taskbar"
        assert bool(gui.own.tray.window) == away, "its icon next to the clock brings it back"
        assert status.window_shown() != away
        if change == window.maximize:
            area = (ctypes.c_long * 4)()
            user32.SystemParametersInfoW(0x30, 0, area, 0)
            assert outer[:] == area[:], ("it fills the screen without the taskbar", outer[:], area[:])
        if change != window.minimize:
            assert [outer[2] - outer[0], outer[3] - outer[1]] == inner[2:], (change.__name__, outer[:], inner[:])
            shadow = inner[3] - window.get_height()
            sizes.append((window.get_width(), window.get_height()))
    usual = 640, min(760, user32.GetSystemMetrics(1) - shadow)  # GTK makes no window higher than the screen
    assert sizes[0] > sizes[1] == sizes[2] == usual, (sizes, usual)
    frame.caption = real
    usual, frame.animate = frame.animate, None
    gui.animate_windows()  # the window has to open even where this does not work
    frame.animate = usual


def start(_):
    app.disconnect(begun)  # the check itself activates it again
    steps = script()

    def advance():
        try:
            if failures:
                raise AssertionError("an action failed")
            GLib.timeout_add(next(steps), advance)
        except StopIteration:
            app.quit()
        except Exception:
            failures.append(traceback.format_exc())
            shoot("failure")
            app.quit()
        return False
    advance()


begun = app.connect_after("activate", start)
GLib.timeout_add_seconds(300, lambda: failures.append("timed out") or app.quit())
app.run([])
print("\n".join(failures) or "window check passed")
sys.exit(bool(failures))
