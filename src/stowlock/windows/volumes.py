"""Find external drives on Windows, hold them still while they change, and eject them."""
import contextlib
import ctypes
import os
import re
import struct
import time
import uuid

from .. import drives
from . import api

USB, FIREWIRE, VIRTUAL, VIRTUAL_FILE = 7, 4, 14, 15
HIDDEN_PARTITIONS = (drives.EFI_SYSTEM, "de94bba4-06d1-4d40-a16a-bfd50179d6ac")  # start-up, recovery
DISK_INTERFACE = "53f56307-b6bf-11d0-94f2-00a0c91efb8b"
INSTANCE_ID = "78c34fc8-104a-4aca-9ea4-524d52996e57", 256
READ_ONLY = 0x80000
NO_MEDIUM = 21, 1112


def describe(data):
    """Read a STORAGE_DEVICE_DESCRIPTOR."""
    def text(at):
        start = struct.unpack_from("<I", data, at)[0]
        return data[start:].split(b"\0")[0].decode("ascii", "replace").strip() if 0 < start < len(data) else ""
    return {"vendor": text(12), "model": text(16), "serial": text(24),
            "removable": bool(data[10]), "bus": struct.unpack_from("<I", data, 28)[0]}


def extents(data):
    """Read VOLUME_DISK_EXTENTS: [(disk number, where the volume starts)]."""
    count = struct.unpack_from("<I", data)[0]
    return [struct.unpack_from("<I4xq", data, 8 + 24 * n) for n in range(count)]


def partition_type(data):
    """Read the type from PARTITION_INFORMATION_EX, or "" on an older kind of disk."""
    style = struct.unpack_from("<I", data)[0]
    return str(uuid.UUID(bytes_le=data[32:48])) if style == 1 else ""


def disks_of(path):
    with api.Device(path) as volume:
        return extents(volume.control(0x560000, room=1024))


def system_disks():
    """Numbers of the disks that hold Windows or the user's own folder."""
    room = ctypes.create_unicode_buffer(300)
    api.kernel32.GetSystemWindowsDirectoryW(room, 300)
    letters = {os.path.splitdrive(path)[0] for path in (room.value, os.path.expanduser("~"))}
    return {number for letter in letters if re.fullmatch("[A-Za-z]:", letter)
            for number, _ in disks_of("\\\\.\\" + letter)}


def _all_volumes():
    """Every volume's own name, such as \\\\?\\Volume{...}\\"""
    name = ctypes.create_unicode_buffer(260)
    search = api.kernel32.FindFirstVolumeW(name, 260)
    if search == api.INVALID:
        raise api.error()
    try:
        yield name.value
        while api.kernel32.FindNextVolumeW(search, name, 260):
            yield name.value
    finally:
        api.kernel32.FindVolumeClose(search)


def _places(name):
    """Where a volume can be opened: drive letters first."""
    room, size = ctypes.create_unicode_buffer(4096), api.LONG()
    if not api.kernel32.GetVolumePathNamesForVolumeNameW(name, room, 4096, ctypes.byref(size)):
        return []
    found = [p for p in room[:size.value].split("\0") if p]
    return sorted((p if len(p) == 3 else p.rstrip("\\") for p in found), key=len)


def _information(root):
    """Label, serial number, flags and file system, or None when it cannot be read."""
    label, kind = (ctypes.create_unicode_buffer(261) for _ in "12")
    serial, flags = api.LONG(), api.LONG()
    if not api.kernel32.GetVolumeInformationW(root, label, 261, ctypes.byref(serial), None,
                                              ctypes.byref(flags), kind, 261):
        return None
    return label.value, serial.value, flags.value, kind.value


def _space(root):
    free, size = ctypes.c_ulonglong(), ctypes.c_ulonglong()
    if not api.kernel32.GetDiskFreeSpaceExW(root, ctypes.byref(free), ctypes.byref(size), None):
        return None, 0
    return free.value, size.value


def _volume(name, drive):
    found = _information(name)
    if not found or not found[3]:
        return None  # empty, or locked
    try:
        with api.Device(name.rstrip("\\")) as device:
            if partition_type(device.control(0x70048, room=256)) in HIDDEN_PARTITIONS:
                return None
    except OSError:
        pass  # cards without partitions
    label, serial, _, kind = found
    free, size = _space(name)
    return drives.Volume(name, f"{serial >> 16:04X}-{serial & 0xFFFF:04X}", label or drive.name, kind.lower(),
                         size, free, next(iter(_places(name)), None))


