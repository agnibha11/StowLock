import contextlib
import copy
import errno
import io
import json
import os
import random
import subprocess

import pytest

from fake_opal import FakeOpal
from stowlock import drives, health, security
from stowlock import cli
from stowlock.opal import protocol as p
from stowlock.opal import recovery
from stowlock.opal.protocol import Named
from stowlock.opal.drive import OpalDrive, SecurityError, WrongPassword, drive_key
from stowlock.opal.transport import TransportError, command

if os.name == "nt":
    @pytest.fixture(autouse=True)
    def no_disk_of_ubuntu(monkeypatch):
        """The drives here are listed as on Ubuntu, which reserves the whole disk. Windows holds its volumes."""
        monkeypatch.setattr(security, "_alone", lambda path: contextlib.nullcontext())


def test_known_encodings():
    """Byte strings worked out by hand from the TCG Core specification."""
    assert p.encode(5) == b"\x05"
    assert p.encode(0x1234) == b"\x82\x12\x34"
    assert p.encode(b"abc") == b"\xa3abc"
    assert p.encode(b"x" * 20) == b"\xd0\x14" + b"x" * 20
    assert p.encode(p.Named(1, [b""])) == b"\xf2\x01\xf0\xa0\xf1\xf3"
    assert p.call(0xFF, 0xFF02, [1]) == bytes.fromhex(
        "f8 a800000000000000ff a8000000000000ff02 f0 01 f1 f9 f0 00 00 00 f1")


def test_known_commands():
    assert command("scsi-blocks", True, 1, 1, 2048).hex() == "a20100018000000000040000"
    assert command("scsi-bytes", False, 1, 0x7FE, 512).hex() == "b50107fe0000000002000000"
    assert command("ata12", True, 1, 0x7FE, 2048).hex() == "a1080e010400fe07005c0000"
    assert command("ata16", False, 1, 0x7FE, 512).hex() == "850a060001000100" "0000fe0007005e00"


def test_round_trip_and_damaged_answers():
    value = [1, 300, b"", b"y" * 100, [p.Named(3, [7])], 2 ** 40]
    data = p.encode(value)
    assert p.decode(data) == [value]
    packet = p.pack(9, 1, 2, 3, data)
    assert p.unpack(packet, 9) == (data, 0)
    for cut in range(len(data)):
        with pytest.raises(p.ProtocolError):
            if p.decode(data[:cut]) != [value]:
                raise p.ProtocolError
    for at in range(len(packet)):  # no damage may cause anything but ProtocolError
        bad = bytearray(packet)
        bad[at] ^= 0xFF
        try:
            p.decode(p.unpack(bytes(bad), 9)[0])
        except p.ProtocolError:
            pass


def noise(rng, most):
    return bytes(rng.getrandbits(8) for _ in range(rng.randrange(most)))


def test_nonsense_from_a_drive_is_refused_politely():
    """A broken or dishonest drive can answer anything, and the helper reads it with administrator rights."""
    rng = random.Random(11)
    good = [p.pack(7, 1, 2, 3, p.call(p.ADMIN_SP, p.GET, [1, [b"x" * 40, Named(3, 5)], b"a" * 2000])),
            FakeOpal().discover()]
    for turn in range(6000):
        data = bytearray(rng.choice(good) if turn % 3 else noise(rng, 600))
        for _ in range(rng.randrange(1, 9)):
            if data:
                at = rng.randrange(min(len(data), rng.choice((60, len(data)))))
                data[at:at + rng.randrange(3)] = noise(rng, 4)
        data = bytes(data)
        for read in (lambda: p.decode(p.unpack(data, 7)[0]), lambda: p.decode(data)):
            try:
                read()
            except p.ProtocolError:
                pass
        assert p.parse_discovery(data)["com_id"] in (None, *range(65536))
    with pytest.raises(p.ProtocolError, match="nested"):
        p.decode(bytes([p.START_LIST]) * 5000)


def test_every_answer_of_a_drive_can_be_wrong():
    """Whatever comes back at any step, the files stay and nothing but a clear message appears."""
    rng = random.Random(int(os.environ.get("SEED", 5)))
    for turn in range(int(os.environ.get("TURNS", 100))):
        fake = FakeOpal()
        OpalDrive(fake).enable("pw")
        real, wrong = fake.receive, rng.randrange(12)
        calls = []

        def receive(*args, **more):
            calls.append(1)
            answer = real(*args, **more)
            if len(calls) < wrong:
                return answer
            data = bytearray(answer)
            for _ in range(rng.randrange(1, 30)):
                data[rng.randrange(min(len(data), 200))] = rng.randrange(256)
            return bytes(data)
        fake.receive = receive
        try:
            drive = OpalDrive(fake)
            getattr(drive, rng.choice(("unlock", "lock", "disable")))("pw")
        except (SecurityError, p.ProtocolError, TransportError):
            pass
        except AssertionError as error:  # the simulated drive was given a wrong session number
            assert "fake_opal" in _last(error).tb_frame.f_code.co_filename
        assert fake.data == "files"


