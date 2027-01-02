"""Settings, profile and history. Everything stays on this computer."""
import contextlib
import json
import os
import re
import socket
from datetime import datetime

from . import fsops, system


def _base(variable, fallback):
    usual = os.environ.get("LOCALAPPDATA") if system.WINDOWS else None
    return os.path.join(os.environ.get(variable) or usual or os.path.expanduser(fallback), "stowlock")


def config_dir():
    return _base("XDG_CONFIG_HOME", "~/.config")


def state_dir():
    return _base("XDG_STATE_HOME", "~/.local/state")


def safe_name(text, fallback="Item"):
    """A folder name that every common drive format accepts."""
    text = re.sub(r'[<>:"/\\|?*\x00-\x1f]', "-", text).strip(" .")
    text = text[:80].rstrip(" .") or fallback
    # Windows keeps these names for devices, with or without an ending.
    return f"_{text}" if re.match(r"(con|prn|aux|nul|com\d|lpt\d)(\.|$)", text, re.I) else text


def _path():
    return os.path.join(config_dir(), "config.json")


def _read():
    """The settings, or their second copy when a failing disk or a power cut has damaged them."""
    for path in (_path(), _path() + ".copy"):
        try:
            with system.patient(lambda: open(path, encoding="utf-8")) as file:
                data = json.load(file)
            if isinstance(data, dict):
                return data
        except FileNotFoundError:
            break  # StowLock is new here
        except ValueError:
            pass
    return {}


def load():
    data = _read()
    data.setdefault("profile", None)
    # Windows and Ubuntu on one computer often share its name, but never their backups.
    data.setdefault("computer", f"{safe_name(socket.gethostname(), 'Computer')} "
                                f"({'Windows' if system.WINDOWS else 'Ubuntu'})")
    data.setdefault("jobs", [])
    for plan in (job["schedule"] for job in data["jobs"] if "schedule" in job):
        if plan["every"] == "connect":  # it was one of the frequencies until version 0.7.1
            plan.update(every="manual", connect=True)
        plan.setdefault("connect", False)
    data.setdefault("imports", [])
    data.setdefault("progress", True)
    data.setdefault("theme", "system")
    data.setdefault("protected", [])  # serial numbers of password-protected drives
    data.setdefault("auto_open", True)
    data.setdefault("keep_awake", True)
    data.setdefault("reports_seen", None)  # the newest report when they were last looked at
    return data


@contextlib.contextmanager
def edit():
    """Change the settings safely even if the window and a command run together."""
    os.makedirs(config_dir(), mode=0o700, exist_ok=True)
    with open(os.path.join(config_dir(), ".lock"), "w") as lock:
        system.lock(lock)
        data = load()
        yield data
        temp = _path() + ".new"
        for path in (_path(), _path() + ".copy"):
            with open(temp, "w", encoding="utf-8", opener=lambda p, f: os.open(p, f, 0o600)) as file:
                json.dump(data, file, indent=2, ensure_ascii=False)
                file.flush()
                os.fsync(file.fileno())
            system.patient(os.replace, temp, path)


def set_profile(name, email=""):
    name, email = name.strip(), email.strip()
    if not name:
        raise ValueError("please enter a name")
    if email and not re.fullmatch(r"[^@\s]+@[^@\s]+\.[^@\s]+", email):
        raise ValueError("that email address does not look right")
    with edit() as data:
        data["profile"] = {"name": name, "email": email}


def _plain(text):
    """Text from a drive, as a window, a terminal and a settings file can take it."""
    return "".join(c if c.isprintable() else "?" for c in str(text)[:200])


def _card(mount, name=".profile.json"):
    return os.path.join(mount, "StowLock", name)


def _old_card(mount):  # until 0.8.0, which another computer may still have
    return _card(mount, "profile.json")


def leave_card(mount):
    """Keep the profile on a drive, so that StowLock on another system knows its owner."""
    data = load()
    if not data["profile"]:
        return
    found, old = _read_card(_card(mount)), _read_card(_old_card(mount))
    known = {name for card in (found, old) if card for name in card["computers"]}
    card = {**data["profile"], "computers": sorted({*known, data["computer"]})}
    if card != found:
        fsops.make_folder(mount, os.path.dirname(_card(mount)))
    with fsops.Folder(mount, "StowLock") as folder:
        if card != found:
            fsops.save(folder.at(".profile.json"), json.dumps(card, indent=2).encode())
        fsops.hide(folder.at(".profile.json"))
        if old:
            fsops.remove(folder.at("profile.json"))


def read_card(mount):
    """{"name", "email", "computers"} from a drive, or None."""
    return _read_card(_card(mount)) or _read_card(_old_card(mount))


def _read_card(path):
    try:
        found = json.loads(fsops.load(path, 20_000))
        return {"name": _plain(found["name"]), "email": _plain(found["email"]),
                "computers": [_plain(c) for c in found["computers"][:50]]}
    except (OSError, ValueError, KeyError, TypeError):
        return None


def log(record):
    os.makedirs(state_dir(), mode=0o700, exist_ok=True)
    path = os.path.join(state_dir(), "history.jsonl")
    with open(path, "a", encoding="utf-8", errors="backslashreplace") as file:
        file.write(json.dumps(record) + "\n")
    if os.path.getsize(path) > 4_000_000:
        keep = history(2000)
        with open(path + ".new", "w", encoding="utf-8") as file:
            file.writelines(json.dumps(r) + "\n" for r in reversed(keep))
        system.patient(os.replace, path + ".new", path)


def report(kind, name, result=None, error=None, note=None):
    """Keep what came of something for the reports. note says why it ended early without an error."""
    log({"time": datetime.now().isoformat(timespec="seconds"), "job": kind, "name": name, "ok": error is None,
         "error": error and fsops.tell(error), **({"note": note} if note else {}), **(result or fsops.Result()).as_dict()})


def history(limit=50, job=None):
    """Newest first."""
    records = []
    try:
        with open(os.path.join(state_dir(), "history.jsonl"), encoding="utf-8", errors="replace") as file:
            for line in file:
                try:
                    records += [r for r in [json.loads(line)] if isinstance(r, dict)]
                except (ValueError, RecursionError):
                    continue  # a half-written line after a power cut
    except FileNotFoundError:
        pass
    return [r for r in reversed(records) if job is None or r.get("job") == job][:limit]
