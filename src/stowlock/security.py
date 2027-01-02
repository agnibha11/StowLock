"""Password security for drives, with checks and privilege separation.

The unprivileged app calls request(), which starts the helper as root through
pkexec. The helper validates everything again in perform().
"""
import contextlib
import errno
import json
import os
import re
import stat
import subprocess
import time

from . import config, drives, health, prepare, status
from .opal.drive import OpalDrive, SecurityError, password_bytes
from .opal.protocol import ProtocolError
from .opal.transport import SgTransport, TransportError
from .system import WINDOWS

if WINDOWS:
    from .windows import elevate, volumes
    from .windows.transport import WindowsTransport
else:
    import fcntl

HELPER = "/usr/libexec/stowlock/security-helper"
# recover stays available: it needs a code that can only exist once settings were changed.
ACTIONS = ("status", "unlock", "lock", "recover", "recovery-code", "enable", "change", "disable", "erase")
CHANGES_SETTINGS = ("enable", "change", "disable", "recovery-code", "erase")
PROTECTS = ("unlock", "recover", "recovery-code", "enable", "change")
UNPROTECTS = ("disable", "erase")
NEEDS_UNMOUNT = ("lock", "disable", "enable", "erase")
OPENS = ("unlock", "recover", "erase")  # the files can be read afterwards
WORDS = {"status": "Check the drive", "health": "Drive health", "unlock": "Unlock the drive", "lock": "Lock the drive",
         "recover": "Recover the drive", "recovery-code": "New recovery code", "enable": "Set a password",
         "change": "Change the password", "disable": "Remove the password", "erase": "Reset the drive"}
# Opal tools have ruined external drives of some other brands, so only drives that their
# maker lists as self-encrypting may have their settings changed.
SUPPORTED = re.compile(r"(seagate|lacie)\b|.*\bMQ01ABU\d{3}B?W\b", re.I)
# Models on which changing settings has been tried on real hardware.
TESTED_MODELS = ()
UNTESTED = ("Not yet tested on a real drive of this model. In the worst case the drive and its files are lost, "
            "so keep a copy somewhere else.")
BLKRRPART = 0x125F


def check_device(path):
    """Only whole external USB disks that the system does not run from."""
    if WINDOWS:
        return volumes.check(path)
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


def supported(name):
    """Whether settings may be changed on a drive, going by its maker and model."""
    return bool(SUPPORTED.match(name.strip()))


def refuse_other_brands(device):
    name = f"{(device.get('vendor') or '').strip()} {(device.get('model') or '').strip()}".strip()
    if not supported(name):
        raise SecurityError(f"StowLock does not change passwords on {name or 'this drive'}, because that can "
                            "damage drives it was not made for. See the list of supported drives in the README")


def _hold(action, path, device, look):
    """Nothing may use a drive's files while its lock changes."""
    if action not in NEEDS_UNMOUNT:
        return contextlib.nullcontext()
    if "number" in device:
        return volumes.hold(device["number"])
    return _closed(path, device, look)


def _closed(path, device, look):
    """Close the drive's files and reserve it."""
    for part in reversed(list(drives._walk(device))):
        for folder in drives._mounts(part):
            drives.unmount(part["path"], folder)
    if _open_parts(look()):
        raise SecurityError("unmount the drive first")
    return _alone(path)


@contextlib.contextmanager
def _alone(path, tries=10):
    """Reserve the drive, so that nothing opens its files again meanwhile. An opened container on it also counts.

    Gives a function that ends this early.
    """
    number = None

    def release():
        nonlocal number
        if number is not None:
            number = os.close(number)
    for left in reversed(range(tries)):
        try:
            number = os.open(path, os.O_RDONLY | os.O_EXCL | os.O_NONBLOCK | os.O_CLOEXEC)
            break
        except FileNotFoundError:
            break  # it is gone, which the transport says
        except OSError as error:
            if error.errno != errno.EBUSY:
                raise
            if not left:
                raise SecurityError("something is still using this drive, such as an encrypted folder that is "
                                    "open. Close it, then try again") from None
            time.sleep(0.2)
    try:
        yield release
    finally:
        release()


def _look_again(path):
    """Show the partitions that are readable now. False when the drive must be plugged in again."""
    try:
        if WINDOWS:
            volumes.refresh(path)
            return True
        number = os.open(path, os.O_RDONLY | os.O_NONBLOCK | os.O_CLOEXEC)
        try:
            fcntl.ioctl(number, BLKRRPART)
        finally:
            os.close(number)
        return True
    except OSError:
        return False


