import os
from datetime import datetime

import pytest

from stowlock import cli, config, daemon, drives, jobs, sync


@pytest.fixture
def pc(tmp_path, monkeypatch):
    """A computer with one connected drive, both inside tmp_path."""
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "config"))
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "state"))
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    for name in ("home/Documents", "usb", "card"):
        (tmp_path / name).mkdir(parents=True)
    plugged = [drives.Volume("/dev/sdx1", "U-1", "Stick", "exfat", 10**9, 10**8, str(tmp_path / "usb")),
               drives.Volume("/dev/sdy1", "C-1", "Card", "vfat", 10**9, 10**8, str(tmp_path / "card"))]
    monkeypatch.setattr(drives, "volumes", lambda: list(plugged))
    monkeypatch.setattr(os.path, "ismount", lambda p: os.path.isdir(p))
    return tmp_path, plugged


def test_backup_edit_restore_from_the_command_line(pc, capsys):
    home, _ = pc
    doc = home / "home/Documents/a.txt"
    doc.write_text("first")
    assert cli.main(["backup", "Docs", str(doc.parent), "--drive", "stick"]) == 0
    assert cli.main(["run", "Docs"]) == 0
    doc.write_text("second")
    assert cli.main(["run"]) == 0
    first = jobs.backup_sets()[0]["runs"][0]
    assert cli.main(["restore", "Docs", "--version", first, "--to", str(home / "out")]) == 0
    assert (home / "out/Documents/a.txt").read_text() == "first"
    assert cli.main(["restore", "Docs"]) == 1  # must say where to
    for command in (["jobs"], ["history"], ["restore"], ["drives"], ["profile"]):
        assert cli.main(command) == 0
    assert "Docs" in capsys.readouterr().out


def test_unplugged_drive_waits_and_writes_nothing(pc):
    home, plugged = pc
    (home / "home/Documents/a").write_text("x")
    jobs.add_backup("B", [str(home / "home/Documents")], plugged[0])
    usb = plugged.pop(0)
    with pytest.raises(jobs.DriveAway):
        jobs.run("B")
    os.rename(usb.mount, usb.mount + "-real")
    os.mkdir(usb.mount)  # same mount folder, different drive inside
    plugged.append(usb)
    with pytest.raises(FileNotFoundError):
        jobs.run("B")
    assert os.listdir(usb.mount) == []


def test_bad_jobs_are_refused(pc):
    home, plugged = pc
    docs, usb = str(home / "home/Documents"), plugged[0]
    for paths in ([], ["/nope"], [usb.mount], [str(home)], [docs, str(home / "home")]):
        with pytest.raises(jobs.JobError):
            jobs.add_backup("B", paths, usb)
    jobs.add_sync("S", docs, usb)
    for args in (("S", str(home / "home/Other")), ("T", docs), ("T", docs + "/inner")):
        with pytest.raises(jobs.JobError):
            jobs.add_sync(*args, usb)


def test_schedules():
    now = datetime(2027, 3, 10, 12, 0)  # a Wednesday
    due = lambda *a: jobs.last_due(jobs.schedule(*a), now)
    assert due("manual") is None
    assert due("daily", "11:00") == datetime(2027, 3, 10, 11)
    assert due("daily", "13:00") == datetime(2027, 3, 9, 13)
    assert due("weekly", "13:00", "wednesday") == datetime(2027, 3, 3, 13)
    assert due("weekly", "09:00", "tuesday") == datetime(2027, 3, 9, 9)
    assert due("monthly", "09:00") == datetime(2027, 3, 1, 9)
    with pytest.raises(jobs.JobError):
        jobs.schedule("daily", "25:00")


