"""Drive the real window with a pretend drive. Not run by pytest:

    xvfb-run -a dbus-run-session -- python3 tests/gui_check.py [SCREENSHOT_FOLDER]
"""
import os
import subprocess
import sys
import tempfile
import traceback

home = tempfile.mkdtemp(prefix="stowlock-gui-")
os.environ.update(HOME=home, XDG_CONFIG_HOME=home + "/c", XDG_STATE_HOME=home + "/s",
                  GSK_RENDERER="cairo", GTK_A11Y="none", GDK_BACKEND="x11")
if os.path.isdir(os.path.join(os.path.dirname(__file__), "..", "src")) and "--installed" not in sys.argv:
    sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "src"))

from stowlock import config, daemon, drives, jobs, security  # noqa: E402
from stowlock.gui import app as gui  # noqa: E402
from stowlock.opal import recovery  # noqa: E402
from gi.repository import GLib, Gtk  # noqa: E402

shots = next((a for a in sys.argv[1:] if not a.startswith("-")), None)
docs, usb = home + "/Documents", home + "/usb"
os.makedirs(docs + "/Tom & <b>Jerry</b>")
os.makedirs(usb)
with open(docs + "/Tom & <b>Jerry</b>/note.txt", "w") as f:
    f.write("first")
with open(os.fsencode(docs) + b"/not-text-\xff.txt", "w") as f:
    f.write("odd name")
volume = drives.Volume("/dev/sdx1", "U-1", "Photos & <Docs>", "exfat", 2 * 10**12, 10**12, usb)
drives.external = lambda: [drives.Drive("/dev/sdx", "Seagate One Touch HDD", "x", 2 * 10**12, True, [volume])]
os.path.ismount = lambda p: p == usb
daemon.service_state = lambda: "inactive"
daemon.service_switch = lambda on: None
gui.usual_folders = lambda: [docs]
asked = []
security.request = lambda action, device, **extra: asked.append((action, extra)) or dict(
    supported=True, locking_enabled=True, locked=False, tested=False)

failures = []


def caught(*error):
    failures.append("".join(traceback.format_exception(*error)))
    print(failures[-1], file=sys.stderr, flush=True)


sys.excepthook = caught
app = gui.App()


def walk(widget):
    yield widget
    child = widget.get_first_child()
    while child:
        yield from walk(child)
        child = child.get_next_sibling()


def press(label, root=None):
    for widget in walk(root or app.get_active_window().pages[-1]):
        if isinstance(widget, Gtk.Button) and widget.get_label() == label:
            widget.emit("clicked")
            return
    raise AssertionError(f"no button {label!r}")


def dialog():
    return [w for w in Gtk.Window.list_toplevels() if w.get_transient_for() and w.get_visible()][-1]


def shoot(name):
    if shots:
        os.makedirs(shots, exist_ok=True)
        subprocess.run(["import", "-window", "root", f"{shots}/{name}.png"], check=True)


def script():
    window = app.get_active_window()
    yield 1200
    assert isinstance(window.pages[-1], gui.SetupPage), "setup opens on first start"
    shoot("1-setup")
    page = window.pages[-1]
    page.name.entry.set_text("Asha & Co")
    page.email.entry.set_text("wrong")
    press("Finish")
    yield 300
    shoot("2-message")
    press("OK", dialog())
    page.email.entry.set_text("")
    page.mirror.switch.set_active(True)
    press("Finish")
    yield 1500
    assert [j["name"] for j in config.load()["jobs"]] == ["My backup", "Mirror"]
    assert not window.running and len(config.history()) == 2, config.history()
    assert all(r["ok"] and not r["problems"] for r in config.history()), config.history()
    shoot("3-home")
    for kind in (gui.NewBackupPage, gui.MirrorPage, gui.NewSyncPage, gui.ImportPage, gui.SecurityPage):
        window.open(kind)
        yield 400
        shoot("4-" + kind.__name__)
        if kind is gui.SecurityPage:
            press("Unlock")
            yield 300
            box = dialog()
            shoot("5-password")
            next(w for w in walk(box) if isinstance(w, Gtk.PasswordEntry)).set_text("secret")
            press("Unlock", box)
            yield 300
            assert asked == [("unlock", {"password": "secret"})], asked
            press("OK", dialog())
            for typed, sent in (("nonsense", 1), (recovery.new(), 2)):
                press("Use recovery code")
                yield 300
                box = dialog()
                shoot("5-recover")
                fields = [w for w in walk(box) if isinstance(w, Gtk.PasswordEntry)]
                for field, text in zip(fields, (typed, "new one", "new one")):
                    field.set_text(text)
                press("Recover", box)
                yield 300
                assert len(asked) == sent, asked
                press("OK", dialog())
                yield 200
            assert asked[1] == ("recover", {"recovery_code": recovery.parse(typed), "new_password": "new one"})
        window.pop()
    with open(docs + "/Tom & <b>Jerry</b>/note.txt", "w") as f:
        f.write("second version")
    window.run_job(jobs.get("My backup"))
    yield 1500
    window.open(gui.RestorePage)
    yield 600
    window.push(gui.RestoreVersionPage(window, jobs.backup_sets()[0]))
    yield 600
    page = window.pages[-1]
    assert len(page.runs) == 2 and len(page.names) == 2, (page.runs, page.names)
    page.version.set_selected(1)
    yield 500
    page.search.entry.set_text("note")
    yield 200
    assert len(page.rows) == 1
    page.ticked.add(page.names[0] if "note" in page.names[0] else page.names[1])
    shoot("6-restore")
    page.start(home + "/out")
    yield 800
    with open(home + "/out/Documents/Tom & <b>Jerry</b>/note.txt") as f:
        assert f.read() == "first"
    assert len(window.pages) == 1
    window.remove_job(jobs.get("Mirror"))
    yield 300
    press("Remove", dialog())
    yield 500
    assert len(config.load()["jobs"]) == 1


def start(_):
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


app.connect_after("activate", start)
GLib.timeout_add_seconds(50, lambda: failures.append("timed out") or app.quit())
app.run([])
print("\n".join(failures) or "window check passed")
sys.exit(bool(failures))