def _last(error):
    at = error.__traceback__
    while at.tb_next:
        at = at.tb_next
    return at


def test_whole_life_of_a_password():
    fake = FakeOpal(delay=2)
    drive = OpalDrive(fake)
    assert drive.info["supported"] and not drive.info["locking_enabled"]
    drive.enable("correct horse")
    assert fake.readable and fake.pins[p.SID] == key(fake, "correct horse")
    fake.power_cycle()
    assert not fake.readable and drive.refresh()["locked"]
    with pytest.raises(WrongPassword):
        drive.unlock("nope")
    assert not fake.readable
    drive.unlock("correct horse")
    assert fake.readable
    drive.change_password("correct horse", "battery staple")
    fake.power_cycle()
    with pytest.raises(WrongPassword):
        drive.unlock("correct horse")
    drive.unlock("battery staple")
    drive.disable("battery staple")
    fake.power_cycle()
    assert fake.readable


def test_password_can_be_removed_and_set_again():
    fake, code = FakeOpal(sid=b"aB3dE6g8"), recovery.new()
    drive = OpalDrive(fake)
    drive.enable("first", "aB3dE6g8")
    drive.add_recovery("first", code)
    assert drive.disable("first")["turned_off"]
    fake.power_cycle()
    assert fake.readable and OpalDrive(fake).info["locking_enabled"]  # as the Opal standard defines it
    with pytest.raises(SecurityError):
        drive.recover(code, "x")  # the old code went with the password
    drive.enable("second")
    fake.power_cycle()
    assert not fake.readable
    drive.unlock("second")
    with pytest.raises(SecurityError, match="already"):
        drive.enable("third")
    fake.power_cycle()
    with pytest.raises(SecurityError, match="already"):
        OpalDrive(fake).enable("second")
    assert fake.tries == 0 and fake.data == "files"  # a locked drive is not even asked


def key(fake, secret):
    return drive_key(secret.encode(), fake.msid)


def test_passwords_and_codes_never_reach_the_drive_as_typed():
    fake, code, newer = FakeOpal(sid=b"aB3dE6g8"), recovery.new(), recovery.new()
    wire, send = [], fake._send
    fake._send = lambda com, data: (wire.append(data), send(com, data))
    drive = OpalDrive(fake)
    drive.enable("first password", "aB3dE6g8")
    drive.add_recovery("first password", code)
    drive.lock("first password")
    drive.unlock("first password")
    drive.change_password("first password", "second password")
    drive.recover(code, "third password")
    drive.add_recovery("third password", newer)
    drive.disable("third password")
    sent = b"".join(wire)
    for text in ("first password", "second password", "third password", recovery.parse(code), recovery.parse(newer)):
        assert text.encode() not in sent
        assert key(fake, text) in sent  # the test does look in the right place


def test_drive_key(monkeypatch):
    monkeypatch.undo()  # the real cost
    # From: openssl kdf -keylen 24 -kdfopt pass:"correct horse" -kdfopt salt:"StowLock 1:FACTORYMSID"
    #       -kdfopt n:131072 -kdfopt r:8 -kdfopt p:1 -kdfopt maxmem_bytes:268435456 -binary SCRYPT | base64
    assert drive_key(b"correct horse", b"FACTORYMSID") == b"CGz2TTwKxGWt9qVS02LPUQap2UtQ33/I"
    assert drive_key(b"correct horse", b"ANOTHERMSID") != drive_key(b"correct horse", b"FACTORYMSID")


def test_same_password_typed_in_two_ways_and_long_ones():
    fake = FakeOpal()
    OpalDrive(fake).enable("caf\u00e9 " + "long " * 30)
    fake.power_cycle()
    OpalDrive(fake).unlock("cafe\u0301 " + "long " * 30)  # as some keyboards send it
    assert fake.readable and len(fake.pins[p.ADMIN1]) == 32


def test_no_key_without_the_id_of_the_drive():
    fake = FakeOpal()
    OpalDrive(fake).enable("pw")
    fake.power_cycle()
    fake.msid, fake.log = b"", []
    with pytest.raises(SecurityError, match="ID"):
        OpalDrive(fake).unlock("pw")
    assert not any(method == p.AUTHENTICATE for _, method in fake.log)  # no try was used up


def test_a_drive_set_up_by_other_software_is_left_alone():
    fake = FakeOpal()
    fake.active, fake.pins[p.SID], fake.pins[p.ADMIN1] = True, b"elsewhere", b"elsewhere"
    before = dict(fake.pins)
    for sid in ("", "aB3dE6g8"):
        with pytest.raises(SecurityError, match="other software"):
            OpalDrive(fake).enable("new", sid)
        assert fake.pins == before and not fake.range[5]


