"""Try Google recovery by hand, with your real Google account and a simulated drive.

    python3 tests/practice_google.py --client google-client.json [--serial SERIAL] [--log FILE]

The window, the security code and Google are real. The drive is simulated, its recovery
code and PSID are made up, and the real drive is never opened. Add --check to run it
without a person, against a stand-in for Google.
"""
import argparse
import os
import sys
import tempfile
import time

here = os.path.dirname(os.path.abspath(__file__))
sys.path[:0] = [os.path.join(here, "..", "src"), here]
parser = argparse.ArgumentParser()
parser.add_argument("--client", default="")
parser.add_argument("--serial", default="PRACTICE")
parser.add_argument("--log", default=os.devnull)
parser.add_argument("--check", action="store_true")
parser.add_argument("--shot", default="")
options = parser.parse_args()
if options.check:  # never on the desktop of the person at this computer
    os.environ.update(GDK_BACKEND="x11", GSK_RENDERER="cairo")

from stowlock import config, daemon, drives, google, security  # noqa: E402

private = tempfile.mkdtemp(prefix="stowlock-practice-")  # the real settings are left alone
config.config_dir = config.state_dir = lambda *_: __import__("pathlib").Path(private)

from fake_opal import FakeOpal  # noqa: E402
from stowlock.gui import app as gui  # noqa: E402
from gi.repository import GLib, Gtk  # noqa: E402
from stowlock.opal import protocol as p, recovery  # noqa: E402
from stowlock.opal.drive import OpalDrive, drive_key  # noqa: E402

PATH, PSID, CODE = "/dev/simulated", "PRACT1CE" * 4, recovery.new()
results = open(options.log, "w", encoding="utf-8")


def note(text):
    print(text, flush=True)
    print(text, file=results, flush=True)


# ---------- the simulated drive ----------
opal = FakeOpal()
setup = OpalDrive(opal)
setup.enable("a password nobody remembers")
setup.add_recovery("a password nobody remembers", CODE)
opal.power_cycle()
assert not opal.readable
drives.external = lambda: [drives.Drive(PATH, "Simulated One Touch", options.serial, 5 * 10**12, True)]
daemon.service_state = lambda: "inactive"
daemon.service_switch = lambda on: None
state = {"saved": False, "fetched": False, "done": False, "account": None}


def request(action, device, **extra):
    """The real helper code, talking to the simulated drive and to nothing else."""
    assert device == PATH
    answer = security.perform({"action": action, "device": device, **extra}, lambda _: opal,
                              lambda _: {"model": "Simulated", "serial": options.serial})
    note(f"PASS the simulated drive accepted: {action}")
    if action == "recover" and state["fetched"] and opal.readable \
            and opal.pins[p.ADMIN1] == drive_key(extra["new_password"].encode(), opal.msid) and opal.data == "files":
        gone = state["account"].remove(google.file_name(options.serial))
        note("PASS the practice copy was deleted from Google" if gone else "FAIL the practice copy is still in Google")
        note("PASS all of Google recovery works")
        state["done"] = True
        GLib.idle_add(finished)
    return answer


security.request = request

# ---------- Google ----------
if options.check:
    from fake_google import FakeGoogle
    stand_in = FakeGoogle(google, setattr)
    google.Account.__init__.__defaults__ = (stand_in.browser, 10)
else:
    google.CLIENT_ID, google.CLIENT_SECRET = google._client(options.client)
    if not google.CLIENT_ID:
        sys.exit("give your Google client file with --client")
google.available = lambda: True


class Account(google.Account):
    def __init__(self, **how):
        super().__init__(**how)
        note("PASS signed in to Google")
        state["account"] = self


def noted(name, run):
    def go(*args):
        try:
            found = run(*args)
        except Exception as error:
            note(f"PROBLEM {name}: {error}")
            raise
        state[name] = True
        note(f"PASS {name}")
        return found
    return go


google.Account = Account
google.save = noted("saved", google.save)
google.fetch = noted("fetched", google.fetch)


# ---------- the window ----------
class PracticePage(gui.SecurityPage):
    def build(self):
        group = self.group("Practice", "Nothing here reaches your real drive. 1. Press Save under Google recovery "
                           "and paste both codes. 2. Press Forgot password? and choose any new password.")
        for name, text in (("Recovery code", CODE), ("PSID", PSID)):
            item = gui.row(f"Practice {name}", text, "dialog-password-symbolic")
            item.add_suffix(gui.button("Copy", run=lambda t=text: self.get_clipboard().set(t)))
            group.add(item)
        group.add(gui.row("Simulated drive", "Unlocked, all files still there. Everything worked, so you can close "
                          "this window." if state["done"] else "Locked, and the password is forgotten",
                          "object-select-symbolic" if state["done"] else "changes-prevent-symbolic"))
        super().build()


class PracticeWindow(gui.Window):
    def pop(self):
        pass  # only the practice page is shown


def finished():
    app.get_active_window().pages[-1].fill()


def begin():
    window = app.get_active_window()
    window.set_title("StowLock practice")
    window.drives = drives.external()
    window.open(PracticePage)
    return False


config.set_profile("Practice", "")
gui.Window, gui.APP_ID = PracticeWindow, "io.github.agnibha11.StowLockPractice"
app = gui.App()


# ---------- without a person ----------
def walk(widget):
    yield widget
    child = widget.get_first_child()
    while child:
        yield from walk(child)
        child = child.get_next_sibling()


def find(root, kind, label=None):
    return [w for w in walk(root) if isinstance(w, kind) and label in (None, getattr(w, "get_label", str)())]


def dialog():
    return [w for w in Gtk.Window.list_toplevels() if w.get_modal() and w.get_visible()][-1]


def script():
    page = app.get_active_window().pages[-1]
    for name, texts in (("Save", (CODE, PSID, PSID)), ("Forgot password?", (PSID, "new one", "new one"))):
        find(page, Gtk.Button, name)[0].emit("clicked")
        yield 300
        for field, text in zip(find(dialog(), Gtk.PasswordEntry), texts):
            field.set_text(text)
        find(dialog(), Gtk.Button, "Sign in to Google")[0].emit("clicked")
        yield 2500
        find(dialog(), Gtk.Button, "OK")[0].emit("clicked")
        yield 300
    assert state["done"] and not stand_in.files
    if options.shot:
        __import__("subprocess").run(["import", "-window", "root", options.shot], check=True)
    note("practice check passed")


def step(run):
    try:
        GLib.timeout_add(next(run), lambda: step(run) and False)
    except StopIteration:
        app.quit()
    except Exception as error:
        note(f"FAIL {error!r}")
        os._exit(1)


app.connect_after("activate", lambda _: GLib.timeout_add(700, begin))
if options.check:
    app.connect_after("activate", lambda _: GLib.timeout_add(1500, lambda: step(script()) and False))
started = time.time()
app.run([sys.argv[0]])
if not options.check:
    note("finished" if state["done"] else f"closed after {time.time() - started:.0f} seconds, before the end")
