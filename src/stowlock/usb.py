"""Ask a USB drive directly, for the one question that Linux keeps from Seagate drives.

Linux's fast USB driver (uas) refuses ATA questions for every Seagate drive, as some old ones could not
take them. This is about the fast mode only. So the driver lets go of the drive for a moment, the question
goes through the drive's plain mode, and the driver takes the drive back. No setting of the system or the
drive is changed, and only commands that read are sent. Needs root, and the drive's files must be closed.
"""
import contextlib
import ctypes
import errno
import fcntl
import os
import signal
import struct
import time

from .opal.transport import TransportError

BLOCK, NODES, PROBE = "/sys/block", "/dev/bus/usb", "/sys/bus/usb/drivers_probe"
FAST = "uas"
PLAIN = (8, 6, 0x50)  # mass storage, SCSI, one command at a time
WAIT = 20_000  # milliseconds; a sleeping drive takes up to ten seconds to start
ENDED = (signal.SIGINT, signal.SIGTERM, signal.SIGHUP)


class Refused(TransportError):
    """The drive ended this transfer by itself, unlike one that does not answer or is gone."""


class _Bulk(ctypes.Structure):
    _fields_ = [("ep", ctypes.c_uint), ("len", ctypes.c_uint), ("timeout", ctypes.c_uint), ("data", ctypes.c_void_p)]


class _Control(ctypes.Structure):
    _fields_ = [("kind", ctypes.c_uint8), ("request", ctypes.c_uint8), ("value", ctypes.c_uint16),
                ("index", ctypes.c_uint16), ("length", ctypes.c_uint16), ("timeout", ctypes.c_uint32),
                ("data", ctypes.c_void_p)]


class _Setting(ctypes.Structure):
    _fields_ = [("interface", ctypes.c_uint), ("setting", ctypes.c_uint)]


class _Driver(ctypes.Structure):
    _fields_ = [("interface", ctypes.c_int), ("code", ctypes.c_int), ("data", ctypes.c_void_p)]


class _Claim(ctypes.Structure):
    _fields_ = [("interface", ctypes.c_uint), ("flags", ctypes.c_uint), ("driver", ctypes.c_char * 256)]


def _code(direction, number, kind=None):
    return direction << 30 | (ctypes.sizeof(kind) if kind else 0) << 16 | ord("U") << 8 | number


CONTROL, BULK, SETTING = _code(3, 0, _Control), _code(3, 2, _Bulk), _code(2, 4, _Setting)
RELEASE, DRIVER, CLEAR = _code(2, 16, ctypes.c_uint), _code(3, 18, _Driver), _code(2, 21, ctypes.c_uint)
CONNECT, CLAIM, ONLY_FROM = _code(0, 23), _code(2, 27, _Claim), 1


def _text(*path):
    with open(os.path.join(*path), errors="replace") as file:
        return file.read(256).strip()


class Place:
    """Where a drive is plugged in, as the system describes it."""

    def __init__(self, path):
        self.disk = os.path.basename(path)
        folder = os.path.realpath(os.path.join(BLOCK, self.disk, "device"))
        self.interface = None
        while not os.path.exists(os.path.join(folder, "idVendor")):
            if self.interface is None and os.path.exists(os.path.join(folder, "bInterfaceNumber")):
                self.interface = folder
            if folder == os.path.dirname(folder):
                raise OSError("this drive is not connected by USB")
            folder = os.path.dirname(folder)
        self.device, self.maker = folder, _text(folder, "idVendor")
        self.at = int(_text(folder, "busnum")), int(_text(folder, "devnum"))
        if self.interface is None:
            raise OSError("this drive is not connected by USB")
        self.number = int(_text(self.interface, "bInterfaceNumber"), 16)

    @property
    def driver(self):
        return os.path.basename(os.path.realpath(os.path.join(self.interface, "driver")))

    def disks(self):
        """The names of the disks that are there now."""
        found = []
        for folder, names, _ in os.walk(self.interface):
            if os.path.basename(folder) == "block":
                found += names
                names[:] = []
        return found


def refused(path):
    """True for a Seagate drive on the fast driver."""
    try:
        place = Place(path)
    except (OSError, ValueError):
        return False
    return place.driver == FAST and place.maker == "0bc2"


def plain_ends(raw, number):
    """The setting of an interface that stands for the plain mode, and its two ends: (setting, in, out)."""
    at, found = 0, None
    while at + 2 <= len(raw) and raw[at] >= 2:
        part = raw[at:at + raw[at]]
        at += raw[at]
        if part[1] == 4 and len(part) >= 9:
            if found and len(found) == 3:
                break
            found = [part[3]] if part[2] == number and tuple(part[5:8]) == PLAIN else None
        elif part[1] == 5 and len(part) >= 7 and found and part[3] & 3 == 2:
            if part[2] & 0x80 and len(found) == 1:
                found.append(part[2])
            elif not part[2] & 0x80 and len(found) == 2:
                found.append(part[2])
    if not found or len(found) != 3:
        raise TransportError("the drive has no plain USB mode")
    return tuple(found)