CODE, NEWER = recovery.new(), recovery.new()
STEPS = {  # what is set up first, then the step during which the cable is pulled
    "enable": ((), lambda d: d.enable("new", "aB3dE6g8")),
    "enable again": (("enable", "disable"), lambda d: d.enable("new", "aB3dE6g8")),
    "unlock": (("enable", "code", "lock"), lambda d: d.unlock("old")),
    "lock": (("enable", "code"), lambda d: d.lock("old")),
    "change": (("enable", "code"), lambda d: d.change_password("old", "new")),
    "new code": (("enable", "code"), lambda d: d.add_recovery("old", NEWER)),
    "recover": (("enable", "code", "lock"), lambda d: d.recover(CODE, "new")),
    "disable": (("enable", "code"), lambda d: d.disable("old")),
}
PREPARE = {"enable": lambda d: d.enable("old", "aB3dE6g8"), "code": lambda d: d.add_recovery("old", CODE),
           "lock": lambda d: d.lock("old"), "disable": lambda d: d.disable("old")}


@pytest.mark.parametrize("after", [False, True])
@pytest.mark.parametrize("name", STEPS)
def test_cable_pulled_at_every_moment(name, after):
    """Whatever the moment, no file is lost, a known password opens the drive and a new try works."""
    before, step = STEPS[name]
    for moment in range(1, 100):
        fake = FakeOpal(sid=b"aB3dE6g8")
        drive = OpalDrive(fake)
        for part in before:
            PREPARE[part](drive)
        fake.cable_out(moment, after)
        try:
            step(drive)
        except (SecurityError, p.ProtocolError, TransportError):
            pass
        finished = not fake.unplugged
        fake.power_cycle()
        assert fake.data == "files"
        works = []
        for known in ("old", "new"):
            trial = copy.deepcopy(fake)
            try:
                OpalDrive(trial).unlock(known)
                works.append(known)
            except (SecurityError, p.ProtocolError):
                pass
            if trial.readable and known not in works:
                works.append("open")
        assert works, (name, moment, after)
        if "code" in before and name not in ("new code", "disable") and not fake.readable:
            OpalDrive(copy.deepcopy(fake)).recover(CODE, "x")
        if name.startswith("enable") and fake.readable:
            OpalDrive(fake).enable("new", "aB3dE6g8")
            fake.power_cycle()
            assert not fake.readable
            OpalDrive(fake).unlock("new")
        if finished:
            assert moment > 3
            return
    raise AssertionError("the step never finished")


def test_unlock_tool_disk_is_hidden_after_unlock():
    fake = FakeOpal(mbr=True)
    drive = OpalDrive(fake)
    drive.enable("pw")
    fake.power_cycle()
    drive.unlock("pw")
    assert fake.mbr_done and fake.readable
    with pytest.raises(SecurityError):
        drive.disable("pw")


def test_one_attempt_per_request_and_lockout_message():
    fake = FakeOpal()
    drive = OpalDrive(fake)
    drive.enable("pw")
    for expected in range(1, 6):
        with pytest.raises(WrongPassword):
            drive.unlock("bad")
        assert fake.tries == expected
    with pytest.raises(SecurityError, match="too many"):
        drive.unlock("pw")


def test_failed_setup_restores_the_factory_password():
    fake = FakeOpal(fail_on=(p.LOCKING_SP, p.ACTIVATE))
    with pytest.raises(SecurityError):
        OpalDrive(fake).enable("pw")
    assert fake.pins[p.SID] == fake.msid and not fake.active


def test_failed_change_keeps_the_old_password():
    fake = FakeOpal()
    drive = OpalDrive(fake)
    drive.enable("old")
    fake.fail_on = (p.PIN_SID, p.SET)
    with pytest.raises(SecurityError, match="old one still works"):
        drive.change_password("old", "new")
    assert fake.pins[p.SID] == fake.pins[p.ADMIN1] == key(fake, "old")


def test_owned_drive_and_bad_passwords_are_refused():
    fake = FakeOpal()
    fake.pins[p.SID] = b"someone else"
    with pytest.raises(SecurityError, match="another"):
        OpalDrive(fake).enable("pw")
    for bad in ("", "x" * 1025, "é" * 513):
        with pytest.raises(SecurityError):
            OpalDrive(FakeOpal()).enable(bad)


