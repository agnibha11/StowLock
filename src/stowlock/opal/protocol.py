# Derived from Seagate's TCGstorageAPI (pysed/TcgDrive.cpp, pysed/Tcg.h and
# TCGstorageAPI/pysedSupport.py), https://github.com/Seagate/TCGstorageAPI
# Copyright (c) 2020 Seagate Technology LLC and/or its Affiliates
# Licensed under the Apache License, Version 2.0; see
# LICENSES/Apache-2.0-TCGstorageAPI.md.
# Changes: rewritten from C++ to Python, Opal 2 only, no TLS or Enterprise
# support, bounds checks on everything the drive returns.
"""TCG Storage packets: encoding, decoding and Level 0 Discovery."""
import struct

START_LIST, END_LIST, START_NAME, END_NAME = 0xF0, 0xF1, 0xF2, 0xF3
CALL, END_DATA, END_SESSION, EMPTY = 0xF8, 0xF9, 0xFA, 0xFF

SESSION_MANAGER = 0xFF
THIS_SP = 0x1
ADMIN_SP = 0x0000020500000001
LOCKING_SP = 0x0000020500000002
ANYBODY = 0x0000000900000001
SID = 0x0000000900000006
ADMIN1 = 0x0000000900010001
ADMIN2 = 0x0000000900010002
USER1 = 0x0000000900030001
PSID = 0x000000090001FF01
PIN_SID = 0x0000000B00000001
PIN_MSID = 0x0000000B00008402
PIN_ADMIN1 = 0x0000000B00010001
PIN_ADMIN2 = 0x0000000B00010002
PIN_USER1 = 0x0000000B00030001
GLOBAL_RANGE = 0x0000080200000001
MBR_CONTROL = 0x0000080300000001

START_SESSION, SYNC_SESSION, CLOSE_SESSION = 0xFF02, 0xFF03, 0xFF06
GET = 0x0000000600000016
SET = 0x0000000600000017
AUTHENTICATE = 0x000000060000001C
REVERT = 0x0000000600000202
ACTIVATE = 0x0000000600000203

STATUS = {
    0x01: "not authorized", 0x03: "the drive is busy", 0x04: "security on the drive has failed",
    0x05: "security is disabled on the drive", 0x06: "security on the drive is frozen",
    0x07: "the drive has no free session", 0x0C: "the drive rejected a parameter",
    0x0F: "the drive reported a malfunction", 0x11: "the drive's answer was too long",
    0x12: "too many wrong passwords. Unplug the drive, wait ten seconds and plug it in again",
    0x3F: "the drive refused the request",
}


class ProtocolError(Exception):
    pass


class Uid(int):
    """An 8-byte object identifier, encoded as bytes rather than as a number."""


class Named(tuple):
    """A name/value pair."""
    def __new__(cls, name, value):
        return super().__new__(cls, (name, value))


def encode(value):
    if isinstance(value, Named):
        return bytes([START_NAME]) + encode(value[0]) + encode(value[1]) + bytes([END_NAME])
    if isinstance(value, (list, tuple)):
        return bytes([START_LIST]) + b"".join(map(encode, value)) + bytes([END_LIST])
    if isinstance(value, Uid):
        return b"\xa8" + struct.pack(">Q", value)
    if isinstance(value, int):
        if value < 0:
            raise ValueError("negative number")
        if value < 64:
            return bytes([value])
        size = next(s for s in (1, 2, 4, 8) if value < 1 << (8 * s))
        return bytes([0x80 | size]) + value.to_bytes(size, "big")
    if isinstance(value, bytes):
        if len(value) < 16:
            return bytes([0xA0 | len(value)]) + value
        if len(value) < 2048:
            return struct.pack(">H", 0xD000 | len(value)) + value
    raise TypeError(f"cannot encode {type(value).__name__}")


def call(invoking, method, args):
    return (bytes([CALL]) + encode(Uid(invoking)) + encode(Uid(method)) + encode(list(args))
            + bytes([END_DATA]) + encode([0, 0, 0]))


