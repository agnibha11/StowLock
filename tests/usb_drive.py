"""A simulated One Touch with Password that the computer itself takes for a real USB drive.

It speaks USB/IP, so Linux (vhci_hcd) and Windows (usbip-win2) attach it with their own USB, disk
and file system drivers. Behind it are a disk image, the password chip from fake_opal.py and the
health data of a SATA drive:

    USB/IP  >  USB mass storage  >  SCSI  >  disk image, password chip, health data

The image and the chip's memory live in one folder, which can travel between systems.
"""
import collections
import json
import os
import socket
import struct
import sys
import threading
import time

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path[:0] = [HERE, os.path.join(HERE, "..", "src")]
from fake_opal import FakeOpal  # noqa: E402
from stowlock.opal import protocol as p  # noqa: E402
from stowlock.opal.transport import TransportError  # noqa: E402

SECTOR = 512
SERIAL = "SIMULATED001"
PSID = b"SIMULATED0PSID0FOR0TESTS0ONLY000"
SID = b"Simu1ate"
PROPERTIES = 0xFF01
NEVER = "never"  # a drive that does not answer
STALL, NO_DATA, UNLINKED = -32, 0, -104
# sense key, code, qualifier
GOOD, NOT_SUPPORTED, BAD_FIELD = (0, 0, 0), (5, 0x20, 0), (5, 0x24, 0)
OUT_OF_RANGE, CHANGED, FAILED = (5, 0x21, 0), (6, 0x28, 0), (4, 0x44, 0)
# What USB cases answer when the drive inside refuses to read or write because it is locked.
LOCKED = {"denied": (7, 0x20, 2), "unreadable": (3, 0x11, 0), "aborted": (0xB, 0, 0)}


class Chip(FakeOpal):
    """The password chip, with a memory that survives unplugging, as other Opal software expects it."""

    def __init__(self, path=None, **how):
        super().__init__(**how)
        self.path, self.erased = path, False
        if path:
            self.pins[p.PSID] = PSID
        if path and os.path.exists(path):
            with open(path) as file:
                kept = json.load(file)
            self.pins = {int(k): bytes.fromhex(v) for k, v in kept["pins"].items()}
            self.enabled, self.active = set(kept["enabled"]), kept["active"]
            self.range = {int(k): v for k, v in kept["range"].items()}
            self.mbr_enabled = kept["mbr"]

    def save(self):
        if self.path:
            with open(self.path + ".new", "w") as file:
                json.dump({"pins": {k: v.hex() for k, v in self.pins.items()}, "enabled": sorted(self.enabled),
                           "active": self.active, "range": self.range, "mbr": self.mbr_enabled}, file)
            os.replace(self.path + ".new", self.path)

    def _send(self, com, data):
        size, = struct.unpack_from(">I", data, 52)
        payload = data[56:56 + size]
        if payload != bytes([p.END_SESSION]):
            _, target, method, args, *_ = p.decode(payload)
            target, method = (int.from_bytes(x, "big") for x in (target, method))
            if target == p.SESSION_MANAGER and method == PROPERTIES:
                own = [p.Named(name, size) for name, size in (
                    (b"MaxComPacketSize", 2048), (b"MaxResponseComPacketSize", 2048), (b"MaxPacketSize", 2028),
                    (b"MaxIndTokenSize", 1992), (b"MaxPackets", 1), (b"MaxSubpackets", 1), (b"MaxMethods", 1))]
                self.wait, self.reply = self.delay, p.call(p.SESSION_MANAGER, PROPERTIES, [own])
                return
            if target == p.SESSION_MANAGER and len(args) > 3:  # the password may come along with the session
                given = {k: v for k, v in args[3:]}
                super()._send(com, data)
                if self.session and 0 in given:
                    who = given[3]
                    right, status = self._method(p.THIS_SP, p.AUTHENTICATE, [who, (0, given[0])])
                    if status or right != [1]:
                        self.session = None
                        self._answer([], status or 1)
                return
        super()._send(com, data)
        self.save()

    def _method(self, target, method, args):
        auth, sp = self.session["auth"], self.session["sp"]
        if method == p.GET and target == p.GLOBAL_RANGE and sp == p.LOCKING_SP and auth:
            first, last = (pair[1] for pair in args[0])
            return [[p.Named(k, {3: 0, 4: 0, **self.range}[k]) for k in range(first, last + 1)
                     if k in (3, 4, *self.range)]], 0
        if method == p.REVERT and p.PSID in auth:
            path = self.path
            self.path = None  # start afresh, but stay the same chip
            try:
                answer = super()._method(target, method, args)
            finally:
                self.path = path
            self.erased = True
            return answer
        return super()._method(target, method, args)


