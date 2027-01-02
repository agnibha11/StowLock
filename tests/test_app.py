import dataclasses
import json
import os
import shutil
import stat
import subprocess
import sys
from datetime import datetime, timedelta

import pytest

from stowlock import awake, cli, config, daemon, drives, fsops, jobs, popup, security, status, sync
from test_files import kept, lead_away, write


@pytest.fixture
def pc(tmp_path, monkeypatch):
    """A computer with one connected drive, both inside tmp_path."""
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "config"))
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "state"))
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    monkeypatch.setenv("USERPROFILE", str(tmp_path / "home"))  # the same on Windows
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
    jobs.run("B")
    usb = plugged.pop(0)
    with pytest.raises(jobs.DriveAway):
        jobs.run("B")
    os.rename(usb.mount, usb.mount + "-real")
    os.mkdir(usb.mount)  # same mount folder, different drive inside
    plugged.append(usb)
    with pytest.raises(FileNotFoundError):
        jobs.run("B")
    assert os.listdir(usb.mount) == []


def test_a_job_says_when_only_its_drives_name_is_there(pc, capsys):
    """After a reset the drive has its old name, but it is a new one. Its old plans must not look as if they ran."""
    home, plugged = pc
    job = jobs.add_backup("B", [str(home / "home/Documents")], plugged[0])
    usb = plugged.pop(0)
    before = os.listdir(usb.mount)
    assert jobs.away(job, plugged) == "waiting for the drive"
    with pytest.raises(jobs.DriveAway, match="Stick is not connected. B will wait for it"):
        jobs.run("B")
    plugged.append(dataclasses.replace(usb, uuid="U-2"))
    assert "another drive named Stick" in jobs.away(job, plugged) and "erased" in jobs.away(job, plugged)
    with pytest.raises(jobs.DriveAway, match="B was made for another drive named Stick, or before it was erased"):
        jobs.run("B")
    assert os.listdir(usb.mount) == before
    assert cli.main(["jobs"]) == 0 and "made for another drive named Stick" in capsys.readouterr().out
    plugged.append(usb)  # both are there
    assert jobs.run("B").problems == [] and jobs.away(job, plugged) == "waiting for the drive"
    cli.main(["jobs"])
    assert "another drive" not in capsys.readouterr().out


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
    assert due("hourly") == datetime(2027, 3, 10, 11) and due("10min") == datetime(2027, 3, 10, 11, 50)
    with pytest.raises(jobs.JobError):
        jobs.schedule("daily", "25:00")


def test_frequencies_in_minutes_count_from_the_end_of_a_backup():
    job = {"type": "backup", "schedule": jobs.schedule("10min"), "last_ok": None}
    moment = datetime(2027, 3, 10, 12, 0)

    def due(minutes):
        return jobs.is_due(job, moment + timedelta(minutes=minutes))
    assert due(0)
    job.update(last_ok=moment.isoformat(), took=3)
    assert not due(0) and not due(10) and due(10.1)
    job["took"] = 25 * 60  # it takes longer than the time between two
    assert not due(25) and not due(35) and due(35.1)
    job.update(last_ok=(moment + timedelta(minutes=33)).isoformat(), took=1)  # by hand, soon after
    assert not due(34) and due(44)
    for every, minutes in (("30min", 30), ("hourly", 60)):
        job["schedule"] = jobs.schedule(every)
        assert not due(33 + minutes - 1) and due(33 + minutes + 1)


def test_plans_of_earlier_versions_keep_their_times(pc, capsys):
    """Until 0.7.1, "when connected" was one of the frequencies."""
    home, plugged = pc
    for name in "ABC":
        jobs.add_backup(name, [str(home / "home/Documents")], plugged[0], keep=30)
    with open(config._path()) as file:
        data = json.load(file)
    for job, every in zip(data["jobs"], ("connect", "hourly", "manual")):
        job["schedule"] = {"every": every, "at": "18:00", "day": "monday"}
    with open(config._path(), "w") as file:
        json.dump(data, file)
    plans = [jobs.get(name)["schedule"] for name in "ABC"]
    assert [(p["every"], p["connect"]) for p in plans] == [("manual", True), ("hourly", False), ("manual", False)]
    assert [jobs.automatic(jobs.get(name)) for name in "ABC"] == [True, True, False]
    assert [jobs.when(p) for p in plans] == ["when connected", "every hour", "only by hand"]
    assert all(jobs.get(name)["keep"] == 30 for name in "ABC")
    assert cli.main(["edit", "A", "--every", "10min"]) == 0 and cli.main(["jobs"]) == 0
    assert "(every 10 minutes and when connected, on Stick" in capsys.readouterr().out
    assert cli.main(["edit", "A", "--no-connect", "--at", "07:00"]) == 0
    assert jobs.get("A")["schedule"] == {"every": "10min", "at": "07:00", "day": "monday", "connect": False}
    assert cli.main(["edit", "A", "--connect"]) == 0 and jobs.get("A")["schedule"]["connect"]
    assert cli.main(["backup", "New", str(home / "home/Documents"), "--drive", "stick", "--every", "30min", "--connect"]) == 0
    assert jobs.get("New")["schedule"] == jobs.schedule("30min", connect=True) and jobs.get("New")["keep"] == 15


def test_backups_every_ten_minutes_are_quiet(pc):
    home, plugged = pc
    clock, told, FakePopup.made = [0.0], [], []
    began, docs = datetime.now().replace(microsecond=0), home / "home/Documents"
    (docs / "a").write_text("1")
    jobs.add_backup("B", [str(docs)], plugged[0], jobs.schedule("10min", connect=True))
    service = daemon.Service(lambda: clock[0], lambda *a: told.append(a), FakePopup)

    def later(minutes):
        """The job ran the given time ago."""
        with config.edit() as data:
            data["jobs"][0]["last_ok"] = (datetime.now() - timedelta(minutes=minutes)).isoformat(timespec="seconds")
        clock[0] += minutes * 60
        service.step()
    service.step(began)
    assert [t[0] for t in told] == ["Backup complete: B"] and FakePopup.made[0].eager and FakePopup.made[0].states
    later(9)
    assert len(FakePopup.made) == 1, "not before its time"
    later(11)
    assert len(FakePopup.made) == 2 and len(config.history()) == 1, "nothing changed, so there is nothing to report"
    (docs / "a").write_text("22")
    later(11)
    assert len(config.history()) == 2 and len(jobs.backup_sets()[0]["runs"]) == 2
    assert len(told) == 1 and not any(window.states for window in FakePopup.made[1:]), "no window and no message"
    service.close()


def test_a_problem_that_stays_is_reported_once(pc, monkeypatch):
    home, plugged = pc
    clock, told, FakePopup.made = [0.0], [], []
    jobs.add_backup("B", [fill(home / "home/Documents")], plugged[0], jobs.schedule("10min"))
    service = daemon.Service(lambda: clock[0], lambda *a: told.append(a), FakePopup)
    real, problems, broken = jobs.BackupSet.run, [["/a", "it is in use"]], []

    def run(self, *args, **more):
        if broken:
            raise OSError(28, "No space left on device")
        found = real(self, *args, **more)
        self.result.problems = list(problems)
        return found
    monkeypatch.setattr(jobs.BackupSet, "run", run)

    def again(times=3):
        for _ in range(times):
            with config.edit() as data:
                data["jobs"][0]["last_ok"] = None
            clock[0] += 700
            service.step()
        return len(told), len(config.history())
    assert again() == (1, 1) and "1 file needs attention" in told[0][1]
    broken.append(1)
    assert again() == (2, 2) and told[1][0] == "B did not finish"
    broken.clear(), problems.clear()
    assert again() == (2, 3) and not config.history()[0]["problems"], "the reports say that it works again"
    problems.append(["/b", "it is in use"])
    assert again() == (3, 4)