def _size(disk):
    """In bytes, 0 when Windows does not tell, or None when there is no medium, as in an empty card reader."""
    try:
        return struct.unpack_from("<q", disk.control(0x700A0, room=256), 24)[0] or None
    except OSError as error:
        if error.winerror in NO_MEDIUM:
            return None
    try:  # the first way also reads the partitions, which a locked drive refuses
        cylinders, _, tracks, sectors, sector = struct.unpack_from("<qIIII", disk.control(0x70000, room=64))
        return cylinders * tracks * sectors * sector
    except OSError as error:
        return None if error.winerror in NO_MEDIUM else 0


def details(number):
    """Describe one disk, or None when it is absent or has no medium in it."""
    try:
        with api.Device(f"\\\\.\\PhysicalDrive{number}") as disk:
            found = describe(disk.control(0x2D1400, struct.pack("<III", 0, 0, 0), 4096))
            size = _size(disk)
    except OSError:
        return None
    return None if size is None else {**found, "size": size, "number": number}


def external():
    # Virtual disks are for trying StowLock out without a spare drive.
    buses = {USB, FIREWIRE} | ({VIRTUAL, VIRTUAL_FILE} if os.environ.get("STOWLOCK_ALLOW_LOOP") == "1" else set())
    try:
        own = system_disks()
    except OSError:
        own = set()
    found = {}
    for number in range(64):
        disk = details(number)
        if disk and number not in own and (disk["bus"] in buses or disk["removable"]):
            name = f"{disk['vendor']} {disk['model']}".strip() or "External drive"
            found[number] = drives.Drive(f"\\\\.\\PhysicalDrive{number}", name, disk["serial"], disk["size"],
                                         disk["bus"] == USB)
    placed = []
    for name in _all_volumes() if found else ():
        try:
            parts = disks_of(name.rstrip("\\"))
        except OSError:
            continue  # a DVD drive
        if len(parts) == 1 and parts[0][0] in found:
            volume = _volume(name, found[parts[0][0]])
            if volume:
                placed.append((parts[0], volume))
    for (number, _), volume in sorted(placed, key=lambda p: p[0]):
        found[number].volumes.append(volume)
    # Only a USB drive can be locked. A blank card in a built-in reader has nothing to offer.
    return [d for d in found.values() if d.usb or d.volumes or os.environ.get("STOWLOCK_ALLOW_LOOP") == "1"]


def read_only(root):
    found = _information(root if root.endswith("\\") else root + "\\")
    if not found:
        raise OSError("the drive does not answer")
    return bool(found[2] & READ_ONLY)


def check(path):
    """Only whole external USB disks that the system does not run from."""
    match = re.fullmatch(r"\\\\\.\\PhysicalDrive(\d{1,2})", path if isinstance(path, str) else "")
    if not match:
        raise drives.DriveError("only whole external USB drives are supported")
    disk = details(int(match[1]))
    if not disk:
        raise drives.DriveError("the drive is not connected")
    if disk["bus"] != USB:
        raise drives.DriveError("this is not a USB drive; StowLock never changes internal disks")
    try:
        own = system_disks()
    except OSError:
        raise drives.DriveError("could not make sure that Windows does not run from this drive") from None
    if disk["number"] in own:
        raise drives.DriveError("this disk is in use by the system")
    return disk


def same(disk):
    """Make sure that a disk's number has not gone to another one, after the disk was pulled out."""
    now, known = details(disk["number"]), ("vendor", "model", "serial")
    if not now:
        raise drives.DriveError("the drive is not connected any more")
    if "serial" in disk and [now[k] for k in known] != [disk[k] for k in known]:
        raise drives.DriveError("another drive is connected in its place")


@contextlib.contextmanager
def hold(number, tries=25):
    """Close a drive's volumes and keep other programs off it. Needs administrator rights."""
    held = []
    try:
        for name in list(_all_volumes()):
            try:
                if number not in [n for n, _ in disks_of(name.rstrip("\\"))]:
                    continue
            except OSError:
                continue
            held.append(api.Device(name.rstrip("\\"), api.READ | api.WRITE))
            for left in reversed(range(tries)):
                try:
                    held[-1].control(0x90018)  # lock: fails while a file on it is open
                    break
                except OSError:
                    if not left:
                        raise drives.DriveError("a program is still using this drive. Close its files and "
                                                "folders, then try again") from None
                    time.sleep(0.2)
            held[-1].control(0x90020)  # dismount
        yield
    finally:
        for volume in held:
            volume.close()