def test_first_password_with_the_code_on_the_label():
    fake = FakeOpal(sid=b"aB3dE6g8")
    with pytest.raises(SecurityError, match="from its label"):
        OpalDrive(fake).enable("pw")
    for bad in ("short", "aB3dE6g89", "aB3dE-g8"):
        tries = fake.tries
        with pytest.raises(SecurityError, match="8 letters"):
            OpalDrive(fake).enable("pw", bad)
        assert fake.tries == tries  # a typing mistake never uses up an attempt
    with pytest.raises(SecurityError, match="capital"):
        OpalDrive(fake).enable("pw", "AB3DE6G8")
    assert fake.pins[p.SID] == b"aB3dE6g8" and not fake.active
    fake = FakeOpal(sid=b"aB3dE6g8", fail_on=(p.LOCKING_SP, p.ACTIVATE))
    with pytest.raises(SecurityError):
        OpalDrive(fake).enable("pw", "aB3dE6g8")
    assert fake.pins[p.SID] == b"aB3dE6g8"  # back to the label's code
    fake = FakeOpal(sid=b"aB3dE6g8")
    drive = OpalDrive(fake)
    drive.enable("pw", " aB3dE6g8 ")
    drive.lock("pw")
    assert not fake.readable and fake.data == "files"
    drive.unlock("pw")
    assert fake.readable


def test_the_label_code_also_works_when_a_reset_brought_back_the_public_one():
    fake = FakeOpal(fail_on=(p.LOCKING_SP, p.ACTIVATE))
    with pytest.raises(SecurityError):
        OpalDrive(fake).enable("pw", "aB3dE6g8")
    assert fake.pins[p.SID] == fake.msid and not fake.active  # put back as it was found
    fake.fail_on = None
    OpalDrive(fake).enable("pw", "aB3dE6g8")
    assert fake.pins[p.SID] == key(fake, "pw") and fake.data == "files"


def smart(passed, temperature=31, **counts):
    return {"smart_status": {"passed": passed}, "temperature": {"current": temperature},
            "power_on_time": {"hours": 1234}, "ata_smart_attributes": {"table": [
                {"id": int(k[1:]), "raw": {"value": v}} for k, v in counts.items()]}}


def test_drive_health(monkeypatch):
    monkeypatch.setattr(health, "WINDOWS", False)  # Windows has its own way, in test_windows.py
    assert health.assess(smart(True, a5=0, a9=99, a197=0))["state"] == "good"
    found = health.assess(smart(True, a5=8, a197=2))
    assert found["state"] == "warning" and len(found["notes"]) == 2
    assert health.assess(smart(False))["state"] == "failing"
    assert health.assess({})["state"] == "unknown"
    text = "\n".join(health.describe(found))
    assert "8 damaged sectors replaced" in text and "31" in text and "1,234 hours" in text
    asked = []

    def run(args, **_):
        asked.append(args)
        return type("Done", (), {"stdout": json.dumps(smart(True) if "sat" in args else {"smartctl": {}})})
    monkeypatch.setattr(health.os.path, "exists", lambda p: True)
    device = {"model": "One Touch", "tran": "usb"}
    monkeypatch.setattr(security.health, "read", lambda path, real=health.read: real(path, run))
    found = security.perform({"action": "health", "device": "/dev/sdx"}, open_transport=None, check=lambda p: device)
    assert found["state"] == "good"
    monkeypatch.undo()
    monkeypatch.setattr(health, "WINDOWS", False)
    monkeypatch.setattr(health.os.path, "exists", lambda p: True)
    asked.clear()
    assert health.read("/dev/sdx", run)["state"] == "good" and len(asked) == 2 and asked[1][-1] == "/dev/sdx"


@pytest.mark.skipif(os.name == "nt", reason="only Linux has this limit")
def test_seagate_health_on_linux_says_who_is_in_the_way(monkeypatch, tmp_path):
    monkeypatch.setattr(health, "WINDOWS", False)
    monkeypatch.setattr(health, "TOOL", os.devnull)
    silent = lambda *a, **k: subprocess.CompletedProcess(a, 2, "{}", "")
    for vendor, driver, blocked in (("0bc2", "uas", True), ("0bc2", "usb-storage", False), ("1058", "uas", False)):
        usb = tmp_path / vendor / driver / "4-1"
        disk = usb / "4-1:1.0" / "host0" / "disk"
        disk.mkdir(parents=True)
        (usb / "idVendor").write_text(vendor + "\n")
        (usb / "4-1:1.0" / "driver").symlink_to(tmp_path / driver)
        (usb / "driver").symlink_to(tmp_path / "usb")
        block = tmp_path / "block" / (vendor + driver)
        block.mkdir(parents=True)
        (block / "device").symlink_to(disk)
        monkeypatch.setattr(health, "BLOCK", str(tmp_path / "block"))
        found = health.read("/dev/" + vendor + driver, silent)
        assert found["state"] == "unknown" and found.get("blocked", False) is blocked
        assert ("Linux cannot read" in health.describe(found)[0]) is blocked
    assert health.read("/dev/gone", silent)["state"] == "unknown"


def test_recovery_codes_catch_typing_mistakes():
    code = recovery.new()
    raw = recovery.parse(code)
    assert recovery.parse(code.lower().replace("-", " ")) == raw and len(raw) == 25
    assert recovery.new() != code
    for at in range(25):
        for other in recovery.LETTERS:
            if other != raw[at]:
                with pytest.raises(ValueError):
                    recovery.parse(raw[:at] + other + raw[at + 1:])
        swapped = raw[:at] + raw[at:at + 2][::-1] + raw[at + 2:]
        if swapped != raw:
            with pytest.raises(ValueError):
                recovery.parse(swapped)


