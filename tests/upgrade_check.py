"""Set up jobs with an older StowLock and go on with the current one.

    python3 tests/upgrade_check.py old FOLDER     while the older version is installed
    python3 tests/upgrade_check.py new FOLDER     after the update
"""
import json
import os
import sys

STAGE, HOME = sys.argv[1], os.path.abspath(sys.argv[2])
sys.path[:] = [p for p in sys.path if os.path.abspath(p or ".") != os.path.dirname(os.path.abspath(__file__))]
os.environ.update(XDG_CONFIG_HOME=HOME + "/config", XDG_STATE_HOME=HOME + "/state", HOME=HOME + "/home")
import stowlock  # noqa: E402
from stowlock import backup, config, drives, jobs  # noqa: E402

USB, DOCS = HOME + "/usb", HOME + "/home/Documents"
for folder in (USB, DOCS):
    os.makedirs(folder, exist_ok=True)
drive = drives.Volume("/dev/sdx1", "U-1", "Stick", "exfat", 10**9, 10**8, USB)
drives.volumes = lambda: [drive]
os.path.ismount = os.path.isdir
print(STAGE, stowlock.__version__, os.path.dirname(stowlock.__file__))


def write(path, text):
    with open(path, "w") as file:
        file.write(text)


def read(path):
    with open(path) as file:
        return file.read()


doc = DOCS + "/a.txt"
if STAGE == "old":
    config.set_profile("Asha", "")
    with config.edit() as data:
        data["protected"].append("SERIAL1")
    jobs.add_backup("Docs", [DOCS], drive)
    jobs.add_backup("Plugged", [DOCS], drive, jobs.schedule("connect"))
    mirror = jobs.add_sync("Mirror", "~/Mirror", drive)
    write(mirror["path"] + "/both", "x")
    jobs.run("Mirror")
    for text in ("one", "two!"):
        write(doc, text)
        jobs.run("Docs")
    write(HOME + "/before.json", json.dumps(config.load()))
else:
    before, now = json.loads(read(HOME + "/before.json")), config.load()
    plugged = jobs.get("Plugged")["schedule"]
    assert plugged["every"] == "manual" and plugged["connect"], "only when connected, as before"
    for job in before["jobs"]:
        if "connect" not in job.get("schedule", {"connect": None}):  # since 0.8.0, plans can also run when connected
            job["schedule"].update({"every": "manual", "connect": True} if job["schedule"]["every"] == "connect" else
                                   {"connect": False})
    assert {k: now[k] for k in before} == before, (before, now)
    assert len(jobs.backup_sets()[0]["runs"]) == 2
    for _ in range(2):  # the first run of 0.8.1 saves a list with the whole paths, and copies nothing
        assert not jobs.run("Docs").changed and len(jobs.backup_sets()[0]["runs"]) == 3
    assert not jobs.run("Mirror").changed
    os.unlink(jobs.get("Mirror")["path"] + "/both")
    assert jobs.run("Mirror").removed == 1
    write(doc, "three")
    assert jobs.run("Docs").copied == 1
    found, = jobs.backup_sets()
    assert len(found["runs"]) == 4
    # Since 0.8.1, the drive has the whole path, and StowLock's own files there are hidden.
    store = found["store"].root
    assert read(f"{store}/current/{backup.full_label(DOCS)}/a.txt") == "three"
    assert {item.name for item in os.scandir(store) if not item.name.startswith(".")
            or not getattr(item.stat(), "st_file_attributes", 2) & 2} == {"current", "versions"}
    for run, text in zip(found["runs"], ("one", "two!", "two!", "three")):
        assert not jobs.restore(found, run, target=f"{HOME}/out{run}").problems
        assert read(f"{HOME}/out{run}/Documents/a.txt") == text
    write(doc, "newer")
    result = jobs.restore(found)
    assert read(doc) == "three" and [read(p) for p in result.conflicts] == ["newer"]
    print("PASSED")
