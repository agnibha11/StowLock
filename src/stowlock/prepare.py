"""Make a drive ready for files after it was erased: one empty exFAT partition.

exFAT, so that the drive works on both Ubuntu and Windows. This runs only right after
an erase with the PSID from the drive's own label, never by itself.
"""
import re
import shutil
import subprocess
import time

from . import drives
from .drives import DriveError
from .system import WINDOWS

PATHS = "/usr/sbin:/usr/bin:/sbin:/bin"
ALIGN = 1 << 20


def check(label):
    """Everything that could stop it, so that it is found before the drive is erased."""
    if not isinstance(label, str) or not re.fullmatch(r"[A-Za-z0-9 _-]{1,11}", label) or not label.strip():
        raise DriveError("use 1 to 11 letters and numbers for the drive's name")
    if not WINDOWS:
        for tool, package in (("mkfs.exfat", "exfatprogs"), ("busctl", "systemd")):
            if not shutil.which(tool, path=PATHS):
                raise DriveError(f"this needs {package}: sudo apt install {package}")


def _disks(path, interface, method, *arguments, run=subprocess.run):
    """Ask udisks, the same service that the Disks app uses."""
    done = run([shutil.which("busctl", path=PATHS), "call", "--timeout=300", "org.freedesktop.UDisks2",
                "/org/freedesktop/UDisks2/block_devices/" + path.rsplit("/", 1)[-1],
                "org.freedesktop.UDisks2." + interface, method, *map(str, arguments)],
               capture_output=True, text=True, timeout=400)
    if done.returncode:
        raise DriveError((done.stderr.strip().splitlines() or ["no reason was given"])[-1])


def _same(path, device):
    """Make sure that a path has not gone to another drive, after the erased one was pulled out."""
    if "serial" in device:
        now, known = drives._lsblk(path)[0], ("vendor", "model", "serial")
        if [now.get(k) for k in known] != [device.get(k) for k in known]:
            raise DriveError("another drive is connected in its place")


def make_ready(path, device, label, tries=10, run=subprocess.run):
    check(label)
    for left in reversed(range(tries)):  # the drive may still be settling after the erase
        try:
            if WINDOWS:
                from .windows import volumes
                volumes.same(device)
                volumes.format_disk(device["number"], label, run)
            else:
                _same(path, device)
                _disks(path, "Block", "Format", "sa{sv}", "gpt", 0, run=run)
                _disks(path, "PartitionTable", "CreatePartitionAndFormat", "ttssa{sv}sa{sv}", ALIGN, 0, "", "", 0,
                       "exfat", 1, "label", "s", label, run=run)
            return
        except (DriveError, OSError, subprocess.SubprocessError) as error:
            if not left:
                raise DriveError(f"the drive was erased, but it is not ready for files yet: {error}. Unplug it, "
                                 "plug it in again and format it as exFAT") from None
            time.sleep(1)
