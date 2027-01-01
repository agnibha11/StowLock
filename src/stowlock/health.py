"""Drive health from smartctl (smartmontools). Only reads from the drive; needs root."""
import json
import os
import subprocess

from .system import WINDOWS

TOOL = "/usr/sbin/smartctl"
BLOCK = "/sys/block"
# Sector counts that stay at zero on a sound drive.
BAD_SECTORS = {5: "replaced", 197: "waiting to be replaced", 198: "unreadable"}


def assess(data):
    """Turn smartctl's JSON into {"state", "notes", "temperature", "hours"}."""
    passed = (data.get("smart_status") or {}).get("passed")
    notes = []
    for item in (data.get("ata_smart_attributes") or {}).get("table") or ():
        count = (item.get("raw") or {}).get("value") or 0
        if item.get("id") in BAD_SECTORS and count:
            notes.append(f"{count:,} damaged sectors {BAD_SECTORS[item['id']]}")
    state = "failing" if passed is False else "warning" if notes else "good" if passed else "unknown"
    return {"state": state, "notes": notes,
            "temperature": (data.get("temperature") or {}).get("current"),
            "hours": (data.get("power_on_time") or {}).get("hours")}


def blocked(path):
    """True for a Seagate USB drive on the kernel's uas driver, which refuses to pass the question on."""
    folder = os.path.realpath(os.path.join(BLOCK, os.path.basename(path), "device"))
    fast = False
    while folder != os.path.dirname(folder):
        fast = fast or os.path.basename(os.path.realpath(os.path.join(folder, "driver"))) == "uas"
        try:
            with open(os.path.join(folder, "idVendor")) as file:
                return fast and file.read().strip() == "0bc2"
        except OSError:
            folder = os.path.dirname(folder)
    return False


def read(path, run=subprocess.run):
    """Ask one drive. Many USB cases need to be told that a SATA drive is inside."""
    if WINDOWS:
        from .windows import smart, transport
        link = transport.WindowsTransport(path)
        try:
            return assess(smart.read(link))
        finally:
            link.close()
    if not os.path.exists(TOOL):
        raise OSError("checking drive health needs smartmontools: sudo apt install smartmontools")
    found = {"state": "unknown", "notes": [], "temperature": None, "hours": None}
    for kind in ((), ("-d", "sat")):
        try:
            done = run([TOOL, "-j", "-H", "-A", *kind, path], capture_output=True, text=True, timeout=60)
            found = assess(json.loads(done.stdout))
        except subprocess.TimeoutExpired:
            raise OSError("the drive took too long to answer") from None
        except ValueError:
            continue
        if found["state"] != "unknown":
            break
    if found["state"] == "unknown" and blocked(path):
        found["blocked"] = True
    return found


def describe(found):
    if found.get("blocked"):
        return ["Health: Linux cannot read it from Seagate USB drives"]
    lines = [{"good": "Health: good",
              "warning": "Health: early signs of damage. Keep a second copy of your files",
              "failing": "Health: FAILING. Copy your files to another drive now",
              "unknown": "Health: this drive or its USB case does not report it"}[found["state"]]]
    lines += [note[0].upper() + note[1:] for note in found["notes"]]
    if found["temperature"] is not None:
        lines.append(f"Temperature: {found['temperature']} \u00b0C")
    if found["hours"] is not None:
        lines.append(f"In use for {found['hours']:,} hours")
    return lines
