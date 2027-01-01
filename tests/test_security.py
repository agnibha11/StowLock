import io
import json

import pytest

from fake_opal import FakeOpal
from stowlock import drives, health, security
from stowlock import cli
from stowlock.opal import protocol as p
from stowlock.opal import recovery
from stowlock.opal.drive import OpalDrive, SecurityError, WrongPassword
from stowlock.opal.transport import command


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


def test_whole_life_of_a_password():
    fake = FakeOpal(delay=2)
    drive = OpalDrive(fake)
    assert drive.info["supported"] and not drive.info["locking_enabled"]
    drive.enable("correct horse")
    assert fake.readable and fake.pins[p.SID] == b"correct horse"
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
    assert fake.pins[p.SID] == fake.pins[p.ADMIN1] == b"old"


def test_owned_drive_and_bad_passwords_are_refused():
    fake = FakeOpal()
    fake.pins[p.SID] = b"someone else"
    with pytest.raises(SecurityError, match="another"):
        OpalDrive(fake).enable("pw")
    for bad in ("", "x" * 33, "é" * 17):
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


def smart(passed, temperature=31, **counts):
    return {"smart_status": {"passed": passed}, "temperature": {"current": temperature},
            "power_on_time": {"hours": 1234}, "ata_smart_attributes": {"table": [
                {"id": int(k[1:]), "raw": {"value": v}} for k, v in counts.items()]}}


def test_drive_health(monkeypatch):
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
    monkeypatch.setattr(health.os.path, "exists", lambda p: True)
    asked.clear()
    assert health.read("/dev/sdx", run)["state"] == "good" and len(asked) == 2 and asked[1][-1] == "/dev/sdx"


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
    assert fake.pins[p.ADMIN1] == fake.pins[p.SID] == b"pw" and p.ADMIN2 not in fake.enabled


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
    device = {"model": "One Touch", "mountpoints": [None]}
    OpalDrive(fake).enable("forgotten")
    fake.power_cycle()

    def erase(**extra):
        return security.perform({"action": "erase", "device": "/dev/sdx", "psid": "labelpsid123", **extra},
                                lambda _: fake, lambda _: device)
    for bad, why in ((dict(confirm="ERASE"), "not been tested"),
                     (dict(accept_untested=True), "not confirmed"),
                     (dict(accept_untested=True, confirm="ERASE", psid="WRONG"), "nothing was erased")):
        with pytest.raises(SecurityError, match=why):
            erase(**bad)
        assert fake.data and fake.active
    info = erase(accept_untested=True, confirm="ERASE")
    assert fake.data is None and fake.readable and not info["locking_enabled"]
    OpalDrive(fake).enable("fresh start")


def test_setting_a_password_needs_a_saved_recovery_code(monkeypatch):
    sent, typed = [], iter(["I HAVE A COPY", "", "WRONG", "I HAVE A COPY", "aB3dE6g8", "TAIL"])
    monkeypatch.setattr(recovery, "new", lambda: "AAAAA-AAAAA-AAAAA-AAAAA-ATAIL")
    monkeypatch.setattr(cli, "ask", lambda *_: next(typed).replace("TAIL", "atail"))
    monkeypatch.setattr(cli, "read_password", lambda *_: "pw")
    monkeypatch.setattr(security, "request", lambda *a, **k: sent.append(k) or dict(
        supported=True, locking_enabled=True, locked=False, tested=False))
    command = ["security", "enable", "--device", "/dev/sdx", "--untested-hardware"]
    assert cli.main(command) and not sent
    assert cli.main(command) == 0 and sent[0]["recovery_code"].endswith("ATAIL")
    assert sent[0]["sid"] == "aB3dE6g8"


def test_untested_hardware_gate():
    fake = FakeOpal()
    device = {"model": "One Touch", "mountpoints": [None]}
    ask = {"action": "enable", "device": "/dev/sdx", "password": "pw"}
    with pytest.raises(SecurityError, match="not been tested"):
        security.perform(ask, lambda _: fake, lambda _: device)
    assert fake.log == []
    security.perform({**ask, "accept_untested": True}, lambda _: fake, lambda _: device)
    assert fake.active and fake.closed
    device["mountpoints"] = ["/media/x"]
    with pytest.raises(SecurityError, match="unmount"):
        security.perform({"action": "lock", "device": "/dev/sdx", "password": "pw"},
                         lambda _: fake, lambda _: device)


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
    for mount in ("/", "/boot/efi", "[SWAP]"):
        assert drives.parse([lsblk(children=[{**part, "mountpoints": [mount]}])]) == []