def refresh(path):
    """Make Windows look at the drive again after it was unlocked or erased."""
    with api.Device(path, api.READ | api.WRITE) as disk:
        disk.control(0x70140)


def _device_node(number):
    """The entry of a disk in Windows' list of devices."""
    kind, size = api.Guid.of(DISK_INTERFACE), api.LONG()
    if api.cfgmgr32.CM_Get_Device_Interface_List_SizeW(ctypes.byref(size), ctypes.byref(kind), None, 0):
        raise drives.DriveError("Windows did not list its drives")
    room = ctypes.create_unicode_buffer(size.value + 1)
    api.cfgmgr32.CM_Get_Device_Interface_ListW(ctypes.byref(kind), None, room, size, 0)
    for path in filter(None, room[:size.value].split("\0")):
        try:
            with api.Device(path) as disk:
                if struct.unpack_from("<II", disk.control(0x2D1080, room=12))[1] != number:
                    continue
        except OSError:
            continue
        key = bytes(api.Guid.of(INSTANCE_ID[0])) + struct.pack("<I", INSTANCE_ID[1])
        name, kind_of, length = ctypes.create_unicode_buffer(400), api.LONG(), api.LONG(800)
        node = api.LONG()
        if not api.cfgmgr32.CM_Get_Device_Interface_PropertyW(
                path, ctypes.create_string_buffer(key, 20), ctypes.byref(kind_of), name, ctypes.byref(length), 0
                ) and not api.cfgmgr32.CM_Locate_DevNodeW(ctypes.byref(node), name.value, 0):
            return node.value
    raise drives.DriveError("the drive is not connected any more")


def eject(drive):
    """Like "Safely remove hardware": Windows writes everything out and lets go of the drive."""
    node = api.LONG(_device_node(int(re.search(r"\d+$", drive.path)[0])))
    if drive.usb:  # the USB case around the disk
        api.cfgmgr32.CM_Get_Parent(ctypes.byref(node), node, 0)
    reason, name = api.LONG(), ctypes.create_unicode_buffer(260)
    for _ in range(5):
        if not api.cfgmgr32.CM_Request_Device_EjectW(node, ctypes.byref(reason), name, 260, 0):
            return
        time.sleep(0.4)
    raise drives.DriveError("a program is still using this drive. Close its files and folders, then try again")


POWERSHELL = r"System32\WindowsPowerShell\v1.0\powershell.exe"
# Modules are loaded from Windows' own folder by name, as PowerShell would otherwise look in the user's first.
SCRIPT = """$ErrorActionPreference = 'Stop'; $ProgressPreference = 'SilentlyContinue'
$PSModuleAutoLoadingPreference = 'None'
'Microsoft.PowerShell.Utility', 'Microsoft.PowerShell.Management', 'Storage' | ForEach-Object {{
    Import-Module "$PSHOME\\Modules\\$_\\$_.psd1" }}
$n = {number}; Update-Disk -Number $n
if ((Get-Disk -Number $n).PartitionStyle -ne 'RAW') {{ Clear-Disk -Number $n -RemoveData -RemoveOEM -Confirm:$false }}
if ((Get-Disk -Number $n).PartitionStyle -eq 'RAW') {{ Initialize-Disk -Number $n -PartitionStyle GPT }}
$p = New-Partition -DiskNumber $n -UseMaximumSize -AssignDriveLetter
$null = $p | Format-Volume -FileSystem exFAT -NewFileSystemLabel '{label}' -Confirm:$false"""


def format_disk(number, label, run):
    """Give an erased drive one empty exFAT partition. Needs administrator rights."""
    if not re.fullmatch(r"[A-Za-z0-9_][A-Za-z0-9 _-]{0,10}", label):
        raise drives.DriveError("use 1 to 11 letters and numbers for the drive's name")
    room = ctypes.create_unicode_buffer(300)
    api.kernel32.GetSystemWindowsDirectoryW(room, 300)
    done = run([os.path.join(room.value, POWERSHELL), "-NoProfile", "-NonInteractive", "-Command",
                SCRIPT.format(number=int(number), label=label)],
               capture_output=True, text=True, timeout=600, creationflags=0x08000000)
    if done.returncode:
        raise drives.DriveError((done.stderr.strip().splitlines() or ["Windows gave no reason"])[0])
