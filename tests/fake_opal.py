"""A simulated Opal 2 drive, enough to exercise every StowLock request."""
import struct

from stowlock.opal import protocol as p
from stowlock.opal.protocol import Named
from stowlock.opal.transport import TransportError


class FakeOpal:
    COM = 0x07FE

    def __init__(self, mbr=False, fail_on=None, delay=0, sid=None):
        self.msid = b"FACTORYMSID"
        self.pins = {p.SID: sid or self.msid, p.ADMIN1: b"", p.ADMIN2: b"",
                     p.PSID: b"LABELPSID123"}
        self.enabled = {p.SID, p.PSID, p.ADMIN1}
        self.data = "files"
        self.tries = 0
        self.active = False
        self.range = {5: 0, 6: 0, 7: 0, 8: 0, 9: []}
        self.mbr_enabled, self.mbr_done = mbr, False
        self.fail_on, self.delay = fail_on, delay
        self.session, self.reply, self.wait, self.log = None, b"", 0, []
        self.mode, self.closed = "fake", False
        self.sent, self.cut, self.unplugged = 0, None, False

    # --- transport interface ---
    def close(self):
        self.closed = True

    def cable_out(self, number, after):
        """Pull the cable at the given message, before or after the drive acts on it."""
        self.sent, self.cut = 0, (number, after)

    def discover(self):
        if self.unplugged:
            return None
        locked = self.range[7] and self.range[5]
        flags = (1 | self.active << 1 | bool(locked) << 2 | 8 | self.mbr_enabled << 4
                 | self.mbr_done << 5)
        body = (struct.pack(">HBB12x", 1, 0x10, 12)
                + struct.pack(">HBBB11x", 2, 0x10, 12, flags)
                + struct.pack(">HBBHHB11x", 0x203, 0x10, 16, self.COM, 1, 0))
        return (struct.pack(">I44x", 44 + len(body)) + body).ljust(2048, b"\0")

    def send(self, com, data):
        if self.unplugged:
            raise TransportError("gone")
        self.sent += 1
        if self.cut and self.sent == self.cut[0]:
            if self.cut[1]:
                self._send(com, data)
            self.unplugged = True
            raise TransportError("gone")
        self._send(com, data)

    def _send(self, com, data):
        assert com == self.COM and len(data) % 512 == 0
        total, = struct.unpack_from(">I", data, 16)
        tper, host = struct.unpack_from(">II", data, 20)
        size, = struct.unpack_from(">I", data, 52)
        assert total == 24 + 12 + size + (-size % 4)
        payload = data[56:56 + size]
        self.wait = self.delay
        if payload == bytes([p.END_SESSION]):
            self.session = None
            self.reply = payload
            return
        token, target, method, args, end, status = p.decode(payload)
        assert (token, end, status) == (("token", p.CALL), ("token", p.END_DATA), [0, 0, 0])
        target, method = (int.from_bytes(x, "big") for x in (target, method))
        if target == p.SESSION_MANAGER:
            assert (tper, host) == (0, 0) and self.session is None
            self.session = dict(host=args[0], sp=int.from_bytes(args[1], "big"), auth=set())
            if self.session["sp"] == p.LOCKING_SP and not self.active:
                self.session = None
                return self._answer([], 0x0C)
            self.reply = p.call(p.SESSION_MANAGER, p.SYNC_SESSION, [args[0], 4096])
            return
        assert (tper, host) == (4096, self.session["host"])
        self.log.append((target, method))
        if self.fail_on == (target, method):
            return self._answer([], 0x0F)
        self._answer(*self._method(target, method, args))

    def receive(self, com, length):
        if self.unplugged:
            raise TransportError("gone")
        if self.wait:
            self.wait -= 1
            return struct.pack(">IHHIII", 0, com, 0, 0, 0, 0).ljust(length, b"\0")
        reply, self.reply = p.pack(com, 4096, 1, 1, self.reply), b""
        return reply.ljust(length, b"\0")

    # --- the drive itself ---
    def _answer(self, result, status=0):
        self.reply = p.encode(result) + bytes([p.END_DATA]) + p.encode([status, 0, 0])

    def power_cycle(self):
        self.tries, self.session, self.mbr_done = 0, None, False
        self.cut, self.unplugged = None, False
        if 0 in self.range[9]:
            self.range[7] = self.range[8] = 1

    @property
    def readable(self):
        return not (self.range[5] and self.range[7]) and (not self.mbr_enabled or self.mbr_done)

    def _method(self, target, method, args):
        auth, sp = self.session["auth"], self.session["sp"]
        if method == p.AUTHENTICATE:
            who, given = int.from_bytes(args[0], "big"), args[1][1]
            if self.tries >= 5:
                return [], 0x12
            right = self.pins[who] == given and who in self.enabled \
                and (sp == p.ADMIN_SP) == (who in (p.SID, p.PSID))
            self.tries = 0 if right else self.tries + 1
            if right:
                auth.add(who)
            return [int(right)], 0
        if method == p.GET and target == p.PIN_MSID and sp == p.ADMIN_SP:
            return [[Named(3, self.msid)]], 0
        if method == p.ACTIVATE and target == p.LOCKING_SP and p.SID in auth and not self.active:
            self.active = True
            self.pins[p.ADMIN1] = self.pins[p.SID]
            return [], 0
        if method == p.REVERT and target == p.ADMIN_SP and p.PSID in auth:
            log, psid = self.log, self.pins[p.PSID]
            self.__init__()
            self.log, self.pins[p.PSID], self.data = log, psid, None
            return [], 0
        if method == p.SET:
            values = {k: v for k, v in args[0][1]}
            assert sp == (p.ADMIN_SP if target == p.PIN_SID else p.LOCKING_SP)
            assert all(len(v) <= 32 for k, v in values.items() if k == 3)
            if target == p.PIN_SID and p.SID in auth:
                self.pins[p.SID] = values[3]
            elif target in (p.PIN_ADMIN1, p.PIN_ADMIN2) and auth & {p.ADMIN1, p.ADMIN2}:
                self.pins[p.ADMIN1 if target == p.PIN_ADMIN1 else p.ADMIN2] = values[3]
            elif target == p.ADMIN2 and auth & {p.ADMIN1, p.ADMIN2}:
                (self.enabled.add if values[5] else self.enabled.discard)(p.ADMIN2)
            elif target == p.GLOBAL_RANGE and values.get(9, [0]) not in ([0], [0, 3]):
                return [], 0x0C  # the only values a drive must accept
            elif target == p.GLOBAL_RANGE and sp == p.LOCKING_SP and auth:
                self.range.update(values)
            elif target == p.MBR_CONTROL and auth & {p.ADMIN1, p.ADMIN2}:
                self.mbr_done = bool(values[2])
            else:
                return [], 1
            return [], 0
        return [], 1