def perform(request, open_transport=WindowsTransport if WINDOWS else SgTransport, check=check_device):
    """Carry out one request. Needs root."""
    action = request.get("action")
    if action not in (*ACTIONS, "health"):
        raise SecurityError("unknown security action")
    path = request.get("device")
    device = check(path)
    if request.get("serial") and (device.get("serial") or "").strip() != request["serial"]:
        raise SecurityError("another drive is connected in its place")
    if action == "health":
        found = health.read(path)
        if found.get("blocked") and not (request.get("stay") and _open_parts(device)):
            return _ask_directly(path, device, lambda: check(path))
        return found
    model = (device.get("model") or "").strip()
    if action in CHANGES_SETTINGS:
        if not request.get("other_brand"):
            refuse_other_brands(device)
        if action != "erase" and model not in TESTED_MODELS and not request.get("has_copy"):
            raise SecurityError("confirm first that you have a copy of your files")
    if action == "erase":
        if request.get("confirm") != "ERASE":
            raise SecurityError("erasing was not confirmed")
        if request.get("label"):
            prepare.check(request["label"])  # before anything is lost
    with _hold(action, path, device, lambda: check(path)):
        info = _carry_out(action, request, path, model, open_transport)
    if info.get("replug_hint") and not WINDOWS:  # not while the drive is reserved
        info["replug_hint"] = not _look_again(path)
    if action == "erase" and request.get("label"):
        prepare.make_ready(path, device, request["label"])
        info["replug_hint"] = False
    return info


def _open_parts(device):
    return [part for part in drives._walk(device) if drives._mounts(part)]


def _ask_directly(path, device, look):
    """Linux keeps the health of Seagate drives to itself, so it lets go of the drive for a moment."""
    with _closed(path, device, look) as release:
        if (look().get("serial") or "") != (device.get("serial") or ""):
            raise SecurityError("another drive is connected in its place")
        with contextlib.suppress(OSError), open(path, "rb", buffering=0) as file:
            os.fsync(file.fileno())  # closing its files has saved everything; this empties the drive's own memory
        return health.read_directly(path, release)


def _carry_out(action, request, path, model, open_transport):
    password = request.get("password") or ""
    code = request.get("recovery_code") or ""
    transport = open_transport(path)
    try:
        drive = OpalDrive(transport)
        if action == "unlock":
            drive.unlock(password)
        elif action == "lock":
            drive.lock(password)
        elif action == "enable":
            drive.enable(password, request.get("sid") or "")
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
        if action in ("unlock", "recover", "erase") and (hasattr(transport, "fd") or hasattr(transport, "device")):
            info["replug_hint"] = not WINDOWS or not _look_again(path)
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
        answer = {"ok": False, "error": error.strerror or str(error) or "the drive could not be opened"}
    json.dump(answer, stdout)
    return 0 if answer["ok"] else 1


def remember(action, device):
    """Keep a list of protected drives, so the window can open when one is connected."""
    if action not in PROTECTS + UNPROTECTS:
        return
    serial = drives.serial_of(device)
    known = config.load()["protected"]
    if serial and (serial in known) != (action in PROTECTS):
        with config.edit() as data:
            data["protected"] = [s for s in data["protected"] if s != serial]
            if action in PROTECTS:
                data["protected"].append(serial)


def request(action, device, **extra):
    """Run a security action and keep what came of it for the reports, but never a password or code."""
    name, error = WORDS.get(action, action), None
    try:
        return _attempt(action, device, **extra)
    except Exception as problem:
        error = problem
        raise
    finally:
        if (error or action not in ("status", "health")) and (WINDOWS or not _is_root()):
            with contextlib.suppress(OSError):  # with sudo, the file would belong to the administrator
                config.report("security", name, error=error)


def _attempt(action, device, **extra):
    """Run a security action, and open the drive's files again where they can be read afterwards.

    Only the helper closes the files, once it has the permission and every check has passed.
    """
    again = not WINDOWS and not _is_root()
    asks = action == "health" and health.blocked(device)  # then the drive goes away for a moment
    before = _mounted(device) if again and (asks or action in NEEDS_UNMOUNT) else {}
    if asks:
        _not_while_copying(before)
    serial = drives.serial_of(device) if asks else ""
    done = False
    try:
        answer = _request(action, device, **extra)
        done = True
        if again and action in OPENS:
            _open_files(device)
        return answer
    finally:
        # Also when nothing came of it, such as a wrong PSID: the files must not stay away then.
        if not (done and action in ("lock", "erase")):
            _open_again(before, 60 if asks and _is_back(serial) else 1)