@pytest.mark.parametrize("mbr", [False, True])
def test_forgotten_password(mbr):
    fake = FakeOpal(mbr=mbr)
    drive, code = OpalDrive(fake), recovery.new()
    drive.enable("forgotten")
    drive.add_recovery("forgotten", code)
    fake.power_cycle()
    with pytest.raises(SecurityError, match="recovery code"):
        drive.recover(recovery.new(), "new")
    with pytest.raises(SecurityError, match="typing"):
        drive.recover("ABC", "new")
    assert fake.tries == 1 and not fake.readable
    drive.recover(code, "new")
    assert fake.readable and fake.data == "files"
    fake.power_cycle()
    with pytest.raises(WrongPassword):
        drive.unlock("forgotten")
    drive.unlock("new")
    drive.change_password("new", "newer")  # also after a recovery
    fake.power_cycle()
    drive.recover(code, "newest")  # the code outlives password changes
    newer = recovery.new()
    drive.add_recovery("newest", newer)
    with pytest.raises(SecurityError):
        drive.recover(code, "x")
    drive.recover(newer, "x")


def test_wrong_password_changes_nothing():
    fake = FakeOpal()
    drive = OpalDrive(fake)
    drive.enable("pw")
    for action in (lambda: drive.change_password("bad", "new"),
                   lambda: drive.add_recovery("bad", recovery.new())):
        with pytest.raises(WrongPassword):
            action()
    assert fake.pins[p.ADMIN1] == fake.pins[p.SID] == key(fake, "pw") and p.ADMIN2 not in fake.enabled


def test_recovery_that_half_fails_still_unlocks():
    fake, code = FakeOpal(), recovery.new()
    drive = OpalDrive(fake)
    drive.enable("old")
    drive.add_recovery("old", code)
    fake.power_cycle()
    fake.fail_on = (p.PIN_ADMIN1, p.SET)
    with pytest.raises(SecurityError, match="is unlocked"):
        drive.recover(code, "new")
    assert fake.readable


def test_erase_with_the_label_code():
    fake = FakeOpal()
    device = {"vendor": "Seagate ", "model": "One Touch w/PW", "mountpoints": [None]}
    OpalDrive(fake).enable("forgotten")
    fake.power_cycle()

    def erase(**extra):
        return security.perform({"action": "erase", "device": "/dev/sdx", "psid": "labelpsid123", **extra},
                                lambda _: fake, lambda _: device)
    for bad, why in ((dict(), "not confirmed"), (dict(confirm="ERASE", psid="WRONG"), "nothing was erased")):
        with pytest.raises(SecurityError, match=why):
            erase(**bad)
        assert fake.data and fake.active
    info = erase(confirm="ERASE")
    assert fake.data is None and fake.readable and not info["locking_enabled"]
    OpalDrive(fake).enable("fresh start")


def test_switching_from_toolkit_resets_once_and_leaves_the_drive_ready(monkeypatch):
    fake, ran = FakeOpal(), []
    device = {"vendor": "Seagate ", "model": "One Touch w/PW", "mountpoints": [None], "serial": "NABC1234"}
    there = dict(device)
    monkeypatch.setattr(security.prepare.drives, "_lsblk", lambda path: [there])
    OpalDrive(fake).enable("set elsewhere")
    monkeypatch.setattr(security.prepare.time, "sleep", lambda _: None)
    monkeypatch.setattr(security.prepare.shutil, "which", lambda tool, path=None: "/usr/bin/" + tool)
    busy = [1]

    def run(command, **_):
        assert fake.data is None, "the drive is erased before it is formatted"
        ran.append(command[5:])
        return subprocess.CompletedProcess(command, busy.pop() if busy else 0, "", "Device is busy\n")
    monkeypatch.setattr(security.prepare, "make_ready",
                        lambda *a, real=security.prepare.make_ready: real(*a, run=run))
    monkeypatch.setattr(security.prepare, "WINDOWS", False)

    def reset(**extra):
        return security.perform({"action": "erase", "device": "/dev/sdx", "psid": "labelpsid123", "confirm": "ERASE",
                                 "label": "One", **extra}, lambda _: fake, lambda _: device)
    for bad in (dict(label="a name that is too long"), dict(label="x'; rm"), dict(label="   "), dict(psid="WRONG"),
                dict(confirm="yes")):
        with pytest.raises((SecurityError, security.drives.DriveError)):
            reset(**bad)
        assert fake.data and fake.active and not ran, bad
    there["serial"] = "NXYZ9876"  # pulled out after the reset, and another one got its name
    with pytest.raises(security.drives.DriveError, match="another drive is connected"):
        reset()
    assert fake.data is None and not ran, "the other drive keeps its files"
    there.update(device)
    info = reset()
    assert fake.data is None and not info["locking_enabled"] and not info["replug_hint"]
    assert [c[1] for c in ran] == ["Format", "Format", "CreatePartitionAndFormat"]  # tried again while it was busy
    assert all(c[0].startswith("org.freedesktop.UDisks2.") for c in ran)
    assert ran[-1][-5:] == ["exfat", "1", "label", "s", "One"]
    OpalDrive(fake).enable("mine now", "")
    fake.power_cycle()
    OpalDrive(fake).unlock("mine now")
    monkeypatch.setattr(security.prepare.shutil, "which", lambda tool, path=None: None)
    with pytest.raises(security.drives.DriveError, match="exfatprogs"):
        reset()  # found out before anything is erased


