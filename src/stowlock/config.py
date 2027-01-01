"""Settings, profile and history. Everything stays on this computer."""
import contextlib
import fcntl
import json
import os
import re
import socket


def _base(variable, fallback):
    return os.path.join(os.environ.get(variable) or os.path.expanduser(fallback), "stowlock")


def config_dir():
    return _base("XDG_CONFIG_HOME", "~/.config")


def state_dir():
    return _base("XDG_STATE_HOME", "~/.local/state")


def safe_name(text, fallback="Item"):
    """A folder name that every common drive format accepts."""
    text = re.sub(r'[<>:"/\\|?*\x00-\x1f]', "-", text).strip(" .")
    return text[:80].rstrip(" .") or fallback


def _path():
    return os.path.join(config_dir(), "config.json")


def load():
    try:
        with open(_path(), encoding="utf-8") as file:
            data = json.load(file)
    except FileNotFoundError:
        data = {}
    data.setdefault("profile", None)
    data.setdefault("computer", safe_name(socket.gethostname(), "Computer"))
    data.setdefault("jobs", [])
    data.setdefault("imports", [])
    data.setdefault("progress", True)
    data.setdefault("theme", "system")
    data.setdefault("protected", [])  # serial numbers of password-protected drives
    data.setdefault("auto_open", True)
    data.setdefault("keep_awake", True)
    return data


@contextlib.contextmanager
def edit():
    """Change the settings safely even if the window and a command run together."""
    os.makedirs(config_dir(), mode=0o700, exist_ok=True)
    with open(os.path.join(config_dir(), ".lock"), "w") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        data = load()
        yield data
        temp = _path() + ".new"
        with open(temp, "w", encoding="utf-8", opener=lambda p, f: os.open(p, f, 0o600)) as file:
            json.dump(data, file, indent=2, ensure_ascii=False)
            file.flush()
            os.fsync(file.fileno())
        os.replace(temp, _path())


def set_profile(name, email=""):
    name, email = name.strip(), email.strip()
    if not name:
        raise ValueError("please enter a name")
    if email and not re.fullmatch(r"[^@\s]+@[^@\s]+\.[^@\s]+", email):
        raise ValueError("that email address does not look right")
    with edit() as data:
        data["profile"] = {"name": name, "email": email}


def log(record):
    os.makedirs(state_dir(), mode=0o700, exist_ok=True)
    path = os.path.join(state_dir(), "history.jsonl")
    with open(path, "a", encoding="utf-8", errors="backslashreplace") as file:
        file.write(json.dumps(record) + "\n")
    if os.path.getsize(path) > 4_000_000:
        keep = history(2000)
        with open(path + ".new", "w", encoding="utf-8") as file:
            file.writelines(json.dumps(r) + "\n" for r in reversed(keep))
        os.replace(path + ".new", path)


def history(limit=50, job=None):
    """Newest first."""
    records = []
    try:
        with open(os.path.join(state_dir(), "history.jsonl"), encoding="utf-8") as file:
            for line in file:
                try:
                    records.append(json.loads(line))
                except ValueError:
                    continue  # a half-written line after a power cut
    except FileNotFoundError:
        pass
    return [r for r in reversed(records) if job is None or r.get("job") == job][:limit]
