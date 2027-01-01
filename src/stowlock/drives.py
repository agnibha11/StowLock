"""Find external drives, and mount or eject them through udisks."""
from __future__ import annotations

import json
import os
import subprocess
from dataclasses import dataclass, field

from .system import WINDOWS

COLUMNS = "NAME,PATH,TYPE,TRAN,RM,HOTPLUG,VENDOR,MODEL,SERIAL,SIZE,FSTYPE,LABEL,UUID,PARTTYPE,MOUNTPOINTS,FSAVAIL"
EFI_SYSTEM = "c12a7328-f81f-11d2-ba4b-00a0c93ec93b"  # hidden start-up partition on many ready-made drives


class DriveError(Exception):
    pass


@dataclass
class Volume:
    path: str
    uuid: str | None
    label: str
    fstype: str | None
    size: int
    free: int | None
    mount: str | None


@dataclass
class Drive:
    path: str
    name: str
    serial: str
    size: int
    usb: bool
    volumes: list = field(default_factory=list)


def _lsblk(*paths):
    for columns in (COLUMNS, COLUMNS.replace("MOUNTPOINTS", "MOUNTPOINT")):  # Ubuntu 20.04
        done = subprocess.run(["lsblk", "--json", "-b", "-o", columns, *paths],
                              capture_output=True, text=True, timeout=20)
        if not done.returncode:
            break
    if done.returncode:
        raise DriveError("could not list drives: " + done.stderr.strip())
    return json.loads(done.stdout)["blockdevices"]


def _walk(device):
    yield device
    for child in device.get("children") or ():
        yield from _walk(child)


def _mounts(device):
    return [m for m in device.get("mountpoints") or [device.get("mountpoint")] if m]


def is_system(device):
    """True when a disk holds the running system, swap or a home folder."""
    for part in _walk(device):
        for mount in _mounts(part):
            if mount in ("/", "/home", "/usr", "/var", "[SWAP]") or mount.startswith(("/boot", "/snap")):
                return True
    return False


def parse(devices, allow_loop=False):
    drives = []
    for device in devices:
        loop = device["type"] == "loop"
        if loop and not allow_loop or device["type"] not in ("disk", "loop"):
            continue
        usb = device.get("tran") == "usb"
        if not (usb or loop or device.get("hotplug") or device.get("rm")) or is_system(device):
            continue
        name = " ".join((device.get(k) or "").strip() for k in ("vendor", "model")).strip()
        drive = Drive(device["path"], name or "External drive", (device.get("serial") or "").strip(),
                      device["size"] or 0, usb)
        for part in _walk(device):
            if not part.get("fstype") or part["fstype"] in ("swap", "squashfs", "crypto_LUKS"):
                continue
            if (part.get("parttype") or "").lower() == EFI_SYSTEM:
                continue
            mounts = _mounts(part)
            free = part.get("fsavail")
            drive.volumes.append(Volume(
                part["path"], part.get("uuid"), part.get("label") or drive.name, part["fstype"],
                part["size"] or 0, int(free) if free is not None else None,
                mounts[0] if mounts else None))
        # Only a USB drive can be locked. An empty floppy drive or a blank card has nothing to offer.
        if drive.size and (usb or loop or drive.volumes):
            drives.append(drive)
    return drives


def external():
    if WINDOWS:
        from .windows import volumes as own
        return own.external()
    # Loop devices are for trying StowLock out without a spare drive.
    return parse(_lsblk(), allow_loop=os.environ.get("STOWLOCK_ALLOW_LOOP") == "1")


def condition(volume):
    """Why files cannot be stored on a mounted volume, or an empty text."""
    if not volume.mount:
        return ""
    try:
        if WINDOWS:
            from .windows import volumes as own
            locked = own.read_only(volume.mount)
        else:
            locked = os.statvfs(volume.mount).f_flag & os.ST_RDONLY
        if locked:
            return "read-only"
    except OSError:
        return "not answering"
    return "full" if volume.free is not None and volume.free < 100_000_000 else ""


def serial_of(path):
    return next((d.serial for d in external() if d.path == path), "")


def volumes():
    return [v for d in external() for v in d.volumes if v.uuid]


def find(key, mounted=True):
    """Find one volume by UUID, device path, mount folder or label."""
    found = [v for v in volumes() if key in (v.uuid, v.path, v.mount)]
    found = found or [v for v in volumes() if v.label.casefold() == key.casefold()]
    if not found:
        raise DriveError(f"no connected drive matches {key!r}. Run 'stowlock drives' to see them")
    if len(found) > 1:
        raise DriveError(f"more than one drive is called {key!r}; use its UUID instead")
    if mounted and not found[0].mount:
        raise DriveError(f"{found[0].label} is connected but not mounted. "
                         f"Run 'stowlock mount {found[0].uuid}'")
    return found[0]


def mount_of(uuid, listing=None):
    for volume in volumes() if listing is None else listing:
        if volume.uuid == uuid and volume.mount and os.path.ismount(volume.mount):
            return volume.mount
    return None


def _udisks(*args):
    done = subprocess.run(["udisksctl", *args], capture_output=True, text=True, timeout=120)
    if done.returncode:
        raise DriveError((done.stderr or done.stdout).strip())


def mount(volume):
    if WINDOWS:
        raise DriveError("Windows gave this drive no letter. Open Disk Management, right-click the drive and "
                         "choose Change Drive Letter and Paths")
    _udisks("mount", "-b", volume.path)


def unmount(path, folder):
    """Close one partition that is mounted on folder."""
    try:
        _udisks("unmount", "-b", path)
    except DriveError as error:
        if "busy" not in str(error).lower():
            raise
        raise DriveError(_busy(_programs(folder))) from None


def _programs(folder):
    """Names of this user's programs that have something open in folder."""
    found = set()
    for number in filter(str.isdigit, os.listdir("/proc")):
        base = f"/proc/{number}"
        try:
            opened = [f"{base}/cwd", *(f"{base}/fd/{n}" for n in os.listdir(f"{base}/fd"))]
        except OSError:
            continue  # ended, or belongs to someone else
        for link in opened:
            try:
                if os.path.commonpath([folder, os.readlink(link)]) == folder:
                    with open(f"{base}/comm") as file:
                        found.add(file.read().strip())
                    break
            except (OSError, ValueError):
                continue  # closed meanwhile, or not a file
    return found


def _busy(programs):
    names = sorted({{"nautilus": "Files", "stowlock": "StowLock", **dict.fromkeys(
        ("bash", "zsh", "fish", "sh"), "a terminal")}.get(p, p) for p in programs}, key=str.casefold)
    if names == ["StowLock"]:
        return "StowLock is still copying files. Try again when it is finished"
    names = [n for n in names if n != "StowLock"] or ["another program"]
    text = " and ".join(filter(None, [", ".join(names[:-1]), names[-1]]))
    text = text[0].upper() + text[1:] if text.startswith("a") else text
    return text + (" are using the drive. Close them" if names[1:] else " is using the drive. Close it") + ", then try again"


def eject(drive):
    """Unmount every volume, then power the drive off so it is safe to unplug."""
    if WINDOWS:
        from .windows import volumes as own
        own.eject(drive)
        return
    for volume in drive.volumes:
        if volume.mount:
            unmount(volume.path, volume.mount)
    if drive.usb:
        _udisks("power-off", "-b", drive.path)