def test_exit_stops_everything_until_the_drive_is_connected_again(pc):
    home, plugged = pc
    clock, told, shown, FakePopup.made = [100.0], [], [], []
    docs = fill(home / "home/Documents", 9)
    jobs.add_backup("B", [docs], plugged[0], jobs.schedule("10min", connect=True))
    mirror = jobs.add_sync("Mirror", "~/Mirror", plugged[0])
    fill(home / "home/Mirror")
    jobs.set_auto_import(plugged[1], plugged[0])
    (home / "card/1.jpg").write_text("photo")
    service = daemon.Service(lambda: clock[0], lambda *a: told.append(a), FakePopup, icon=shown.append)
    usb = plugged[0]
    status.leave({usb.uuid, "other"})
    for _ in range(3):
        clock[0] += 5
        service.step()
    assert not config.history() and not told and not service.watchers and not any(shown)
    assert status.left() == {usb.uuid}, "what is not connected can start later"
    plugged.pop(0)
    service.step()
    assert not status.left()
    plugged.insert(0, usb)
    service.step()
    assert {r["name"] for r in config.history()} == {"B", "Mirror", "Import from Card"} and shown[-1]
    # Live sync ends too, and goes on with what happened meanwhile once StowLock is opened.
    status.leave({usb.uuid})
    service.step()
    assert not service.watchers and shown[-1] is False
    with open(os.path.join(mirror["path"], "new"), "w") as file:
        file.write("x")
    clock[0] += 60
    service.step()
    there = jobs.folder(mirror, usb.mount, "new")
    assert not os.path.exists(there)
    status.leave(())
    service.step()
    assert os.path.exists(there)
    service.close()


def test_exit_stops_a_backup_in_progress(pc, monkeypatch):
    home, plugged = pc
    clock, told, FakePopup.made = [100.0], [], []
    docs = fill(home / "home/Documents", 9)
    jobs.add_backup("B", [docs], plugged[0], jobs.schedule(connect=True))
    monkeypatch.setattr(jobs.time, "monotonic", lambda: clock[0])

    class Leaving(FakePopup):
        def report(self, state):
            super().report(state)
            clock[0] += 2
            if state.get("number") == 3:
                status.leave({"U-1"})
    service = daemon.Service(lambda: clock[0], lambda *a: told.append(a), Leaving)
    service.step()
    record, = config.history()
    assert record["note"] == "Stopped, as StowLock was closed" and record["ok"] and not told
    assert 2 <= record["copied"] < 9 and FakePopup.made[0].end is None and not status.running()
    service.step()
    assert len(config.history()) == 1
    status.leave(())
    service.popup = FakePopup
    service.step()
    assert jobs.get("B")["last_ok"] and config.history()[0]["copied"] + record["copied"] >= 9
    assert cli.main(["run", "B"]) == 0
    status.leave({"U-1"})
    assert cli.main(["run", "B"]) == 0, "someone asked for this one"


@pytest.mark.skipif(os.name == "nt", reason="there is always a screen")
def test_without_a_screen_the_windows_say_so(tmp_path):
    env = {k: v for k, v in os.environ.items() if k not in ("DISPLAY", "WAYLAND_DISPLAY")}
    env.update(GDK_BACKEND="x11", XDG_CONFIG_HOME=str(tmp_path), XDG_STATE_HOME=str(tmp_path),
               PYTHONPATH=os.path.join(os.path.dirname(__file__), "..", "src"))
    done = subprocess.run([sys.executable, "-m", "stowlock.gui.progress", "A", "Stick"], env=env, stdin=subprocess.DEVNULL,
                          capture_output=True, text=True, timeout=60)
    assert done.returncode == popup.NO_WINDOW, done.stderr
    done = subprocess.run([sys.executable, "-m", "stowlock", "gui"], env=env, capture_output=True, text=True, timeout=60)
    assert done.returncode == 1 and "All commands work without it" in done.stderr


def test_a_new_progress_window_replaces_the_one_before(monkeypatch):
    real = popup.subprocess.Popen
    monkeypatch.setattr(popup.subprocess, "Popen", lambda args, **more: real(
        [sys.executable, "-c", "import time; time.sleep(60)"], **more))
    monkeypatch.setattr(popup.status, "window_shown", lambda: False)
    first, second = popup.Popup("A", "Stick"), popup.Popup("B", "Stick")
    first._progress({"phase": "look"})
    first.finish(True, "Done")
    assert first.process.poll() is None, "the result stays"
    second._progress({"phase": "look"})
    try:
        assert first.process.poll() is not None and second.process.poll() is None
    finally:
        second.dismiss()
    assert second.process.poll() is not None


def test_service_runs_due_backup_live_sync_and_import(pc):
    home, plugged = pc
    clock, told = [100.0], []
    (home / "home/Documents/a").write_text("x")
    (home / "card/1.jpg").write_text("photo")
    jobs.add_backup("B", [str(home / "home/Documents")], plugged[0])
    mirror = jobs.add_sync("Mirror", "~/Mirror", plugged[0])
    jobs.set_auto_import(plugged[1], plugged[0])
    service = daemon.Service(lambda: clock[0], lambda *a: told.append(a), FakePopup)
    service.step()
    assert len(jobs.backup_sets()) == 1
    assert told == [("Backup complete: B", "1 file copied (1 B)"), ("Import finished", "1 file copied from Card")]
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


class FakePopup:
    made = []

    def __init__(self, name, drive, eager, missing):
        self.eager, self.states, self.end = eager, [], None
        self.made.append(self)

    def report(self, state):
        self.states.append(state)

    def finish(self, ok, text):
        self.end = (ok, text)

    def close(self):
        pass


def test_plan_runs_once_each_time_the_drive_is_connected(pc):
    home, plugged = pc
    clock, told, FakePopup.made = [100.0], [], []
    doc = home / "home/Documents/a"
    doc.write_bytes(b"x" * 3_000_000)
    (home / "home/Documents/b").write_text("yy")
    job = jobs.add_backup("B", [str(doc.parent)], plugged[0], jobs.schedule("connect"))
    usb = plugged.pop(0)
    service = daemon.Service(lambda: clock[0], lambda *a: told.append(a), FakePopup)
    service.step()
    assert not told
    plugged.insert(0, usb)
    for _ in range(3):
        service.step()
    assert told == [("Backup complete: B", "2 files copied (3.0 MB)")]
    first, = FakePopup.made
    assert first.eager and first.states[0] == {"phase": "look"} and first.end[0]
    done = [s["done"] for s in first.states[1:]]
    assert done == sorted(done) and done[0] == 0 and done[-1] == first.states[-1]["total"] == 3_000_002
    for _ in range(2):  # every new connection, even with nothing to copy
        plugged.pop(0)
        service.step()
        plugged.insert(0, usb)
        service.step(datetime(2099, 1, 1))
        service.step()
    assert len(told) == 3 and "up to date" in told[-1][1]
    # Started by hand after connecting: not repeated.
    plugged.pop(0)
    service.step()
    plugged.insert(0, usb)
    service._arrivals({usb.uuid: usb}, [job], datetime.now())
    jobs.run("B")
    service.step()
    assert len(told) == 3


def test_a_backup_from_the_window_is_not_repeated_in_the_background(pc, monkeypatch):
    """The setup page starts the first backup and then the background program."""
    home, plugged = pc
    told, FakePopup.made = [], []
    (home / "home/Documents/a").write_text("x")
    for name in ("before", "meanwhile"):
        jobs.add_backup(name, [str(home / "home/Documents")], plugged[0], jobs.schedule("connect"))
    jobs.run("before")
    service = daemon.Service(lambda: 100.0, lambda *a: told.append(a), FakePopup)
    real, listing = jobs.run, drives.volumes

    def slow():  # the window's backup ends while the background program still looks at the drives
        monkeypatch.setattr(drives, "volumes", listing)
        real("meanwhile")
        return listing()
    monkeypatch.setattr(drives, "volumes", slow)
    for _ in range(3):
        service.step()
    assert sorted(r["name"] for r in config.history()) == ["before", "meanwhile"] and not told


def test_a_backup_counts_as_done_before_another_one_can_start(pc, monkeypatch):
    home, plugged = pc
    (home / "home/Documents/a").write_text("x")
    jobs.add_backup("B", [str(home / "home/Documents")], plugged[0])
    seen, real = [], config.leave_card

    def card(mount):
        seen.append(jobs.get("B")["last_ok"])
        real(mount)
    monkeypatch.setattr(config, "leave_card", card)
    jobs.run("B")
    assert seen == [jobs.get("B")["last_ok"]] and seen[0]