def test_each_step_says_what_it_did():
    info = dict(supported=True, locking_enabled=True, locked=False, tested=True)
    for action in security.ACTIONS:
        first, *rest = cli.describe(info, action)
        assert bool(rest) == (action != "disable") and ("unless" in first) == (action in ("status", "erase")), action
    assert "few seconds" in cli.describe({**info, "replug_hint": True}, "unlock")[-1]
    assert len(cli.describe({**info, "supported": False}, "unlock")) == 1


def test_setting_a_password_needs_a_saved_recovery_code(monkeypatch):
    sent, typed = [], iter(["I HAVE A COPY", "", "WRONG", "I HAVE A COPY", "aB3dE6g8", "TAIL"])
    monkeypatch.setattr(recovery, "new", lambda: "AAAAA-AAAAA-AAAAA-AAAAA-ATAIL")
    monkeypatch.setattr(cli, "ask", lambda *_: next(typed).replace("TAIL", "atail"))
    monkeypatch.setattr(cli, "read_password", lambda text="": next(typed) if "SID" in text else "seven green boats")
    monkeypatch.setattr(security, "request", lambda *a, **k: sent.append(k) or dict(
        supported=True, locking_enabled=True, locked=False, tested=False))
    monkeypatch.setattr(security, "check_device", lambda _: lsblk())
    command = ["security", "enable", "--device", "/dev/sdx"]
    assert cli.main(command) and not sent
    assert cli.main(command) == 0 and sent[0]["recovery_code"].endswith("ATAIL")
    assert sent[0]["sid"] == "aB3dE6g8" and sent[0]["has_copy"]
    monkeypatch.setattr(security, "check_device", lambda _: lsblk(vendor="WD", model="My Book"))
    assert cli.main(command) and len(sent) == 1  # stopped before anything is typed


def test_only_supported_drives_after_confirming_a_copy():
    fake = FakeOpal()
    device = {"vendor": "WD", "model": "My Book 25EE", "mountpoints": [None]}
    ask = {"action": "enable", "device": "/dev/sdx", "password": "pw"}

    def perform(**extra):
        return security.perform({**ask, **extra}, lambda _: fake, lambda _: device)
    for action in security.CHANGES_SETTINGS:
        with pytest.raises(SecurityError, match="WD My Book"):
            perform(action=action, has_copy=True, confirm="ERASE")
    device.update(vendor="Seagate ", model="One Touch w/PW")
    with pytest.raises(SecurityError, match="copy"):
        perform()
    assert fake.log == []
    perform(has_copy=True)
    assert fake.active and fake.closed
    for name in ("LaCie Rugged", "TOSHIBA MQ01ABU050W", "ATA TOSHIBA MQ01ABU032BW", "Seagate BUP Ultra Touch"):
        assert security.supported(name)
    for name in ("", "WD My Passport", "Toshiba Canvio", "NotSeagate X", "Samsung PSSD T7", "TOSHIBA MQ01ABD100"):
        assert not security.supported(name)