def test_service_runs_due_backup_live_sync_and_import(pc):
    home, plugged = pc
    clock, told = [100.0], []
    (home / "home/Documents/a").write_text("x")
    (home / "card/1.jpg").write_text("photo")
    jobs.add_backup("B", [str(home / "home/Documents")], plugged[0])
    mirror = jobs.add_mirror(plugged[0])
    jobs.set_auto_import(plugged[1], plugged[0])
    service = daemon.Service(lambda: clock[0], lambda *a: told.append(a))
    service.step()
    assert len(jobs.backup_sets()) == 1
    assert told == [("Import finished", "1 files copied from Card")]
    new = os.path.join(mirror["path"], "new/deep")
    os.makedirs(new)
    service.step()
    with open(new + "/file", "w") as f:
        f.write("live")
    service.step()
    there = jobs.folder(mirror, plugged[0].mount, "new/deep/file")
    assert not os.path.exists(there)  # still settling
    clock[0] += 5
    service.step()
    assert open(there).read() == "live"
    usb = plugged.pop(0)
    service.step()
    assert not service.watchers
    plugged.insert(0, usb)
    service.step()
    assert service.watchers
    service.close()


def test_service_reports_mass_deletion_once(pc):
    home, plugged = pc
    clock, told = [100.0], []
    mirror = jobs.add_mirror(plugged[0])
    for n in range(20):
        open(f"{mirror['path']}/{n}", "w").close()
    service = daemon.Service(lambda: clock[0], lambda *a: told.append(a))
    service.step()
    for n in range(20):
        os.unlink(f"{mirror['path']}/{n}")
    for _ in range(4):
        clock[0] += 1000
        service.step()
    assert len(told) == 1 and "paused" in told[0][0]
    assert cli.main(["run", "Mirror"]) == 1
    assert cli.main(["run", "Mirror", "--confirm-deletes"]) == 0
    service.close()


def test_guided_setup(pc, monkeypatch, capsys):
    home, _ = pc
    (home / "home/Documents/a").write_text("x")
    answers = iter(["Asha", "not-an-email"])
    monkeypatch.setattr("builtins.input", lambda _: next(answers))
    assert cli.main(["setup"]) == 1
    answers = iter(["Asha", "", "1", "y", "", "daily", "", "y", "", "n"])
    monkeypatch.setattr("builtins.input", lambda _: next(answers))
    assert cli.main(["setup"]) == 0
    data = config.load()
    assert data["profile"] == {"name": "Asha", "email": ""}
    assert [j["name"] for j in data["jobs"]] == ["My backup", "Mirror"]
    assert os.stat(config._path()).st_mode & 0o077 == 0


def test_locking_out_a_second_run(pc):
    _, plugged = pc
    job = jobs.add_mirror(plugged[0])
    with jobs._exclusive(job["id"]), pytest.raises(jobs.Busy):
        jobs.run("Mirror")


def test_names_are_safe_on_any_drive(pc):
    _, plugged = pc
    job = jobs.add_sync('a/b: "c"?. ', "~/x", plugged[0])
    assert job["folder"] == "a-b- -c--"
    assert config.safe_name("...") == "Item"


def test_restore_picks_the_named_drive(pc):
    home, plugged = pc
    (home / "home/Documents/a").write_text("x")
    for volume in plugged:
        jobs.add_backup("B" if volume is plugged[0] else "b2", [str(home / "home/Documents")], volume)
    jobs.run("B")
    jobs.run("b2")
    usb, card = (os.path.join(v.mount, "StowLock", config.load()["computer"], "Backups") for v in plugged)
    os.rename(card + "/b2", card + "/B")
    assert cli.main(["restore", "B", "--to", str(home / "o")]) == 1
    assert cli.main(["restore", "B", "--drive", "Card", "--to", str(home / "o")]) == 0


def test_old_lsblk_without_mountpoints_column():
    assert drives._mounts({"mountpoint": "/media/x"}) == ["/media/x"]
    assert drives._mounts({"mountpoint": None}) == []
    assert drives.is_system({"mountpoint": None, "children": [{"mountpoint": "/boot/efi"}]})