def test_interrupted_plan_goes_on_at_the_next_connection(pc, monkeypatch):
    home, plugged = pc
    told, FakePopup.made = [], []
    (home / "home/Documents/a").write_text("x")
    jobs.add_backup("B", [str(home / "home/Documents")], plugged[0], jobs.schedule("connect"))
    service = daemon.Service(lambda: 100.0, lambda *a: told.append(a), FakePopup)
    real = jobs.run

    def broken(key, meter=None, **_):
        meter({"phase": "look"})
        raise OSError(19, "the drive was unplugged")
    monkeypatch.setattr(jobs, "run", broken)
    service.step()
    service.step()
    assert told == [("B did not finish", "the drive was unplugged")]
    assert len(FakePopup.made) == 1 and FakePopup.made[0].end == (False, "the drive was unplugged")
    monkeypatch.setattr(jobs, "run", real)
    usb = plugged.pop(0)
    service.step()
    plugged.insert(0, usb)
    service.step()
    assert told[-1][0] == "Backup complete: B"


@pytest.mark.parametrize("films, speed", ((0, 25e6), (1, 25e6), (1, 8e6), (3, 60e6)))
def test_time_left_is_close_for_small_files_and_for_films(films, speed):
    """Small files take the same time each, whatever their size, and are copied first. How fast the drive
    writes a film is not known before the first one, so until then the estimate can only be rough."""
    sizes, total_time = [3000] * 600 + [650 * 10**6] * films, 600 * 0.033 + films * 650e6 / speed
    left, now, done, total = popup.TimeLeft(), 1000.0, 0, sum(sizes)
    began, guesses = now, []
    for number, size in enumerate(sizes, 1):
        for piece in [size] if size < 10**6 else [10**6] * (size // 10**6):
            guess = left.update({"done": done, "total": total, "number": number, "count": len(sizes)}, now)
            guesses.append((now - began, guess))
            now += 0.033 if size < 10**6 else piece / speed
            done += piece
    assert all(guess is None for spent, guess in guesses if spent < 4)
    for spent, guess in guesses:
        rest = total_time - spent
        if spent > 6 and not 20 < spent < 45:  # it has to notice that the films have begun
            assert guess is not None and rest / 2.5 - 15 <= guess <= rest * 2.5 + 15, (spent, rest, guess)


@pytest.mark.parametrize("moment", (pytest.param(5, marks=pytest.mark.skipif(
    os.name == "nt", reason="Windows does not rename a folder with open files")), 9))
def test_pulled_out_during_a_backup(pc, monkeypatch, moment):
    """In the middle of a group of files, and between two groups."""
    home, plugged = pc
    docs, usb = home / "home/Documents", home / "usb"
    for n in range(30):
        (docs / f"{n:02}").write_text("x" * n)
    jobs.add_backup("B", [str(docs)], plugged[0], jobs.schedule("connect"))
    tried = []

    def pull(state):
        if not usb.exists():
            tried.append(state.get("name"))
        elif state.get("number") == moment:
            usb.rename(home / "away")
    with pytest.raises(OSError, match="the drive was unplugged"):
        jobs.run("B", meter=pull)
    assert len(set(tried)) < 3, "it stops at once instead of failing for every file"
    assert config.history()[0]["error"] == "the drive was unplugged" and not usb.exists()
    (home / "away").rename(usb)
    assert jobs.run("B").copied == (30 if moment == 5 else 22)  # a group that was cut off starts again
    item, = jobs.backup_sets()
    assert jobs.restore(item, target=str(home / "out")).copied == 30


def test_progress_window_can_be_missing_or_closed(monkeypatch):
    for code in (3, 0):
        missing = []
        real = popup.subprocess.Popen
        monkeypatch.setattr(popup.subprocess, "Popen", lambda args, code=code, **k: real(
            [sys.executable, "-c", f"raise SystemExit({code})"], **k))
        window = popup.Popup("B", "Stick", missing=lambda: missing.append(1))
        window._progress({"phase": "look"})
        window.process.wait()
        for number in range(3):
            window._progress({"phase": "copy", "name": "é" * 500, "number": number})
        window.finish(True, "ok")
        assert len(missing) == (code == 3)
        monkeypatch.undo()


def test_window_opens_only_for_a_locked_drive(pc, monkeypatch, capsys):
    plugged, shown, told = [], [], []
    ours = drives.Drive("/dev/sdx", "One Touch", "S-1", 10**12, True)
    other = drives.Drive("/dev/sdy", "Stick", "S-2", 10**9, True)
    files = drives.Volume("/dev/sdx1", "U", "One", "exfat", 1, 1, None)
    monkeypatch.setattr(drives, "external", lambda: list(plugged))
    works = [True]
    service = daemon.Service(lambda: 1.0, lambda *a: told.append(a), show=lambda: shown.append(1) or works[0])

    def connect(*found):
        plugged[:] = found
        for _ in range(6):
            service.step()
        return len(shown)
    assert connect(ours) == 0  # never protected through StowLock
    security.remember("status", "/dev/sdx")
    security.remember("unlock", "/dev/sdx")
    security.remember("unlock", "/dev/sdx")
    assert config.load()["protected"] == ["S-1"]
    assert connect(ours) == 0  # it was already there
    assert connect() == 0 and connect(other) == 0
    assert connect(ours, other) == 1 and connect(ours, other) == 1
    ours.volumes.append(files)
    assert connect() == 1 and connect(ours) == 1, "its files can be read, so there is nothing to unlock"
    ours.volumes.clear()
    assert cli.main(["service", "--auto-open", "off"]) == 0
    assert connect() == 1 and connect(ours) == 1
    assert cli.main(["service", "--auto-open", "on"]) == 0
    assert connect(ours) == 1
    works[0] = False  # no desktop window, as on Ubuntu 20.04
    assert not told and connect() == 1 and connect(ours) == 2 and "to unlock it" in told[0][1].replace(
        "unlock it with: stowlock security unlock", "to unlock it")
    security.remember("disable", "/dev/sdx")
    assert config.load()["protected"] == [] and connect() == 2 and connect(ours) == 2


def test_window_opens_for_a_drive_locked_on_another_system(pc, monkeypatch):
    plugged, shown = [], []
    monkeypatch.setattr(drives, "external", lambda: list(plugged))
    service = daemon.Service(lambda: 1.0, lambda *a: None, show=lambda: shown.append(1) or True)
    locked = drives.Drive("/dev/sdx", "Seagate One Touch w/PW", "S-1", 10**12, True)
    stick = drives.Drive("/dev/sdy", "SanDisk Ultra", "S-2", 10**9, True)
    plugged[:] = [locked]
    for _ in range(8):
        service.step()
    assert not shown  # it was there when the service started
    plugged[:] = []
    service.step()
    plugged[:] = [locked, stick]
    for _ in range(daemon.BLANK - 1):
        service.step()
    assert not shown  # its files may still be on their way
    for _ in range(5):
        service.step()
    assert shown == [1]  # once, and never for a stick that cannot have a password
    plugged[:] = []
    service.step()
    plugged[:] = [locked]
    service.step()
    locked.volumes.append(drives.Volume("/dev/sdx1", "U", "One", "exfat", 1, 1, None))
    for _ in range(8):
        service.step()
    assert shown == [1]


def test_everything_but_the_password_works_on_any_drive(pc, monkeypatch):
    home, plugged = pc
    drive, docs = plugged[0], home / "home/Documents"
    stick = drives.Drive("/dev/sdx", "SanDisk Ultra", "S-9", 10**10, True, [drive])
    monkeypatch.setattr(drives, "external", lambda: [stick])
    assert not security.supported(stick.name)
    with pytest.raises(security.SecurityError, match="does not change passwords"):
        security.refuse_other_brands({"vendor": "SanDisk", "model": "Ultra"})
    (docs / "a").write_text("one")
    jobs.add_backup("B", [str(docs)], drive, jobs.schedule("connect"))
    jobs.add_sync("Mirror", str(home / "home/Mirror"), drive)
    (home / "home/Mirror/m").write_text("two")
    service = daemon.Service(lambda: 1.0, lambda *a: None, popup=FakePopup, show=lambda: pytest.fail("no password"))
    service.step()
    service.close()
    assert jobs.run("Mirror").copied + jobs.run("Mirror").copied <= 1
    there = jobs.folder(jobs.get("Mirror"), drive.mount)
    with open(os.path.join(there, "m")) as file:
        assert file.read() == "two"
    item, = jobs.backup_sets()
    assert jobs.restore(item, target=str(home / "out")).copied == 1
    card = drives.Volume("/dev/sdy1", "CARD", "Camera", "vfat", 1, 1, str(home / "card"))
    (home / "card/photo.jpg").write_text("p")
    assert jobs.run_import(card, drive).copied == 1


def test_a_wrong_clock_after_switching_systems_skips_no_backup(pc):
    home, plugged = pc
    docs, clock = home / "home/Documents", [0.0]
    (docs / "a").write_text("one")
    jobs.add_backup("C", [str(docs)], plugged[0], jobs.schedule("connect"))
    jobs.add_backup("D", [str(docs)], plugged[0], jobs.schedule("daily", "00:00"))
    for name in "CD":
        jobs.run(name)
    now = datetime.now()
    assert not jobs.is_due(jobs.get("D"), now)
    with config.edit() as data:  # both ran while the clock was some hours ahead
        for job in data["jobs"]:
            job["last_ok"] = (now + timedelta(hours=5, minutes=30)).isoformat(timespec="seconds")
    (docs / "a").write_text("second")
    service = daemon.Service(lambda: clock[0], lambda *a: None, popup=FakePopup)
    for _ in range(3):
        service.step()
        clock[0] += 5
    service.close()
    assert [len(i["runs"]) for i in jobs.backup_sets()] == [2, 2]  # each once more, not at every step
    assert datetime.fromisoformat(jobs.get("C")["last_ok"]) < now + timedelta(minutes=5)


def test_windows_and_ubuntu_on_one_computer_stay_apart(pc, monkeypatch):
    """The same drive, used from both systems of one computer, each with its own settings."""
    home, plugged = pc
    drive, docs = plugged[0], home / "home/Documents"
    config.set_profile("Asha", "asha@example.com")
    (docs / "a").write_text("from ubuntu")
    jobs.add_backup("My backup", [str(docs)], drive, jobs.schedule("connect"))
    jobs.run("My backup")
    first = config.load()["computer"]
    here, there = ("Windows", "Ubuntu") if config.system.WINDOWS else ("Ubuntu", "Windows")
    assert first.endswith(f" ({here})")
    monkeypatch.setenv("XDG_CONFIG_HOME", str(home / "other-config"))
    monkeypatch.setenv("XDG_STATE_HOME", str(home / "other-state"))
    monkeypatch.setattr(config.system, "WINDOWS", here == "Ubuntu")
    second = config.load()["computer"]
    monkeypatch.setattr(config.system, "WINDOWS", here == "Windows")
    assert second == first.replace(f"({here})", f"({there})") and config.load()["profile"] is None
    with config.edit() as data:
        data["computer"] = second
    card = config.read_card(drive.mount)
    assert (card["name"], card["computers"]) == ("Asha", [first])
    config.set_profile(card["name"], card["email"])
    (docs / "a").write_text("from windows")
    jobs.add_backup("My backup", [str(docs)], drive, jobs.schedule("connect"))  # its own plan, same name
    service = daemon.Service(lambda: 1.0, lambda *a: None, popup=FakePopup, show=lambda: True)
    service.step()  # the drive is connected: the backup of this system runs by itself
    service.close()
    found = {item["computer"]: item for item in jobs.backup_sets()}
    assert set(found) == {first, second} and all(len(i["runs"]) == 1 for i in found.values())
    for name, text in ((first, "from ubuntu"), (second, "from windows")):
        with open(kept(found[name]["store"].root, home / "home/Documents") / "a") as file:
            assert file.read() == text
    assert config.read_card(drive.mount)["computers"] == sorted([first, second])
    os.unlink(config._card(drive.mount))  # as on a drive set up with an earlier version
    jobs.run("My backup")
    assert config.read_card(drive.mount)["name"] == "Asha"
    with pytest.raises(jobs.JobError, match="another computer"):
        jobs.restore(found[first])
    assert jobs.restore(found[first], target=str(home / "out")).copied == 1
    (home / "x/StowLock").mkdir(parents=True)
    for broken in ("", "[]", '{"name": "x"}', "{"):
        for name in "profile.json", ".profile.json":
            (home / "x/StowLock" / name).write_text(broken)
            assert config.read_card(str(home / "x")) is None


def test_paused_jobs_wait_and_resume(pc):
    home, plugged = pc
    told, FakePopup.made = [], []
    (home / "home/Documents/a").write_text("x")
    jobs.add_backup("B", [str(home / "home/Documents")], plugged[0], jobs.schedule("connect"))
    mirror = jobs.add_sync("Mirror", "~/Mirror", plugged[0])
    assert cli.main(["pause", "B"]) == cli.main(["pause", "Mirror"]) == 0
    service = daemon.Service(lambda: 100.0, lambda *a: told.append(a), FakePopup)
    service.step()
    assert not told and not service.watchers and not jobs.get("Mirror")["last_ok"]
    assert cli.main(["run", "B"]) == 0  # by hand still works
    (home / "home/Documents/b").write_text("x")
    with config.edit() as data:
        data["jobs"][0]["last_ok"] = None
    assert cli.main(["resume", "B"]) == cli.main(["resume", "Mirror"]) == 0
    service.step()
    assert told[-1][0] == "Backup complete: B" and mirror["id"] in service.watchers
    service.close()


def test_pausing_stops_a_backup_in_progress_and_loses_nothing(pc, monkeypatch):
    home, plugged = pc
    for n in range(5):
        (home / f"home/Documents/{n}").write_text("x" * 1000)
    job = jobs.add_backup("B", [str(home / "home/Documents")], plugged[0], jobs.schedule("connect"))
    clock, seen = [0.0], []
    monkeypatch.setattr(jobs.time, "monotonic", lambda: clock[0])

    def meter(state):
        seen.append(state)
        clock[0] += 2
        if state.get("number") == 3:
            jobs.pause("B")
    with pytest.raises(jobs.Paused):
        jobs.run("B", meter=meter)
    place = jobs.folder(job, plugged[0].mount)
    assert seen[-1]["number"] == 3 and not jobs.get("B")["last_ok"]
    stop, = config.history()
    assert stop["ok"] and stop["note"] == "Paused" and stop["copied"] == 2 and not status.running()
    assert not [f for _, _, names in os.walk(place) for f in names if "tmp-" in f]
    jobs.pause("B", False)
    assert jobs.run("B").copied == 3 and not jobs.run("B").changed
    target = home / "out"
    jobs.restore(jobs.backup_sets()[0], target=str(target))
    assert sorted(os.listdir(target / "Documents")) == list("01234")


@pytest.fixture
def during(pc, monkeypatch):
    """Runs a job, and does something while it copies its third file."""
    clock = [0.0]
    monkeypatch.setattr(jobs.time, "monotonic", lambda: clock[0])

    def go(key, act, **more):
        done = []

        def look(number):
            clock[0] += 2
            if number == 3 and not done:
                done.append(1)
                act()
        if jobs.get(key)["type"] == "backup":
            return jobs.run(key, meter=lambda state: look(state.get("number")), **more)
        return jobs.run(key, progress=lambda number, *_: look(number), **more)
    return go


def fill(folder, count=5):
    folder.mkdir(exist_ok=True)
    for n in range(count):
        (folder / str(n)).write_text("x" * 1000)
    return str(folder)


def test_new_folders_are_used_at_once_by_a_backup_in_progress(pc, during):
    home, plugged = pc
    docs, music = fill(home / "home/Documents"), fill(home / "home/Music", 4)
    jobs.add_backup("B", [docs], plugged[0], jobs.schedule("connect"))
    result = during("B", lambda: jobs.update("B", sources=[docs, music], name="Both"))
    assert result.copied == 9 and not result.problems, "what was copied before counts too"
    item, = jobs.backup_sets()
    assert len(item["runs"]) == 1 and len(item["store"].files(item["runs"][0])) == 9
    record, = config.history()
    assert record["ok"] and record["copied"] == 9 and record["name"] == "Both" and jobs.get("Both")["last_ok"]
    result = during("Both", lambda: None)
    assert not result.changed
    # A folder that is taken away meanwhile moves to the older versions, and is not deleted.
    for n in range(3):
        (home / f"home/Music/new{n}").write_text("x")
    result = during("Both", lambda: jobs.update("Both", sources=[music]))
    assert (result.copied, result.removed) == (3, 5)
    item, = jobs.backup_sets()
    assert jobs.restore(item, item["runs"][0], target=str(home / "out")).copied == 9


def test_a_change_at_the_last_moment_is_not_forgotten(pc, monkeypatch):
    home, plugged = pc
    docs, music = fill(home / "home/Documents"), fill(home / "home/Music")
    jobs.add_backup("B", [docs], plugged[0], jobs.schedule("connect"))
    real, rounds = jobs.BackupSet.prune, []

    def last(self, keep):
        rounds.append(keep)
        if len(rounds) == 1:
            jobs.update("B", sources=[docs, music], keep=7)
        return real(self, keep)
    monkeypatch.setattr(jobs.BackupSet, "prune", last)
    assert jobs.run("B").copied == 10 and rounds == [15, 7]


def test_fewer_or_more_versions_count_for_a_backup_in_progress(pc, during):
    home, plugged = pc
    docs = fill(home / "home/Documents")
    jobs.add_backup("B", [docs], plugged[0], keep=2)
    for n in range(2):
        jobs.run("B")
        (home / f"home/Documents/more{n}").write_text("x")
    fill(home / "home/Documents/Sub")
    result = during("B", lambda: jobs.update("B", keep=0, schedule=jobs.schedule("connect")))
    assert result.copied == 6  # all in one go, as only the folders change what is copied
    assert len(jobs.backup_sets()[0]["runs"]) == 3


@pytest.mark.parametrize("kind", ("backup", "sync"))
def test_removing_a_job_stops_its_run(pc, during, kind):
    home, plugged = pc
    docs = fill(home / "home/Documents", 9)
    job = (jobs.add_backup if kind == "backup" else jobs.add_sync)("B", [docs] if kind == "backup" else docs, plugged[0])
    with pytest.raises(jobs.Removed):
        during("B", lambda: jobs.remove("B"))
    assert not config.load()["jobs"] and not status.running()
    left = [f for _, _, names in os.walk(jobs.folder(job, plugged[0].mount)) for f in names]
    assert 2 <= sum(f.isdigit() for f in left) < 9 and not [f for f in left if "tmp-" in f]
    assert sorted(os.listdir(docs)) == list("012345678")
    record, = config.history()
    assert record["ok"] and record["note"] == "Stopped, as the job was removed"
    with jobs._exclusive(job["id"]):
        pass  # nothing holds it any more


def test_removing_a_sync_stops_in_the_middle_of_a_large_file(pc, monkeypatch):
    home, plugged = pc
    clock = [0.0]
    monkeypatch.setattr(jobs.time, "monotonic", lambda: clock[0])
    (home / "home/Documents/film").write_bytes(b"x" * 40_000_000)
    job = jobs.add_sync("S", str(home / "home/Documents"), plugged[0])
    real, pieces = config.load, []

    def load():
        pieces.append(1)
        return real()
    monkeypatch.setattr(config, "load", load)
    with pytest.raises(jobs.Removed):
        jobs.run("S", progress=lambda *_: (clock.__setitem__(0, 50.0), jobs.remove("S")))
    assert os.listdir(jobs.folder(job, plugged[0].mount)) == [sync.MARKER]


def test_a_paused_job_can_be_run_by_hand_and_paused_again(pc, monkeypatch):
    home, plugged = pc
    jobs.add_backup("B", [fill(home / "home/Documents", 9)], plugged[0], jobs.schedule("connect"))
    jobs.pause("B")
    clock, seen = [0.0], []
    monkeypatch.setattr(jobs.time, "monotonic", lambda: clock[0])

    def meter(state):
        clock[0] += 2
        seen.append(state.get("number"))
        if seen[-1] in (3, 5) and seen.count(seen[-1]) == 1:
            jobs.pause("B", seen[-1] == 5)
    with pytest.raises(jobs.Paused):
        jobs.run("B", meter=meter)
    assert seen[-1] == 5 and not jobs.get("B")["last_ok"]


def test_pausing_a_run_that_was_started_by_hand(pc, during):
    """The job was paused before, so only the button's own mark can stop this run. The next one goes on."""
    home, plugged = pc
    jobs.add_backup("B", [fill(home / "home/Documents", 9)], plugged[0], jobs.schedule("connect"))
    jobs.pause("B")
    with pytest.raises(jobs.Paused):
        during("B", lambda: jobs.pause("B", halted=True))
    assert jobs.get("B")["paused"] and jobs.get("B")["halted"] and not jobs.get("B")["last_ok"]
    result = during("B", lambda: None)
    assert result.copied == 7, "the first two are on the drive"
    assert jobs.get("B")["last_ok"] and not jobs.get("B")["halted"]


def test_moving_a_mirror_while_it_runs_deletes_nothing(pc, during):
    home, plugged = pc
    mirror = jobs.add_sync("Mirror", "~/Mirror", plugged[0])
    fill(home / "home/Mirror", 8)
    new = home / "home/New"
    result = during("Mirror", lambda: jobs.update("Mirror", path=str(new)))
    assert not result.removed and not result.conflicts
    assert sorted(os.listdir(mirror["path"])) == list("01234567")
    assert {"0", "1"} <= set(os.listdir(new)), "what had reached the drive comes to the new folder"
    (new / "0").unlink()
    jobs.run("Mirror")
    assert "0" not in os.listdir(jobs.folder(mirror, plugged[0].mount)), "and from then on they are the same"
    assert not jobs.run("Mirror").changed


def test_the_service_watches_the_new_folder_of_a_mirror(pc):
    home, plugged = pc
    clock = [100.0]
    jobs.add_sync("Mirror", "~/Mirror", plugged[0])
    service = daemon.Service(lambda: clock[0], lambda *a: None, FakePopup)
    service.step()
    jobs.update("Mirror", path=str(home / "home/New"))
    service.step()
    (home / "home/New/x").write_text("x")
    for _ in range(3):
        clock[0] += daemon.SETTLE
        service.step()
    assert os.path.exists(jobs.folder(jobs.get("Mirror"), plugged[0].mount, "x"))
    service.close()


def test_every_program_can_see_how_far_a_backup_is(pc, monkeypatch):
    home, plugged = pc
    docs = fill(home / "home/Documents")
    job = jobs.add_backup("B", [docs], plugged[0])
    seen = []
    monkeypatch.setattr(status, "OFTEN", 0)
    jobs.run("B", meter=lambda _: seen.append(status.running()))
    assert all(list(found) == [job["id"]] for found in seen) and not status.running()
    states = [found[job["id"]] for found in seen]
    assert states[0]["phase"] == "look" and states[0]["title"] == "B" and states[0]["drive"] == "Stick"
    assert states[-1]["phase"] == "copy" and states[-1]["number"] == states[-1]["count"] == 5
    assert all(state["name"].startswith("Documents/") for state in states if state.get("name")), "not the whole path"
    # What a program left behind when it crashed counts for nothing.
    left = status.Note(job["id"])
    left.write({"phase": "look"})
    assert status.running() == {job["id"]: {"phase": "look"}}
    left.file.close()
    assert not status.running()


def test_a_full_disk_on_the_computer_does_not_stop_a_backup(pc, monkeypatch):
    home, plugged = pc
    jobs.add_backup("B", [fill(home / "home/Documents")], plugged[0])

    def full(*_, **__):
        raise OSError(28, "No space left on device")
    monkeypatch.setattr(status.Note, "__init__", full)
    assert jobs.run("B").copied == 5
    monkeypatch.undo()


def test_no_progress_window_while_the_main_window_shows_it(pc, monkeypatch):
    opened = []
    monkeypatch.setattr(popup.Popup, "_open", lambda self: opened.append(1))
    window = status.Window()
    window.show(True)
    small = popup.Popup("B", "Stick")
    small._progress({"phase": "look"})
    window.show(False)
    small._progress({"phase": "copy"})
    assert not opened, "it was decided when the backup started"
    popup.Popup("B", "Stick")._progress({"phase": "look"})
    assert opened == [1]
    window.show(True), window.show(True)
    assert status.window_shown()
    window.show(False)
    assert not status.window_shown()


def test_reports_keep_what_went_wrong(pc, monkeypatch, capsys):
    home, plugged = pc
    monkeypatch.setattr(security, "_request", lambda action, *_, **__: (_ for _ in ()).throw(
        security.SecurityError("wrong password")) if action == "unlock" else {})
    monkeypatch.setattr(security, "_is_root", lambda: False)
    monkeypatch.setattr(security, "_mounted", lambda _: {})
    monkeypatch.setattr(security, "_open_files", lambda _: None)
    with pytest.raises(security.SecurityError):
        security.request("unlock", "/dev/sdx", password="my secret word")
    security.request("lock", "/dev/sdx", password="my secret word")
    security.request("status", "/dev/sdx")
    good, bad = config.history()
    assert bad["name"] == "Unlock the drive" and not bad["ok"] and bad["error"] == "wrong password"
    assert good["name"] == "Lock the drive" and good["ok"]
    assert "my secret word" not in open(os.path.join(config.state_dir(), "history.jsonl")).read()
    monkeypatch.setattr(security, "_is_root", lambda: True)  # with sudo, the file would belong to the administrator
    security.request("lock", "/dev/sdx")
    assert len(config.history()) == (3 if config.system.WINDOWS else 2)  # Windows keeps one account
    assert cli.main(["history"]) == 0
    assert "Unlock the drive: wrong password" in capsys.readouterr().out
    config.report("x", "B", fsops.Result(copied=1, problems=[["/a/b.jpg", "it is in use"]], conflicts=["c.txt"]))
    for more in ([], ["--details"]):
        assert cli.main(["history", *more]) == 0
        out = capsys.readouterr().out
        assert "B: 1 copied, 0 removed, 1 not handled" in out
        assert ("    /a/b.jpg: it is in use\n" in out and "    c.txt: both versions kept\n" in out) == bool(more)


def test_editing_a_backup(pc):
    home, plugged = pc
    (home / "home/Documents/a").write_text("x")
    (home / "home/Music").mkdir()
    (home / "home/Music/song").write_text("la")
    jobs.add_backup("B", [str(home / "home/Documents")], plugged[0], jobs.schedule("weekly", "09:00", "friday"))
    jobs.add_backup("C", [str(home / "home/Documents")], plugged[0])
    jobs.run("B")
    assert cli.main(["edit", "B", "--at", "20:30", "--keep", "5", "--folders", str(home / "home/Music")]) == 0
    job = jobs.get("B")
    assert job["schedule"] == {"every": "weekly", "at": "20:30", "day": "friday", "connect": False} and job["keep"] == 5
    result = jobs.run("B")
    assert (result.copied, result.removed) == (1, 1)  # the old folder stays as an older version
    store = next(s for s in jobs.backup_sets() if s["name"] == "B")
    assert store["store"].files(store["runs"][0]) == ["Documents/a"]
    for bad in (["--name", "c"], ["--name", " "], ["--keep", "-1"], ["--at", "25:00"], ["--live"], [],
                ["--folders", str(plugged[0].mount)], ["--folders", str(home)]):
        assert cli.main(["edit", "B", *bad]) != 0, bad
    assert jobs.get("B") == {**job, "last_ok": jobs.get("B")["last_ok"], "took": jobs.get("B")["took"]}
    assert cli.main(["edit", "B", "--name", "Tunes"]) == 0 and not jobs.run("Tunes").changed
    plugged.pop(0)
    assert cli.main(["edit", "Tunes", "--folders", str(home / "home/Documents")]) != 0
    assert cli.main(["edit", "Tunes", "--every", "connect"]) == 0


def test_moving_a_mirror_to_an_empty_folder_deletes_nothing(pc):
    home, plugged = pc
    mirror = jobs.add_sync("Mirror", "~/Mirror", plugged[0])
    for n in range(4):
        open(f"{mirror['path']}/{n}", "w").close()
    jobs.run("Mirror")
    new = home / "home/New"
    assert cli.main(["edit", "Mirror", "--folders", str(new)]) == 0
    result = jobs.run("Mirror")
    assert result.copied == 4 and not result.removed
    assert sorted(os.listdir(mirror["path"])) == list("0123")
    assert set("0123") <= set(os.listdir(new)) & set(os.listdir(jobs.folder(mirror, plugged[0].mount)))


@pytest.mark.parametrize("lost", ["the folder", "the note", "half the note", "an empty note"])
def test_a_folder_that_never_reached_the_drive_is_made_again(pc, lost):
    """The drive is pulled out right after a job is set up, before its folder is saved."""
    home, plugged = pc
    (home / "home/Documents/a").write_text("x")
    backup = jobs.add_backup("Docs", [str(home / "home/Documents")], plugged[0])
    mirror = jobs.add_sync("Mirror", "~/Mirror", plugged[0])
    open(f"{mirror['path']}/one", "w").close()
    jobs.run("Mirror")
    with config.edit() as data:  # as if it had copied everything, but not come to its end
        for job in data["jobs"]:
            job["last_ok"] = None
    for job in (backup, mirror):
        place = jobs.folder(job, plugged[0].mount)
        note = os.path.join(place, sync.MARKER)
        if lost == "the folder":
            shutil.rmtree(place)
        elif lost == "the note":
            os.unlink(note)
        else:
            with open(note, "w") as file:
                file.write(job["id"][:4] if lost == "half the note" else "")
    assert jobs.run("Docs").copied
    jobs.run("Mirror")
    assert os.listdir(mirror["path"]) == ["one"]  # not taken for a deleted file
    assert "one" in os.listdir(jobs.folder(mirror, plugged[0].mount))


def test_a_folder_of_another_job_is_left_alone(pc):
    home, plugged = pc
    job = jobs.add_backup("Docs", [str(home / "home/Documents")], plugged[0])
    place = jobs.folder(job, plugged[0].mount)
    with open(os.path.join(place, sync.MARKER), "w") as file:
        file.write("0123abcd")
    with pytest.raises(OSError, match="belongs to another job"):
        jobs.run("Docs")
    assert os.listdir(place) == [sync.MARKER]


@pytest.mark.parametrize("where", ["", "Backups", "Backups/Docs", "Backups/Docs/current", "Backups/Docs/versions",
                                   "Backups/Docs/.manifests", "Backups/Docs/manifests", "Sync/Mirror", "Archive", "Imports"])
def test_a_changed_drive_cannot_reach_files_on_the_computer(pc, where):
    """Someone borrows the drive and makes one of StowLock's folders lead into the user's own."""
    home, plugged = pc
    private = home / "home/Private"
    private.mkdir()
    (private / "diary").write_text("precious")
    (home / "home/Documents/a").write_text("x")
    (home / "card/photo").write_text("x")
    backup = jobs.add_backup("Docs", [str(home / "home/Documents")], plugged[0])
    mirror = jobs.add_sync("Mirror", "~/Mirror", plugged[0])
    jobs.run("Docs")
    jobs.run("Mirror")
    jobs.run_import(plugged[1], plugged[0])
    place = home / "usb/StowLock" / config.load()["computer"] / where
    notes = {}
    for job in (backup, mirror):  # the note of the job may be copied along
        folder = jobs.folder(job, plugged[0].mount)
        if os.path.normpath(folder) == os.path.normpath(place):
            notes[sync.MARKER] = job["id"]
    for name, text in notes.items():
        (private / name).write_text(text)
    lead_away(place, private)
    (home / "home/Documents/a").write_text("changed")
    for run in (lambda: jobs.run("Docs"), lambda: jobs.run("Mirror", allow_deletes=True),
                lambda: jobs.run_import(plugged[1], plugged[0])):
        try:
            run()
        except OSError as error:
            assert "is a link" in str(error)
    assert sorted(os.listdir(private)) == sorted(["diary", *notes])
    assert (private / "diary").read_text() == "precious"


def test_an_owner_card_holds_only_text_that_can_be_shown(pc, capsys):
    """It comes from the drive, and its name is the first thing that a new user sees."""
    _, plugged = pc
    path = config._card(plugged[0].mount)
    os.makedirs(os.path.dirname(path))
    with open(path, "w") as file:
        file.write(r'{"name": "A\ud800\u0000\u001b[2J\n\u202eda", "email": "a\udfff@b.c", "computers": ["x\ny", 5]}')
    card = config.read_card(plugged[0].mount)
    for text in (card["name"], card["email"], *card["computers"]):
        text.encode()  # as a window and a settings file need it
        assert text.isprintable() and text
    config.set_profile(card["name"], card["email"])
    assert config.load()["profile"]["name"] == card["name"]


def test_an_error_cannot_control_the_terminal(monkeypatch, capsys):
    def fail(_):
        raise drives.DriveError("no drive named \x1b[2J\u202ex\x07")
    monkeypatch.setattr(cli, "cmd_drives", fail)
    assert cli.main(["drives"]) == 1
    assert capsys.readouterr().err == "stowlock: no drive named ?[2J?x?\n"


@pytest.mark.parametrize("password, good", [("12345678", False), ("aaaaaaaaaaaaaaaaaaaaaaaa", False), ("password", False),
                                            ("seven green boats at noon", True), ("correcthorsebatterystaple", True)])
def test_passwords_are_judged_without_the_extra_package_too(monkeypatch, password, good):
    monkeypatch.setitem(sys.modules, "zxcvbn", None)
    assert (security.strength(password)[0] >= 2) == good


@pytest.mark.parametrize("weak", ["", "1", "password", "12345678", "aaaaaaaa"])
def test_every_new_password_must_be_hard_to_guess(pc, monkeypatch, weak):
    """Also after a forgotten one, and from the terminal."""
    with pytest.raises((ValueError, security.SecurityError)):
        security.check_new(weak, weak)
    with pytest.raises(ValueError, match="do not match"):
        security.check_new("correct horse battery", "correct horse batterz")
    security.check_new("correct horse battery", "correct horse battery")
    monkeypatch.setattr(cli, "read_password", lambda *_: weak)
    with pytest.raises((ValueError, security.SecurityError)):
        cli.new_password()


def test_one_bad_backup_does_not_hide_the_others(pc):
    """Anyone who had the drive may have left something there that cannot be read."""
    home, plugged = pc
    write(home, "home/Documents/a", "x")
    jobs.add_backup("Good", [str(home / "home/Documents")], plugged[0])
    jobs.run("Good")
    top = home / "usb/StowLock" / config.load()["computer"] / "Backups"
    (home / "private").mkdir(), (top / "Bad").mkdir()
    lead_away(top / "Bad/.manifests", home / "private")
    write(top, "Worse/.manifests", "no folder")
    assert [item["name"] for item in jobs.backup_sets()] == ["Good"]


def test_the_owner_card_is_hidden(pc):
    """Up to 0.8.0 it was a file that could be seen. What it says goes into the new one."""
    home, plugged = pc
    config.set_profile("Ada", "a@b.c")
    place, mine = home / "usb/StowLock", config.load()["computer"]
    write(place, "profile.json", '{"name": "Old", "email": "", "computers": ["Laptop (Windows)"]}')
    write(place, "profile.txt", "mine")
    for _ in range(2):  # the second time it only looks
        config.leave_card(plugged[0].mount)
        assert sorted(os.listdir(place)) == [".profile.json", "profile.txt"]
        card = config.read_card(plugged[0].mount)
        assert (card["name"], card["computers"]) == ("Ada", sorted(["Laptop (Windows)", mine]))
        if os.name == "nt":
            assert os.stat(place / ".profile.json").st_file_attributes & stat.FILE_ATTRIBUTE_HIDDEN
    # another computer still has 0.8.0
    write(place, "profile.json", '{"name": "Ada", "email": "a@b.c", "computers": ["Desk (Ubuntu)"]}')
    config.leave_card(plugged[0].mount)
    assert config.read_card(plugged[0].mount)["computers"] == sorted(["Desk (Ubuntu)", "Laptop (Windows)", mine])
    assert not (place / "profile.json").exists()
    write(place, "profile.json", "a file of someone else")
    config.leave_card(plugged[0].mount)
    assert (place / "profile.json").read_text() == "a file of someone else"


@pytest.mark.skipif(os.name == "nt", reason="only administrators can create such links on Windows")
def test_the_owner_card_is_not_written_through_a_link(pc):
    home, plugged = pc
    config.set_profile("Ada")
    (home / "mine").write_text("precious")
    (home / "usb/StowLock").mkdir()
    for name in ("profile.json", ".profile.json", ".profile.json.new"):
        (home / "usb/StowLock" / name).symlink_to(home / "mine")
    config.leave_card(plugged[0].mount)
    assert (home / "mine").read_text() == "precious"
    assert config.read_card(plugged[0].mount)["name"] == "Ada"
    shutil.rmtree(home / "usb/StowLock")
    (home / "private").mkdir()
    (home / "usb/StowLock").symlink_to(home / "private")
    with pytest.raises(OSError, match="is a link"):
        config.leave_card(plugged[0].mount)
    assert not os.listdir(home / "private")


@pytest.mark.skipif(os.name != "nt", reason="the test above does more")
def test_the_owner_card_is_not_written_through_a_junction(pc):
    home, plugged = pc
    config.set_profile("Ada")
    (home / "private").mkdir()
    (home / "private/profile.json").write_text("precious")
    lead_away(home / "usb/StowLock", home / "private")
    with pytest.raises(OSError, match="is a link"):
        config.leave_card(plugged[0].mount)
    (home / "usb/StowLock").rmdir()
    (home / "usb/StowLock").mkdir()
    for name in ("profile.json", ".profile.json", ".profile.json.new"):
        lead_away(home / "usb/StowLock" / name, home / "private")
    assert config.read_card(plugged[0].mount) is None
    try:
        config.leave_card(plugged[0].mount)
    except OSError:
        pass  # a folder with that name is in the way
    assert os.listdir(home / "private") == ["profile.json"]
    assert (home / "private/profile.json").read_text() == "precious"


@pytest.mark.parametrize("damage", (b"", b"\0" * 300, b'{"jobs": [', b"null"), ids=("empty", "zeros", "cut off", "nothing"))
def test_damaged_settings_come_back(pc, damage):
    """A failing disk can leave these. Without its settings, StowLock would not even open its window."""
    home, plugged = pc
    config.set_profile("Ada")
    (home / "Docs").mkdir(exist_ok=True)
    jobs.add_backup("B", [str(home / "Docs")], plugged[0])
    before = config.load()
    path = home / "config/stowlock/config.json"
    path.write_bytes(damage)
    assert config.load() == before
    with config.edit() as data:
        data["theme"] = "dark"
    assert config.load() == {**before, "theme": "dark"}
    for file in path.parent.glob("config.json*"):
        file.write_bytes(damage)
    assert config.load()["jobs"] == []  # as after a new installation; the backups on the drive are still there
    config.set_profile("Ada")
    assert config.load()["profile"]["name"] == "Ada"


def test_the_background_program_notes_a_problem_once(capsys):
    """It looks every two seconds, and its notes would grow by thousands of lines a day."""
    class Failing(daemon.Service):
        problems = iter(["one", "one", "two", "two", None, "two"])

        def step(self, now=None):
            problem = next(self.problems)
            if problem:
                raise OSError(problem)
    service = Failing()
    for _ in range(6):
        daemon._serve(service)
    assert capsys.readouterr().out.split("\n") == ["problem: one", "problem: two", "problem: two", ""]


def test_names_cannot_control_the_terminal(capsys):
    cli.show("a\x1b[2J\x9b1m\u202etxt\x07 b\tc\nü")
    assert capsys.readouterr().out == "a?[2J?1m?txt? b\tc\nü\n"


@pytest.mark.skipif(os.name == "nt", reason="Windows has its own way, in test_windows.py")
def test_computer_stays_awake_only_while_copying(pc, monkeypatch, tmp_path):
    started, real = [], awake.subprocess.Popen

    def fake(args, **more):
        if args[0] != "systemd-inhibit":
            return real(args, **more)
        started.append(real(["cat"], **more))
        return started[-1]
    monkeypatch.setattr(awake.subprocess, "Popen", fake)
    monkeypatch.setattr(awake, "on_battery", lambda: False)
    with awake.awake("B"):
        assert started[0].poll() is None
    assert started[0].poll() == 0
    assert cli.main(["service", "--keep-awake", "off"]) == 0
    with awake.awake("B"):
        assert len(started) == 1
    monkeypatch.undo()
    supply = tmp_path / "power"
    assert not awake.on_battery(str(supply))  # a desktop computer
    for name, kind, online in (("AC", "Mains", "0"), ("BAT", "Battery", None), ("USB", "USB", "0")):
        (supply / name).mkdir(parents=True)
        (supply / name / "type").write_text(kind)
        if online:
            (supply / name / "online").write_text(online)
    assert awake.on_battery(str(supply))
    (supply / "USB/online").write_text("1")
    assert not awake.on_battery(str(supply))


@pytest.mark.skipif(os.name == "nt", reason="Windows has its own way, in test_windows.py")
def test_drive_condition(pc, monkeypatch):
    home, plugged = pc
    assert drives.condition(plugged[0]) == ""
    plugged[0].free = 5
    assert drives.condition(plugged[0]) == "full"
    monkeypatch.setattr(os, "statvfs", lambda p: type("S", (), {"f_flag": os.ST_RDONLY}))
    assert drives.condition(plugged[0]) == "read-only"


def test_service_reports_mass_deletion_once(pc):
    home, plugged = pc
    clock, told = [100.0], []
    mirror = jobs.add_sync("Mirror", "~/Mirror", plugged[0])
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
    answers = iter(["Asha", "", "1", "y", "", "hourly", "", "y", "", "n"])
    monkeypatch.setattr("builtins.input", lambda _: next(answers))
    assert cli.main(["setup"]) == 0
    data = config.load()
    assert data["profile"] == {"name": "Asha", "email": ""}
    assert [j["name"] for j in data["jobs"]] == ["My backup", "My sync"]
    assert data["jobs"][1]["path"] == str(home / "home/Sync") and os.path.isdir(home / "home/Sync")
    assert data["jobs"][0]["schedule"] == jobs.schedule("hourly", connect=True)
    if os.name != "nt":
        assert os.stat(config._path()).st_mode & 0o077 == 0
    # the same drive on a system without settings: it knows its owner
    monkeypatch.setenv("XDG_CONFIG_HOME", str(home / "fresh"))
    capsys.readouterr()
    answers = iter(["", "", "1", "n", "n"])
    assert cli.main(["setup"]) == 0
    assert "Welcome back, Asha" in capsys.readouterr().out
    assert config.load()["profile"] == {"name": "Asha", "email": ""} and not config.load()["jobs"]


def test_mirror_is_a_sync(pc, capsys):
    """Until 0.8.0 there were both. A Mirror folder from then goes on, and the command still works."""
    home, plugged = pc
    assert cli.main(["mirror", "--drive", "stick"]) == 0 and cli.main(["sync", "--drive", "stick"]) == 0
    assert cli.main(["sync", "Work", str(home / "home/Work"), "--drive", "stick", "--manual"]) == 0
    found = [(j["name"], j["type"], os.path.basename(j["path"]), j["live"]) for j in config.load()["jobs"]]
    assert found == [("Mirror", "sync", "Mirror", True), ("My sync", "sync", "Sync", True), ("Work", "sync", "Work", False)]
    assert jobs.sync_folder() == [] and jobs.free_name("My sync") == "My sync 2" and jobs.free_name("Other") == "Other"
    jobs.remove("My sync")
    assert jobs.sync_folder() == [str(home / "home/Sync")]
    (home / "home/Mirror/a").write_text("x")
    assert jobs.run("Mirror").copied == 1
    capsys.readouterr()
    with pytest.raises(SystemExit):
        cli.main(["--help"])
    assert "mirror" not in capsys.readouterr().out.lower()


def test_locking_out_a_second_run(pc):
    _, plugged = pc
    job = jobs.add_sync("Mirror", "~/Mirror", plugged[0])
    with jobs._exclusive(job["id"]), pytest.raises(jobs.Busy):
        jobs.run("Mirror")


@pytest.mark.skipif(os.name == "nt", reason="the installer does this on Windows")
def test_the_service_starts_again_after_an_update(pc, monkeypatch):
    seen = iter([1, 1, 1, 2, 2, 2])
    monkeypatch.setattr(daemon, "_files", lambda: next(seen))
    monkeypatch.setattr(daemon.time, "sleep", lambda _: None)
    monkeypatch.setattr(daemon.signal, "signal", lambda *_: None)
    steps = []
    monkeypatch.setattr(daemon, "_serve", steps.append)
    assert cli.main(["daemon"]) == 75 and len(steps) == 2


@pytest.mark.skipif(os.name == "nt", reason="would change what starts with Windows on this computer")
def test_computer_without_systemd(pc, monkeypatch, capsys):
    home, _ = pc
    monkeypatch.setenv("PATH", str(home))
    assert cli.main(["backup", "B", str(home / "home/Documents"), "--drive", "stick", "--every", "connect"]) == 0
    assert "stowlock service on" in capsys.readouterr().out
    assert cli.main(["service"]) == 0
    assert cli.main(["service", "on"]) == 1


def test_names_are_safe_on_any_drive(pc):
    _, plugged = pc
    job = jobs.add_sync('a/b: "c"?. ', "~/x", plugged[0])
    assert job["folder"] == "a-b- -c--"
    assert config.safe_name("...") == "Item"


def test_the_window_knows_whether_files_can_go_back(pc):
    home, (usb, _) = pc
    source = home / "home/Documents"
    (source / "a").write_text("x")
    jobs.add_backup("B", [str(source)], usb)
    jobs.run("B")
    item, = jobs.backup_sets()
    sources = item["store"].contents(item["runs"][0])[1]
    assert sources == [str(source)] and jobs.no_way_back(item, sources) is None
    assert jobs.no_way_back({**item, "computer": "Other (Ubuntu)"}, sources) == "Made on another computer"
    jobs.remove(jobs.get("B")["id"])
    assert "not in a backup plan" in jobs.no_way_back(item, sources)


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


@pytest.mark.skipif(os.name == "nt", reason="Windows does not say which program it is")
def test_eject_names_the_program_in_the_way(tmp_path, monkeypatch):
    usb = tmp_path / "usb"
    usb.mkdir()
    (tmp_path / "usb 2").mkdir()
    volume = drives.Volume("/dev/sdx1", "1-2", "One", "exfat", 1, 1, str(usb))
    drive = drives.Drive("/dev/sdx", "One Touch", "1", 1, True, [volume])
    said = ["Error unmounting /dev/sdx1: GDBus.Error:org.freedesktop.UDisks2.Error.DeviceBusy: target is busy"]
    monkeypatch.setattr(drives.subprocess, "run", lambda *a, **k: subprocess.CompletedProcess(a, 1, "", said[0]))
    with open(tmp_path / "usb 2" / "film", "w"), pytest.raises(drives.DriveError) as found:
        drives.eject(drive)
    assert str(found.value) == "Another program is using the drive. Close it, then try again"
    with open(f"/proc/{os.getpid()}/comm") as file:
        me = file.read().strip()
    with open(usb / "film", "w"), pytest.raises(drives.DriveError) as found:
        drives.eject(drive)
    assert str(found.value) == f"{me} is using the drive. Close it, then try again"
    for programs, text in (({"nautilus"}, "Files is using"), ({"vlc", "nautilus"}, "Files and vlc are using"),
                           ({"bash", "zsh", "vlc", "gimp"}, "A terminal, gimp and vlc are using"),
                           ({"stowlock"}, "StowLock is still copying"), ({"stowlock", "vlc"}, "vlc is using")):
        assert drives._busy(programs).startswith(text)
    said[0] = "no such drive"
    with pytest.raises(drives.DriveError, match="^no such drive$"):
        drives.eject(drive)


def test_a_notification_about_a_name_that_is_not_text_still_appears(monkeypatch):
    shown = []
    monkeypatch.setattr(daemon, "WINDOWS", False)
    monkeypatch.setattr(daemon.shutil, "which", lambda name: name)
    monkeypatch.setattr(daemon.subprocess, "run", lambda args, **_: shown.append(args[-2:]))
    daemon.notify("Docs\0 did not finish", "a<b>: caf\udce9 \u202egnp.exe")
    assert shown == [["Docs? did not finish", "a&lt;b&gt;: caf? ?gnp.exe"]]
    " ".join(shown[0]).encode()
    if os.name == "nt":
        from stowlock.windows import service
        monkeypatch.undo()
        monkeypatch.setattr(service, "notify", lambda *args: shown.append(args))
        daemon.notify("x", "\ud800")
        assert shown[-1] == ("x", "?")


def test_a_damaged_history_is_still_shown(pc):
    config.log({"job": "a", "time": "1"})
    with open(os.path.join(config.state_dir(), "history.jsonl"), "ab") as file:
        file.write(b'{"job": "b"\n\x00\xff\xfe\n12\n[]\n' + b"[" * 100_000 + b"\n")
    config.log({"job": "c", "time": "2"})
    assert [r["job"] for r in config.history()] == ["c", "a"]