def test_the_drive_is_unmounted_and_mounted_again(monkeypatch):
    for part in (security, drives):  # on Windows the helper holds the drive instead
        monkeypatch.setattr(part, "WINDOWS", False)
    done, mounted = [], {"/dev/sdx1", "/dev/sdx2"}

    def external():
        return [drives.Drive("/dev/sdx", "Seagate", "s", 10, True, [
            drives.Volume(p, "U", "Photos", "exfat", 10, 5, "/media/x" if p in mounted else None)
            for p in ("/dev/sdx1", "/dev/sdx2", "/dev/sdx3")])]

    def udisks(what, _, path):
        done.append((what, path))
        (mounted.discard if what == "unmount" else mounted.add)(path)

    def helper(action, *_, **__):
        if action in security.NEEDS_UNMOUNT:
            mounted.clear()
        done.append(action)
    monkeypatch.setattr(drives, "external", external)
    monkeypatch.setattr(drives, "_udisks", udisks)
    monkeypatch.setattr(security, "_is_root", lambda: False)
    monkeypatch.setattr(security, "_request", helper)
    both = [("mount", "/dev/sdx1"), ("mount", "/dev/sdx2")]
    for action, after in (("enable", both), ("disable", both), ("lock", []), ("change", []), ("status", [])):
        mounted.update(("/dev/sdx1", "/dev/sdx2")), done.clear()
        security.request(action, "/dev/sdx")
        assert done[0] == action and sorted(done[1:]) == after

    def refused(action, *_, **__):  # by the system, before the drive was touched
        raise SecurityError("administrator permission was not given")

    def failed(action, *_, **__):  # such as a wrong PSID
        mounted.clear()
        raise SecurityError("the drive did not accept this PSID")
    for action in ("enable", "disable", "lock", "erase"):
        for how, after in ((refused, []), (failed, both)):
            mounted.update(("/dev/sdx1", "/dev/sdx2")), done.clear()
            monkeypatch.setattr(security, "_request", how)
            with pytest.raises(SecurityError):
                security.request(action, "/dev/sdx")
            assert sorted(done) == after, (action, how)
    monkeypatch.setattr(security, "_is_root", lambda: True)  # with sudo it would open for the administrator
    monkeypatch.setattr(security, "_request", helper)
    for action in ("enable", "unlock"):
        mounted.update(("/dev/sdx1", "/dev/sdx2")), done.clear()
        security.request(action, "/dev/sdx")
        assert done == [action]


def test_files_appear_after_unlocking(monkeypatch):
    """Ubuntu's desktop opens only partitions that appear within seconds after a drive was connected."""
    monkeypatch.setattr(security, "_is_root", lambda: False)
    for part in (security, drives):
        monkeypatch.setattr(part, "WINDOWS", False)
    monkeypatch.setattr(security.time, "sleep", lambda _: None)
    monkeypatch.setattr(security, "_request", lambda *_, **__: {"supported": True})
    looks, done = [], []

    def external():
        looks.append(1)
        photos = drives.Volume("/dev/sdx1", "U", "Photos", "exfat", 10, 5, "/media/x" if done else None)
        other = drives.Volume("/dev/sdy1", "V", "Other", "exfat", 10, 5, None)
        return [drives.Drive("/dev/sdx", "Seagate", "s", 10, True, [photos] if len(looks) > 3 else []),
                drives.Drive("/dev/sdy", "Else", "t", 10, True, [other])]
    monkeypatch.setattr(drives, "external", external)
    monkeypatch.setattr(drives, "_udisks", lambda what, _, path: done.append((what, path)))
    for action in ("unlock", "recover", "erase"):
        looks.clear(), done.clear()
        assert security.request(action, "/dev/sdx") == {"supported": True}
        assert done == [("mount", "/dev/sdx1")], action

    def refuse(*_):
        raise drives.DriveError("not now")
    monkeypatch.setattr(drives, "_udisks", refuse)
    done.clear()
    assert security.request("unlock", "/dev/sdx")  # the drive is open all the same
    monkeypatch.setattr(drives, "external", lambda: [])
    assert security.request("unlock", "/dev/sdx")  # unplugged, or nothing on it: it must not wait for ever
    monkeypatch.setattr(security, "_request", lambda *_, **__: (_ for _ in ()).throw(SecurityError("wrong")))
    with pytest.raises(SecurityError, match="wrong"):
        security.request("unlock", "/dev/sdx")


def test_a_drive_that_was_swapped_is_left_alone():
    fake, out = FakeOpal(), []
    device = {"vendor": "Seagate", "model": "One Touch w/PW", "serial": " NEW1 ", "mountpoints": [None]}
    for action in (*security.ACTIONS, "health"):
        ask = {"action": action, "device": "/dev/sdx", "serial": "OLD1", "password": "pw", "has_copy": True,
               "psid": "X" * 32, "confirm": "ERASE", "new_password": "x", "recovery_code": "y"}
        with pytest.raises(SecurityError, match="another drive"):
            security.perform(ask, lambda _: out.append(1) or fake, lambda _: device)
    assert not out  # it was not even opened
    for known in ("NEW1", ""):  # some drives tell no serial number
        assert security.perform({"action": "status", "device": "/dev/sdx", "serial": known},
                                lambda _: fake, lambda _: device)["supported"]