def _not_while_copying(before):
    uuids, busy = {v.uuid for v in before.values()}, status.running()
    for job in config.load()["jobs"]:
        if job["id"] in busy and job["drive"] in uuids:
            raise SecurityError(f"{job['name']} is still copying. Try again when it is complete")


def _is_back(serial):
    """Wait until the system lists a drive again that went away for a moment."""
    for _ in range(40):
        with contextlib.suppress(drives.DriveError, OSError, ValueError, subprocess.SubprocessError):
            if any(d.serial == serial for d in drives.external()):
                return True
        time.sleep(0.25)
    return False


def _open_again(before, looks):
    """Mount what was closed. A drive that went away for a moment may come back under another name."""
    missing = {v.uuid or v.path for v in before.values()}
    while missing and looks:
        looks -= 1
        try:
            listed = [v for d in drives.external() for v in d.volumes if (v.uuid or v.path) in missing]
        except (drives.DriveError, OSError, ValueError, subprocess.SubprocessError):
            listed = []
        for volume in listed:
            with contextlib.suppress(drives.DriveError, OSError, subprocess.SubprocessError):
                if not volume.mount:
                    drives.mount(volume)
                missing.discard(volume.uuid or volume.path)
        if missing and looks:  # otherwise it can be mounted from the Files app
            time.sleep(0.25)


def _mounted(device):
    try:
        return {v.path: v for d in drives.external() if d.path == device for v in d.volumes if v.mount}
    except (drives.DriveError, OSError, ValueError, subprocess.SubprocessError):
        return {}


def _is_root():
    """With sudo, the files would be opened for the administrator instead of the person."""
    return os.geteuid() == 0


def _open_files(device):
    """Mount what has just become readable. The desktop does that only right after a drive is connected."""
    for _ in range(20):
        try:
            found = [v for d in drives.external() if d.path == device for v in d.volumes]
            for volume in found:
                if not volume.mount:
                    drives.mount(volume)
            if found:
                return
        except (drives.DriveError, OSError, subprocess.SubprocessError):
            pass  # the desktop was faster, or it can be mounted from the window
        time.sleep(0.25)


def _request(action, device, **extra):
    """Ask the helper, which needs administrator rights."""
    message = {"action": action, "device": device, **extra}
    if WINDOWS:
        answer = elevate.ask(message)
    elif _is_root():
        return perform({**message, "stay": True})  # with sudo, files that were closed would stay closed
    else:
        answer = _ask_helper(message)
    if not answer["ok"]:
        raise SecurityError(answer["error"])
    try:
        remember(action, device)
    except (OSError, ValueError, drives.DriveError, subprocess.SubprocessError):
        pass  # the drive itself is done; only opening by itself is affected
    return answer["info"]


def _ask_helper(message):
    if not os.path.exists(HELPER):
        raise SecurityError("drive security needs the installed StowLock package, "
                            "or run this command with sudo")
    done = subprocess.run(["pkexec", HELPER], input=json.dumps(message),
                          capture_output=True, text=True)
    if done.returncode in (126, 127):
        raise SecurityError("administrator permission was not given")
    try:
        return json.loads(done.stdout)
    except ValueError:
        raise SecurityError("the security helper failed to start") from None


def check_new(password, again):
    """Refuse a new password that is mistyped, too long or easy to guess, before the drive is touched."""
    if password != again:
        raise ValueError("the two new passwords do not match")
    password_bytes(password)
    score, tip = strength(password)
    if score < 2:
        raise ValueError("this password is too easy to guess. " + tip)


def strength(password):
    """Score 0-4 and a tip. Uses zxcvbn when installed, as Toolkit does."""
    if not password:
        return 0, ""
    try:
        from zxcvbn import zxcvbn
    except ImportError:
        kinds = sum(bool(re.search(k, password)) for k in ("[a-z]", "[A-Z]", "[0-9]", "[^a-zA-Z0-9]"))
        score = min(4, max(0, len(set(password)) // 4 + (kinds > 2) - (len(password) < 8)
                           - (kinds < 2 and len(password) < 16)))
        return score, "" if score > 2 else "Use a longer password, such as several unrelated words"
    found = zxcvbn(password[:72])
    tips = [found["feedback"]["warning"], *found["feedback"]["suggestions"]]
    return found["score"], next((t for t in tips if t), "")
