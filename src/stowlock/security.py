"""Password security for drives, with checks and privilege separation.

The unprivileged app calls request(), which starts the helper as root through
pkexec. The helper validates everything again in perform().
"""
import fcntl
import json
import os
import re
import stat
import subprocess

from . import config, drives
from .opal.drive import USERS, OpalDrive, SecurityError
from .opal.protocol import ProtocolError
from .opal.transport import SgTransport, TransportError

HELPER = "/usr/libexec/stowlock/security-helper"
# recover stays available: it needs a code that can only exist once settings were changed.
ACTIONS = ("status", "unlock", "lock", "recover", "recovery-code", "enable", "change", "disable", "erase")
CHANGES_SETTINGS = ("enable", "change", "disable", "recovery-code", "erase")
PROTECTS = ("unlock", "recover", "recovery-code", "enable", "change")
UNPROTECTS = ("disable", "erase")
# Models on which changing settings has been tried on real hardware.
TESTED_MODELS = ()
BLKRRPART = 0x125F


def check_device(path):
    """Only whole external USB disks that the system does not run from."""
    if not isinstance(path, str) or not re.fullmatch(r"/dev/sd[a-z]{1,3}", path):
        raise SecurityError("only whole external USB drives are supported, such as /dev/sda")
    try:
        if not stat.S_ISBLK(os.lstat(path).st_mode):
            raise SecurityError(f"{path} is not a drive")
    except FileNotFoundError:
        raise SecurityError(f"{path} is not connected") from None
    device = drives._lsblk(path)[0]
    if device.get("tran") != "usb":
        raise SecurityError("this is not a USB drive; StowLock never changes internal disks")
    if drives.is_system(device):
        raise SecurityError("this disk is in use by the system")
    return device


def perform(request, open_transport=SgTransport, check=check_device):
    """Carry out one request. Needs root."""
    action = request.get("action")
    if action not in ACTIONS:
        raise SecurityError("unknown security action")
    path = request.get("device")
    device = check(path)
    model = (device.get("model") or "").strip()
    if action in CHANGES_SETTINGS and model not in TESTED_MODELS and not request.get("accept_untested"):
        raise SecurityError(f"changing password settings has not been tested on {model or 'this drive'} "
                            "yet, so it is turned off. Unlocking is available")
    if action in ("lock", "disable", "enable", "erase") and any(
            drives._mounts(part) for part in drives._walk(device)):
        raise SecurityError("unmount the drive first")
    if action == "erase" and request.get("confirm") != "ERASE":
        raise SecurityError("erasing was not confirmed")
    password = request.get("password") or ""
    code = request.get("recovery_code") or ""
    user = request.get("user") or "Admin1"
    if user not in USERS:
        raise SecurityError("unknown drive user")
    transport = open_transport(path)
    try:
        drive = OpalDrive(transport)
        if action == "unlock":
            drive.unlock(password, user)
        elif action == "lock":
            drive.lock(password, user)
        elif action == "enable":
            drive.enable(password)
            if code:
                try:
                    drive.add_recovery(password, code)
                except (SecurityError, ProtocolError, TransportError) as error:
                    raise SecurityError("the password is on, but there is no working recovery code: "
                                        f"{error}") from error
        elif action == "recovery-code":
            drive.add_recovery(password, code)
        elif action == "recover":
            drive.recover(code, request.get("new_password") or "")
        elif action == "erase":
            drive.erase(request.get("psid") or "")
        elif action == "change":
            drive.change_password(password, request.get("new_password") or "")
        elif action == "disable":
            drive.disable(password)
        info = {**drive.info, "model": model, "tested": model in TESTED_MODELS,
                "wrapping": getattr(transport, "mode", None)}
        if action in ("unlock", "recover", "erase") and hasattr(transport, "fd"):
            try:
                fcntl.ioctl(transport.fd, BLKRRPART)  # show the partitions now readable
            except OSError:
                info["replug_hint"] = True
        return info
    finally:
        transport.close()


def helper_main(stdin, stdout):
    try:
        request = json.loads(stdin.read(65536))
        if not isinstance(request, dict):
            raise ValueError
        answer = {"ok": True, "info": perform(request)}
    except (SecurityError, ProtocolError, TransportError, drives.DriveError) as error:
        answer = {"ok": False, "error": str(error)}
    except ValueError:
        answer = {"ok": False, "error": "the request was not understood"}
    except OSError as error:
        answer = {"ok": False, "error": error.strerror or "the drive could not be opened"}
    json.dump(answer, stdout)
    return 0 if answer["ok"] else 1


def remember(action, device):
    """Keep a list of protected drives, so the window can open when one is connected."""
    if action not in PROTECTS + UNPROTECTS:
        return
    serial = next((d.serial for d in drives.external() if d.path == device), "")
    known = config.load()["protected"]
    if serial and (serial in known) != (action in PROTECTS):
        with config.edit() as data:
            data["protected"] = [s for s in data["protected"] if s != serial]
            if action in PROTECTS:
                data["protected"].append(serial)


def request(action, device, **extra):
    """Run a security action, asking for administrator rights when needed."""
    message = {"action": action, "device": device, **extra}
    if os.geteuid() == 0:
        return perform(message)
    if not os.path.exists(HELPER):
        raise SecurityError("drive security needs the installed StowLock package, "
                            "or run this command with sudo")
    done = subprocess.run(["pkexec", HELPER], input=json.dumps(message),
                          capture_output=True, text=True)
    if done.returncode in (126, 127):
        raise SecurityError("administrator permission was not given")
    try:
        answer = json.loads(done.stdout)
    except ValueError:
        raise SecurityError("the security helper failed to start") from None
    if not answer["ok"]:
        raise SecurityError(answer["error"])
    try:
        remember(action, device)
    except (OSError, ValueError, drives.DriveError, subprocess.SubprocessError):
        pass  # the drive itself is done; only opening by itself is affected
    return answer["info"]


def strength(password):
    """Score 0-4 and a tip. Uses zxcvbn when installed, as Toolkit does."""
    if not password:
        return 0, ""
    try:
        from zxcvbn import zxcvbn
    except ImportError:
        kinds = sum(bool(re.search(k, password)) for k in ("[a-z]", "[A-Z]", "[0-9]", "[^a-zA-Z0-9]"))
        score = min(4, max(0, len(set(password)) // 4 + (kinds > 2) - (len(password) < 8)))
        return score, "" if score > 2 else "Use a longer password, such as several unrelated words"
    found = zxcvbn(password[:72])
    tips = [found["feedback"]["warning"], *found["feedback"]["suggestions"]]
    return found["score"], next((t for t in tips if t), "")