@pytest.mark.skipif(os.name == "nt", reason="Windows locks each volume instead")
def test_files_are_closed_only_after_every_check(monkeypatch):
    fake, done = FakeOpal(), []
    OpalDrive(fake).enable("seven green boats")
    inner = {"path": "/dev/mapper/x", "mountpoints": ["/media/x"]}
    part = {"path": "/dev/sdx1", "mountpoints": ["/media/y"], "children": [inner]}
    device = {"path": "/dev/sdx", "vendor": "Seagate", "model": "One Touch w/PW", "mountpoints": [None],
              "children": [part]}

    def udisks(what, _, path):
        done.append((what, path))
        next(d for d in (part, inner) if d["path"] == path)["mountpoints"] = [None]
    monkeypatch.setattr(drives, "_udisks", udisks)

    def ask(action="lock", **extra):
        return security.perform({"action": action, "device": "/dev/sdx", "password": "seven green boats", **extra},
                                lambda _: fake, lambda _: device)
    for wrong in ({"serial": "OTHER"}, {"action": "disable"}, {"action": "erase", "psid": "X" * 32}):
        with pytest.raises(SecurityError):
            ask(**wrong)
    assert not done
    ask()
    assert done == [("unmount", "/dev/mapper/x"), ("unmount", "/dev/sdx1")]

    def busy(*_):
        raise drives.DriveError("Error unmounting /dev/sdx1: target is busy")
    monkeypatch.setattr(drives, "_udisks", busy)
    part["mountpoints"] = ["/media/y"]
    with pytest.raises(drives.DriveError, match="nother program is using"):
        ask()
    monkeypatch.setattr(drives, "_udisks", lambda *_: None)
    with pytest.raises(SecurityError, match="unmount the drive first"):  # the desktop was quick to open it again
        ask()


@pytest.mark.skipif(os.name == "nt", reason="Windows locks each volume instead")
def test_a_drive_is_reserved_while_its_lock_changes(monkeypatch):
    fake, real, close, busy, held = FakeOpal(), os.open, os.close, [0], set()
    OpalDrive(fake).enable("seven green boats")
    device = {"path": "/dev/sdx", "vendor": "Seagate", "model": "One Touch w/PW", "mountpoints": [None]}

    def opened(path, flags, *more, **how):
        if path != "/dev/sdx":
            return real(path, flags, *more, **how)
        assert flags & os.O_EXCL
        if busy[0]:
            busy[0] -= 1
            raise OSError(errno.EBUSY, "Device or resource busy")
        held.add(real(os.devnull, os.O_RDONLY))
        return max(held)
    monkeypatch.setattr(os, "open", opened)
    monkeypatch.setattr(os, "close", lambda number: (held.discard(number), close(number)))
    monkeypatch.setattr(security.time, "sleep", lambda _: None)

    def transport(path):
        assert held or action == "unlock"
        return fake
    for action, tries in ("lock", 0), ("unlock", 99), ("lock", 9), ("unlock", 99):
        busy[0] = tries
        security.perform({"action": action, "device": "/dev/sdx", "password": "seven green boats"},
                         transport, lambda _: device)
        assert not held
    busy[0], action = 99, "lock"
    with pytest.raises(SecurityError, match="still using this drive"):
        security.perform({"action": "lock", "device": "/dev/sdx", "password": "seven green boats"},
                         transport, lambda _: device)
    assert fake.readable, "nothing was sent to the drive"


@pytest.mark.parametrize("path", ["/dev/nvme0n1", "/dev/sda1", "/dev/../dev/sda", "sda", None,
                                  "/dev/sda\n", "/dev/sda;id"])
def test_helper_refuses_other_devices(path):
    out = io.StringIO()
    assert security.helper_main(io.StringIO(json.dumps({"action": "status", "device": path})), out)
    assert not json.loads(out.getvalue())["ok"]


def lsblk(**extra):
    return dict(path="/dev/sda", type="disk", tran="usb", rm=False, hotplug=True, vendor="Seagate ",
                model="One Touch HDD", serial="x", size=10, fstype=None, label=None, uuid=None,
                mountpoints=[None], fsavail=None) if not extra else {**lsblk(), **extra}


def test_drive_listing_hides_system_and_internal_disks():
    part = lsblk(path="/dev/sda1", type="part", fstype="exfat", uuid="AB", label="Photos",
                 mountpoints=["/media/me/Photos"], fsavail="5")
    found = drives.parse([lsblk(children=[part])])
    assert found[0].name == "Seagate One Touch HDD"
    assert (found[0].volumes[0].label, found[0].volumes[0].free) == ("Photos", 5)
    hidden = {**part, "path": "/dev/sda2", "label": "EFI", "parttype": drives.EFI_SYSTEM.upper()}
    assert [v.label for v in drives.parse([lsblk(children=[hidden, part])])[0].volumes] == ["Photos"]
    assert drives.parse([lsblk(tran="nvme", hotplug=False)]) == []
    for other in ({"tran": None, "rm": True}, {"tran": "mmc"}):  # a floppy drive, or a card in a built-in reader
        assert drives.parse([lsblk(**other)]) == [] and len(drives.parse([lsblk(**other, children=[part])])) == 1
    assert len(drives.parse([lsblk()])) == 1  # a USB drive without readable files may be locked
    for mount in ("/", "/boot/efi", "[SWAP]"):
        assert drives.parse([lsblk(children=[{**part, "mountpoints": [mount]}])]) == []