def _tokens(data):
    at = 0

    def take(count):
        nonlocal at
        if at + count > len(data):
            raise ProtocolError("the drive sent a cut-off answer")
        piece = data[at:at + count]
        at += count
        return piece

    while at < len(data):
        head = take(1)[0]
        if head < 0x40:
            yield "value", head
        elif head < 0x80:
            yield "value", (head & 0x3F) - 64 if head & 0x40 and head & 0x20 else head & 0x3F
        elif head < 0xC0:
            raw = take(head & 0x0F)
            yield "value", raw if head & 0x20 else int.from_bytes(raw, "big", signed=bool(head & 0x10))
        elif head < 0xE0:
            raw = take((head & 0x07) << 8 | take(1)[0])
            yield "value", raw if head & 0x10 else int.from_bytes(raw, "big", signed=bool(head & 0x08))
        elif head < 0xE4:
            raw = take(int.from_bytes(take(3), "big"))
            yield "value", raw if head & 0x02 else int.from_bytes(raw, "big", signed=bool(head & 0x01))
        elif head != EMPTY:
            yield "token", head


def decode(data):
    """Decode a token stream into ints, bytes, lists, Named pairs and control tokens."""
    stream = list(_tokens(data))
    at = 0

    def item(depth):
        nonlocal at
        if depth > 32:
            raise ProtocolError("the drive's answer is nested too deeply")
        if at >= len(stream):
            raise ProtocolError("the drive sent an incomplete answer")
        kind, value = stream[at]
        at += 1
        if kind == "value":
            return value
        if value == START_LIST:
            result = []
            while at < len(stream) and stream[at] != ("token", END_LIST):
                result.append(item(depth + 1))
            at += 1
            if at > len(stream):
                raise ProtocolError("the drive sent an unfinished list")
            return result
        if value == START_NAME:
            name, content = item(depth + 1), item(depth + 1)
            if at >= len(stream) or stream[at] != ("token", END_NAME):
                raise ProtocolError("the drive sent an unfinished name")
            at += 1
            return Named(name, content)
        return ("token", value)

    result = []
    while at < len(stream):
        result.append(item(0))
    return result


def pack(com_id, tper, host, sequence, payload):
    padding = -len(payload) % 4
    sub = struct.pack(">6xHI", 0, len(payload)) + payload + bytes(padding)
    packet = struct.pack(">IIIHHII", tper, host, sequence, 0, 0, 0, len(sub)) + sub
    whole = struct.pack(">IHHIII", 0, com_id, 0, 0, 0, len(packet)) + packet
    return whole + bytes(-len(whole) % 512)


def unpack(data, com_id):
    """Returns (payload, outstanding bytes)."""
    if len(data) < 20:
        raise ProtocolError("the drive sent a cut-off packet")
    _, got, _, outstanding, _, length = struct.unpack_from(">IHHIII", data)
    if got != com_id:
        raise ProtocolError("the drive answered on a different channel")
    if length > len(data) - 20:
        raise ProtocolError("the drive's answer does not fit the buffer")
    payload, at, end = b"", 20, 20 + length
    while at + 24 <= end:
        size, = struct.unpack_from(">I", data, at + 20)
        at += 24
        stop = at + size
        if stop > end:
            raise ProtocolError("the drive sent a damaged packet")
        while at + 12 <= stop:
            kind, count = struct.unpack_from(">HI", data, at + 6)
            at += 12
            if at + count > stop:
                raise ProtocolError("the drive sent a damaged packet")
            if kind == 0:
                payload += data[at:at + count]
            at += count + (-count % 4)
        at = stop
    return payload, outstanding


def parse_discovery(data):
    """Level 0 Discovery. Works on a locked drive and needs no password."""
    info = dict(opal2=False, com_id=None, locking_supported=False, locking_enabled=False,
                locked=False, mbr_enabled=False, mbr_done=False, encrypts=False,
                single_user=False, features=[])
    if len(data) < 48:
        return info
    end = min(len(data), struct.unpack_from(">I", data)[0] + 4)
    at = 48
    while at + 4 <= end:
        code, _, size = struct.unpack_from(">HBB", data, at)
        body = data[at + 4:at + 4 + size]
        if code == 0 or len(body) < size:
            break
        info["features"].append(code)
        if code == 0x0002 and body:
            flags = body[0]
            info.update(locking_supported=bool(flags & 1), locking_enabled=bool(flags & 2),
                        locked=bool(flags & 4), encrypts=bool(flags & 8),
                        mbr_enabled=bool(flags & 16), mbr_done=bool(flags & 32))
        elif code == 0x0201 and size >= 5:
            info["single_user"] = bool(body[4] & 1)
        elif code == 0x0203 and size >= 4:
            info.update(opal2=True, com_id=struct.unpack_from(">H", body)[0])
        at += 4 + size
    return info