class Disk:
    """Everything below the USB plug."""

    def __init__(self, folder, size=None, bridge="scsi", locked="denied", label_sid=True, chip=True):
        os.makedirs(folder, exist_ok=True)
        self.image, self.bridge, self.locked = os.path.join(folder, "disk.img"), bridge, LOCKED[locked]
        if size:
            with open(self.image, "wb") as file:
                file.truncate(size)
        self.sectors = os.path.getsize(self.image) // SECTOR
        self.file = open(self.image, "r+b", buffering=0)
        self.chip = Chip(os.path.join(folder, "chip.json"), sid=SID if label_sid else None) if chip else None
        if self.chip:
            self.chip.save()
        self.sense, self.fresh, self.refused, self.log = GOOD, True, 0, []
        self.seen = collections.deque(maxlen=12)
        self.silent = None  # a command that it never answers in the plain mode
        self.slow = None  # a command that takes three seconds there
        self.unplug_at = None  # pull the cable after this many more written sectors
        self.unsaved = None  # as a list, the drive forgets what is only in its write cache when the cable goes

    def power_on(self):
        for at, old in reversed(self.unsaved or ()):
            self.file.seek(at)
            self.file.write(old)
        if self.unsaved:
            self.unsaved.clear()
        if self.chip:
            self.chip.power_cycle()
        self.sense, self.fresh = GOOD, True

    def close(self):
        self.file.close()

    def run(self, command, wanted, data=b""):
        """Carry out one SCSI command. Returns (worked, data)."""
        code = command[0]
        self.seen.append(bytes(command))
        if code == 0x03:  # what went wrong before
            key, asc, ascq = self.sense
            self.sense = GOOD
            return True, struct.pack(">BBBIBIBBBBH", 0x70, 0, key, 0, 10, 0, asc, ascq, 0, 0, 0)
        if self.fresh and code not in (0x12, 0xA0):  # every drive says once that it is new here
            self.fresh = False
            return self.fail(CHANGED)
        answer = self.carry_out(code, command, wanted, data)
        if isinstance(answer, tuple):
            return self.fail(answer)
        self.sense = GOOD
        return True, answer

    def fail(self, sense):
        self.sense = sense
        return False, b""

    def carry_out(self, code, c, wanted, data):
        if code in (0x00, 0x1E, 0x2F, 0x35, 0x91, 0x1B):  # ready, keep in, verify, save, start or stop
            if code in (0x35, 0x91):
                if self.unsaved:
                    self.unsaved.clear()
                os.fsync(self.file.fileno())
            return b""
        if code == 0x12:
            return self.inquiry(c)
        if code == 0xA0:
            return struct.pack(">I12x", 8)
        if code == 0x1A or code == 0x5A:
            return self.modes(c)
        if code == 0x25:
            return struct.pack(">II", min(self.sectors - 1, 0xFFFFFFFF), SECTOR)
        if code == 0x9E and c[1] & 0x1F == 0x10:
            return struct.pack(">QIBBH", self.sectors - 1, SECTOR, 0, 3, 0).ljust(32, b"\0")  # 4096 inside
        if code == 0x23:
            return struct.pack(">3xBII", 8, min(self.sectors, 0xFFFFFFFF), 2 << 24 | SECTOR)
        if code in (0x08, 0x28, 0xA8, 0x88, 0x0A, 0x2A, 0xAA, 0x8A):
            return self.files(code, c, data)
        if code in (0xA2, 0xB5):
            return self.security(c, wanted, data) if self.bridge == "scsi" else NOT_SUPPORTED
        if code in (0x85, 0xA1):
            return self.sata(c, wanted, data) if self.bridge != "none" else NOT_SUPPORTED
        return NOT_SUPPORTED

    def inquiry(self, c):
        pages = {0x00: bytes([0, 0x80, 0x83, 0xB1]), 0x80: SERIAL.encode(),
                 0x83: b"\x02\x01\x00\x14" + b"Seagate " + SERIAL.encode(), 0xB1: struct.pack(">H", 5400).ljust(60, b"\0")}
        if c[1] & 1:
            if c[2] not in pages:
                return BAD_FIELD
            return struct.pack(">BBH", 0, c[2], len(pages[c[2]])) + pages[c[2]]
        return b"\x00\x00\x06\x02\x1f\x00\x00\x02" + b"Seagate " + b"One Touch w/PW".ljust(16) + b"1708"

    def modes(self, c):
        cache = b"\x08\x12\x04" + bytes(17)  # its write cache is on
        pages = cache if c[2] & 0x3F in (0x08, 0x3F) else b""
        if c[2] & 0x3F not in (0x08, 0x3F, 0x1C, 0x0A):
            return BAD_FIELD
        if c[0] == 0x1A:
            return bytes([3 + len(pages), 0, 0, 0]) + pages
        return struct.pack(">HBBHH", 6 + len(pages), 0, 0, 0, 0) + pages

    def files(self, code, c, data):
        if code in (0x08, 0x0A):
            at, count = int.from_bytes(c[1:4], "big") & 0x1FFFFF, c[4] or 256
        elif code in (0x88, 0x8A):
            at, count = struct.unpack_from(">QI", c, 2)
        elif code in (0xA8, 0xAA):
            at, count = struct.unpack_from(">II", c, 2)
        else:
            at, count = int.from_bytes(c[2:6], "big"), int.from_bytes(c[7:9], "big")
        if at + count > self.sectors:
            return OUT_OF_RANGE
        if self.chip and not self.chip.readable:
            self.refused += 1
            return self.locked
        self.file.seek(at * SECTOR)
        if code not in (0x0A, 0x2A, 0x8A, 0xAA):
            return self.file.read(count * SECTOR)
        if self.unsaved is not None:
            self.unsaved.append((at * SECTOR, self.file.read(count * SECTOR)))
            self.file.seek(at * SECTOR)
        if self.unplug_at is not None:
            self.unplug_at -= count
            if self.unplug_at < 0:
                self.file.write(data[:len(data) // 2 // SECTOR * SECTOR])
                raise TransportError("the cable was pulled out")
        self.file.write(data)
        return b""

    # --- the password chip ---
    def trusted(self, receive, protocol, com, length, data):
        if not self.chip:
            return NOT_SUPPORTED
        if receive:
            if protocol == 0:
                return struct.pack(">6xH", 2) + b"\0\1" if com == 0 else BAD_FIELD
            if protocol != 1:
                return BAD_FIELD
            if com == 1:
                found = self.chip.discover()
                return FAILED if found is None else found[:length].ljust(length, b"\0")
            return self.chip.receive(com, length)
        if protocol == 2:
            return b""
        if protocol != 1 or com != self.chip.COM:
            return BAD_FIELD
        self.log.append(data)
        self.chip.send(com, data)
        if self.chip.erased:
            self.wipe()
        return b""

    def security(self, c, wanted, data):
        protocol, com, flag, amount = c[1], int.from_bytes(c[2:4], "big"), c[4], int.from_bytes(c[6:10], "big")
        length = amount * 512 if flag & 0x80 else amount
        return BAD_FIELD if length != wanted else self.trusted(c[0] == 0xA2, protocol, com, length, data)

    def wipe(self):
        """Everything on the drive becomes noise, as its encryption key is gone."""
        self.chip.erased = False
        self.file.seek(0)
        self.file.truncate(0)
        self.file.truncate(self.sectors * SECTOR)
        self.file.write(os.urandom(1 << 20))

    # --- the SATA drive inside ---
    def sata(self, c, wanted, data):
        feature, count, low, mid, high, what = (c[i] for i in ((4, 6, 8, 10, 12, 14) if c[0] == 0x85
                                                              else (3, 4, 5, 6, 7, 9)))
        if what in (0x5C, 0x5E):
            return self.trusted(what == 0x5C, feature, high << 8 | mid, (low << 8 | count) * 512, data)
        if what == 0xEC:
            return self.identify()
        if what == 0xB0 and (mid, high) == (0x4F, 0xC2) and feature in (0xD0, 0xD1):
            return self.smart(feature == 0xD1)
        return BAD_FIELD

    def identify(self):
        words = [0] * 256

        def text(at, count, value):
            raw = value.ljust(count * 2).encode()
            words[at:at + count] = struct.unpack(f">{count}H", raw)
        text(10, 10, SERIAL)
        text(23, 4, "0001")
        text(27, 20, "ST5000LM000-SIMULATED")
        for at, value in {0: 0x40, 49: 0x0F00, 53: 7, 80: 0x0FF0, 82: 0x4069, 83: 0x7401, 84: 0x4163, 85: 0x4069,
                          86: 0xB401, 87: 0x4163, 88: 0x007F, 106: 0x6003, 217: 5400, 222: 0x10FF}.items():
            words[at] = value
        words[60], words[61] = min(self.sectors, 0xFFFFFFF) & 0xFFFF, min(self.sectors, 0xFFFFFFF) >> 16
        for part in range(4):
            words[100 + part] = self.sectors >> 16 * part & 0xFFFF
        raw = struct.pack("<255H", *words[:255]) + b"\xa5"
        return raw + bytes([-sum(raw) & 0xFF])

    def smart(self, limits):
        raw = bytearray(512)
        raw[0] = 10
        for place, (number, value, lowest, amount) in enumerate((
                (5, 100, 10, 0), (9, 99, 0, 1234), (194, 31, 0, 31), (197, 100, 0, 0), (198, 100, 0, 0))):
            at = 2 + 12 * place
            if limits:
                raw[at:at + 2] = bytes([number, lowest])
            else:
                raw[at:at + 11] = struct.pack("<BHBB", number, 0x33, value, value) + amount.to_bytes(6, "little")
        raw[511] = -sum(raw) & 0xFF
        return bytes(raw)


class Server:
    """The USB plug. Attach it with: usbip attach -r 127.0.0.1 -b 1-1"""
    DEVICE = struct.pack("<BBHBBBBHHHBBBB", 18, 1, 0x200, 0, 0, 0, 64, 0x0BC2, 0xAB70, 0x1708, 1, 2, 3, 1)
    PARTS = (struct.pack("<BBBBBBBBB", 9, 4, 0, 0, 2, 8, 6, 0x50, 0)
             + struct.pack("<BBBBHB", 7, 5, 0x81, 2, 512, 0) + struct.pack("<BBBBHB", 7, 5, 0x02, 2, 512, 0))
    # The fast mode (UAS) that a real one also offers: commands, answers, data in and data out on their own ends.
    FAST = struct.pack("<BBBBBBBBB", 9, 4, 0, 1, 4, 8, 6, 0x62, 0) + b"".join(
        struct.pack("<BBBBHB", 7, 5, end, 2, 512, 0) + bytes([4, 0x24, number, 0])
        for number, end in ((1, 0x01), (2, 0x82), (3, 0x83), (4, 0x04)))
    TEXTS = {1: "Seagate", 2: "One Touch w/PW", 3: SERIAL}

    def __init__(self, disk, port=3240, fast=False):
        self.parts = self.PARTS + (self.FAST if fast else b"")
        self.setting, self.settings, self.plain = 0, [], []  # what was chosen, and the commands in the plain mode
        self.risked = []  # how much was not yet saved each time the plain mode was chosen
        self.disk, self.connection, self.attached = disk, None, threading.Event()
        self.error = None
        self.listener = socket.create_server(("127.0.0.1", port))
        threading.Thread(target=self._listen, daemon=True).start()

    def close(self):
        self.unplug()
        self.listener.close()

    def unplug(self):
        """Pull the cable, at any moment."""
        connection, self.connection = self.connection, None
        if connection:
            for step in (lambda: connection.shutdown(socket.SHUT_RDWR), connection.close):
                try:
                    step()
                except OSError:
                    pass
        self.attached.clear()

    def _listen(self):
        while True:
            try:
                connection, _ = self.listener.accept()
            except OSError:
                return
            threading.Thread(target=self._greet, args=(connection,), daemon=True).start()

    @staticmethod
    def _read(connection, size):
        data = bytearray()
        while len(data) < size:
            part = connection.recv(size - len(data))
            if not part:
                raise ConnectionError
            data += part
        return bytes(data)

    def _about(self):
        return (b"/sys/devices/simulated/1-1".ljust(256, b"\0") + b"1-1".ljust(32, b"\0")
                + struct.pack(">IIIHHHBBBBBB", 1, 2, 3, 0x0BC2, 0xAB70, 0x1708, 0, 0, 0, 1, 1, 1))

    def _greet(self, connection):
        try:
            connection.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
            version, what, _ = struct.unpack(">HHI", self._read(connection, 8))
            if what == 0x8005:
                connection.sendall(struct.pack(">HHII", version, 5, 0, 1) + self._about() + bytes([8, 6, 0x50, 0]))
                connection.close()
            elif what == 0x8003:
                self._read(connection, 32)
                self.unplug()
                self.disk.power_on()
                self.connection = connection
                connection.sendall(struct.pack(">HHI", version, 3, 0) + self._about())
                self.attached.set()
                self._serve(connection)
        except (OSError, ConnectionError):
            pass
        except TransportError:  # the test pulled the cable
            self.unplug()
        except Exception as error:  # noqa: BLE001 - shown by the test
            self.error = error
            self.unplug()
            raise

    def _serve(self, connection):
        self.stalled, self.answer, self.status, self.wanted, self.pending = False, b"", None, 0, None
        self.setting, self.queue, self.said, self.listening = 0, collections.deque(), collections.deque(), []
        self.data_in, self.data_out, self.fetching = None, None, None
        while True:
            head = self._read(connection, 48)
            command, number, _, inward, endpoint = struct.unpack_from(">IIIII", head)
            if command == 2:
                # Most were answered already. What still waits is given up by the computer.
                gone = struct.unpack_from(">I", head, 20)[0]
                waits = [item for item in self.listening if item[0] == gone]
                self.listening = [item for item in self.listening if item[0] != gone]
                if self.fetching and self.fetching[0] == gone:
                    waits, self.fetching = [self.fetching], None
                connection.sendall(struct.pack(">IIIIIi24x", 4, number, 0, 0, 0, UNLINKED if waits else 0))
                continue
            size, = struct.unpack_from(">I", head, 24)
            data = b"" if inward else self._read(connection, size)
            if endpoint == 0:
                status, answer = self._control(head[40:48], size)
            elif self.setting:
                self._quickly(connection, number, endpoint, size, data)
                continue
            elif inward:
                status, answer = self._inward(size)
            else:
                status, answer = self._outward(data)
            if answer is NEVER:
                self.fetching = (number, size)
                continue
            self._reply(connection, number, status, len(answer) if inward else size, answer if inward else b"")

    @staticmethod
    def _reply(connection, number, status, size, answer=b""):
        connection.sendall(struct.pack(">IIIIIiIIII8x", 3, number, 0, 0, 0, status, size, 0, 0xFFFFFFFF, 0) + answer)

    # --- the fast mode ---
    def _quickly(self, connection, number, endpoint, size, data):
        if endpoint == 1:
            self._reply(connection, number, 0, size)
            self._take(data)
        elif endpoint == 2:
            self.listening.append((number, size))
        elif endpoint == 3:
            tag, answer, wanted = self.data_in
            self.data_in = None
            self._reply(connection, number, 0, min(len(answer), size), answer[:size])
            self._end(tag, GOOD)
        else:
            self._reply(connection, number, 0, size)
            tag, command, got, wanted = self.data_out
            got += data
            if len(got) >= wanted:
                self.data_out = None
                worked, _ = self.disk.run(command, wanted, bytes(got))
                self._end(tag, GOOD if worked else self.disk.sense)
        self._next()
        while self.said and self.listening:
            (wait, room), message = self.listening.pop(0), self.said.popleft()
            self._reply(connection, wait, 0, len(message), message[:room])

    def _take(self, data):
        kind, tag = data[0], int.from_bytes(data[2:4], "big")
        if kind == 1:
            self.queue.append((tag, data[16:32]))
        else:  # give something up or start over
            self.queue.clear()
            self.data_in = self.data_out = None
            self.said.append(struct.pack(">BBH4x", 4, 0, tag))

    def _next(self):
        """The one pair of data ends serves one command after another."""
        while self.queue and not self.data_in and not self.data_out:
            tag, command = self.queue.popleft()
            size = self._size(command)
            if command[0] in (0x0A, 0x2A, 0x8A, 0xAA) or command[0] == 0xB5:
                self.data_out = (tag, command, bytearray(), size)
                self.said.append(struct.pack(">BBH", 7, 0, tag))
                return
            worked, answer = self.disk.run(command, size)
            if worked and answer:
                self.data_in = (tag, answer[:size], size)
                self.said.append(struct.pack(">BBH", 6, 0, tag))
                return
            self._end(tag, GOOD if worked else self.disk.sense)

    def _end(self, tag, sense):
        key, asc, ascq = sense
        self.disk.sense = GOOD
        more = struct.pack(">BBBIBIBBBBH", 0x70, 0, key, 0, 10, 0, asc, ascq, 0, 0, 0) if key else b""
        self.said.append(struct.pack(">BBHHB7xH", 3, 0, tag, 0, 2 if key else 0, len(more)) + more)

    @staticmethod
    def _size(c):
        """How much a command moves. The plain mode says it beside the command, the fast one does not."""
        code = c[0]
        if code in (0x08, 0x0A):
            return (c[4] or 256) * SECTOR
        if code in (0x28, 0x2A):
            return int.from_bytes(c[7:9], "big") * SECTOR
        if code in (0xA8, 0xAA):
            return int.from_bytes(c[6:10], "big") * SECTOR
        if code in (0x88, 0x8A):
            return int.from_bytes(c[10:14], "big") * SECTOR
        if code in (0xA2, 0xB5):
            amount = int.from_bytes(c[6:10], "big")
            return amount * 512 if c[4] & 0x80 else amount
        if code in (0x12, 0x5A, 0x23):
            return int.from_bytes(c[3:5] if code == 0x12 else c[7:9], "big")
        if code in (0x1A, 0x03):
            return c[4]
        if code == 0x9E:
            return int.from_bytes(c[10:14], "big")
        return 8 if code == 0x25 else int.from_bytes(c[6:10], "big") if code == 0xA0 else 1 << 16

    def _control(self, setup, size):
        kind, request, value, index, length = struct.unpack("<BBHHH", setup)
        if (kind, request) == (0x80, 6):
            what, which = value >> 8, value & 0xFF
            whole = {1: self.DEVICE, 2: struct.pack("<BBHBBBBB", 9, 2, 9 + len(self.parts), 1, 1, 0, 0x80, 250) + self.parts,
                     6: struct.pack("<BBHBBBBBB", 10, 6, 0x200, 0, 0, 0, 64, 1, 0)}.get(what)
            if what == 3:
                whole = b"\x04\x03\x09\x04" if not which else None
                if which in self.TEXTS:
                    raw = self.TEXTS[which].encode("utf-16-le")
                    whole = bytes([2 + len(raw), 3]) + raw
            return (0, whole[:min(length, size)]) if whole else (STALL, b"")
        if (kind, request) == (0xA1, 0xFE):
            return 0, b"\0"
        if kind == 0x02 and request == 1 or (kind, request) == (0x21, 0xFF):
            self.stalled = False  # the computer has seen that the command failed
            if kind == 0x21:
                self.answer, self.status, self.pending = b"", None, None
            return 0, b""
        if request == 0 and kind & 0x80:
            return 0, b"\0\0"
        if request in (8, 10) and kind & 0x80:
            return 0, b"\1" if request == 8 else b"\0"
        if request == 11:
            self.setting = value
            if not value:
                self.risked.append(len(self.disk.unsaved or ()))
            self.settings.append(value)
            self.stalled, self.answer, self.status, self.wanted, self.pending = False, b"", None, 0, None
            self.queue.clear(), self.said.clear()
            self.data_in = self.data_out = None
        return (0, b"") if request in (9, 11, 1, 3) else (STALL, b"")

    def _outward(self, data):
        if self.pending:
            command, got, size = self.pending
            got += data
            self.pending = (command, got, size)
            if len(got) >= size:
                self.pending = None
                self._finish(command, size, False, bytes(got))
            return 0, b""
        if len(data) != 31 or data[:4] != b"USBC":
            return STALL, b""
        self.tag, size, flags, _, length = struct.unpack_from("<4xIIBBB", data)
        command = data[15:15 + 16]
        assert 0 < length <= 16
        if size and not flags & 0x80:
            self.pending = (command, bytearray(), size)
        else:
            self._finish(command, size, True)
        return 0, b""

    def _finish(self, command, size, inward, data=b""):
        self.plain.append(bytes(command))
        if command[0] == self.disk.silent:
            self.status = NEVER
            return
        if command[0] == self.disk.slow:
            time.sleep(3)
        worked, answer = self.disk.run(command, size, data)
        answer = answer[:size] if inward else b""
        self.answer, self.wanted = answer, size if inward else 0
        self.status = struct.pack("<4sIIB", b"USBS", self.tag, size - len(answer) if inward else 0, not worked)
        self.stalled = inward and size > 0 and not answer
        if self.stalled:
            self.wanted = 0

    def _inward(self, size):
        if self.status is NEVER:
            return 0, NEVER
        if self.stalled:
            return STALL, b""
        if self.wanted:
            part, self.answer = self.answer[:size], self.answer[size:]
            self.wanted = max(0, self.wanted - size) if len(part) == size else 0
            return 0, part
        if self.status is None:
            return STALL, b""
        answer, self.status = self.status, None
        return 0, answer


if __name__ == "__main__":
    folder = sys.argv[1]
    drive = Disk(folder, None if os.path.exists(os.path.join(folder, "disk.img")) else 600 << 20)
    server = Server(drive)
    print("ready", flush=True)
    threading.Event().wait()