class Plain:
    """The plain USB mode of a drive: one command, its data, then how it went."""

    def __init__(self, number, interface, ends):
        self.number, self.interface, (self.setting, self.into, self.out) = number, interface, ends
        self.tag, self.lost = 0, False
        self._call(SETTING, _Setting(interface, self.setting))

    def _call(self, code, what):
        try:
            return fcntl.ioctl(self.number, code, what)
        except OSError as error:
            kind = Refused if error.errno == errno.EPIPE else TransportError
            raise kind(f"the drive did not accept the command: {error.strerror}") from None

    def _move(self, end, data):
        """Send data, or fetch as much. Returns what came."""
        room = ctypes.create_string_buffer(data, len(data))
        count = self._call(BULK, _Bulk(end, len(data), WAIT, ctypes.addressof(room)))
        return room.raw[:count]

    def _clear(self, end):
        self._call(CLEAR, ctypes.c_uint(end))

    def _start_over(self):
        """What the standard asks for after a mix-up."""
        self._call(CONTROL, _Control(0x21, 0xFF, 0, self.interface, 0, 5000, None))
        self._clear(self.into)
        self._clear(self.out)

    def raw(self, command, receive, data):
        """The same as in opal.transport, for commands that read."""
        if not receive or self.lost:
            raise TransportError("the drive does not answer")
        self.lost = True  # unless everything below comes to a proper end
        self.tag += 1
        self._move(self.out, struct.pack("<4sIIBBB16s", b"USBC", self.tag, len(data), 0x80, 0, len(command),
                                         bytes(command)))
        got = b""
        if data:
            try:
                got = self._move(self.into, data)
            except Refused:
                self._clear(self.into)  # it has nothing to say about this command
        try:
            end = self._move(self.into, bytes(13))
        except Refused:
            self._clear(self.into)
            end = self._move(self.into, bytes(13))
        if len(end) != 13 or end[:4] != b"USBS" or end[4:8] != struct.pack("<I", self.tag) or end[12] > 1:
            self._start_over()
            self.lost = False
            raise TransportError("the drive gave no proper answer")
        self.lost = False
        if end[12] or len(got) != len(data):
            raise TransportError("the drive or its USB adapter rejected the command")
        return got

    def wake(self):
        """Drives report once that something has changed, instead of answering."""
        for _ in range(4):
            try:
                self.raw(bytes(6), True, b"")
                return
            except TransportError:
                if self.lost:
                    raise
                self.raw(bytes([3, 0, 0, 0, 18, 0]), True, bytes(18))  # why


@contextlib.contextmanager
def _undisturbed():
    """A closed terminal or Ctrl+C must not leave the drive without its driver."""
    before = signal.pthread_sigmask(signal.SIG_BLOCK, ENDED)
    try:
        yield
    finally:
        signal.pthread_sigmask(signal.SIG_SETMASK, before)


def _give_back(number, place):
    """Let the system take the drive again, and wait until it is there."""
    with contextlib.suppress(OSError):
        fcntl.ioctl(number, RELEASE, ctypes.c_uint(place.number))
    for attempt in range(3):
        try:
            fcntl.ioctl(number, DRIVER, _Driver(place.number, CONNECT, None))
        except OSError:
            with contextlib.suppress(OSError), open(PROBE, "w") as file:
                file.write(os.path.basename(place.interface))
        end = time.monotonic() + 10
        while place.driver == FAST and time.monotonic() < end:
            if place.disks():
                return True
            time.sleep(0.05)
        if not os.path.exists(place.device):
            break  # it was unplugged
        time.sleep(0.5)
    return False


@contextlib.contextmanager
def directly(path, held):
    """Yields a link for raw(). held() is called once the system has let go of the drive, to let go of it too."""
    place = Place(path)
    node = os.path.join(NODES, "%03d" % place.at[0], "%03d" % place.at[1])
    number = os.open(node, os.O_RDWR | os.O_CLOEXEC | os.O_NOFOLLOW)
    try:
        # These numbers are given to the next drive once one is unplugged.
        made = os.fstat(number).st_rdev
        if f"{os.major(made)}:{os.minor(made)}" != _text(place.device, "dev") or Place(path).at != place.at:
            raise OSError("the drive was unplugged")
        ends = plain_ends(os.read(number, 65536)[18:], place.number)
        with _undisturbed():
            fcntl.ioctl(number, CLAIM, _Claim(place.number, ONLY_FROM, FAST.encode()))
            back = False
            try:
                held()
                yield Plain(number, place.number, ends)
            finally:
                back = _give_back(number, place)
            if not back:
                raise TransportError("unplug the drive and connect it again")
    finally:
        os.close(number)
