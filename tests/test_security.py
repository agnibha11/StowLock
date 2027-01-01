import io
import json

import pytest

from fake_opal import FakeOpal
from stowlock import drives, security
from stowlock.opal import protocol as p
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
    assert drives.parse([lsblk(tran="nvme", hotplug=False)]) == []
    for mount in ("/", "/boot/efi", "[SWAP]"):
        assert drives.parse([lsblk(children=[{**part, "mountpoints": [mount]}])]) == []
