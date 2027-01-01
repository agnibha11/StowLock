"""Send TCG security commands to a drive, on Ubuntu through the SG_IO interface.

USB enclosures differ in which wrapping they accept, so a read-only discovery
request is tried with each until one gives a sensible answer.
"""
import ctypes
import os
import struct

if os.name != "nt":
    import fcntl

SG_IO = 0x2285
TO_DEVICE, FROM_DEVICE = -2, -3


class TransportError(Exception):
    pass


class _SgHeader(ctypes.Structure):
    _fields_ = [
        ("interface_id", ctypes.c_int), ("dxfer_direction", ctypes.c_int),
        ("cmd_len", ctypes.c_ubyte), ("mx_sb_len", ctypes.c_ubyte),
        ("iovec_count", ctypes.c_ushort), ("dxfer_len", ctypes.c_uint),
        ("dxferp", ctypes.c_void_p), ("cmdp", ctypes.c_void_p), ("sbp", ctypes.c_void_p),
        ("timeout", ctypes.c_uint), ("flags", ctypes.c_uint), ("pack_id", ctypes.c_int),
        ("usr_ptr", ctypes.c_void_p), ("status", ctypes.c_ubyte),
        ("masked_status", ctypes.c_ubyte), ("msg_status", ctypes.c_ubyte),
        ("sb_len_wr", ctypes.c_ubyte), ("host_status", ctypes.c_ushort),
        ("driver_status", ctypes.c_ushort), ("resid", ctypes.c_int),
        ("duration", ctypes.c_uint), ("info", ctypes.c_uint),
    ]


def command(mode, receive, protocol, com_id, length):
    """Build the command block for one transfer. length is a multiple of 512."""
    blocks = length // 512
    if mode in ("scsi-blocks", "scsi-bytes"):
        opcode = 0xA2 if receive else 0xB5
        flag, amount = (0x80, blocks) if mode == "scsi-blocks" else (0, length)
        return struct.pack(">BBHBBIBB", opcode, protocol, com_id, flag, 0, amount, 0, 0)
    transfer = 0x0E if receive else 0x06   # direction, count in blocks
    pio = (4 if receive else 5) << 1
    ata = 0x5C if receive else 0x5E        # TRUSTED RECEIVE / TRUSTED SEND
    low, high = com_id & 0xFF, com_id >> 8
    if mode == "ata16":
        return bytes([0x85, pio, transfer, 0, protocol, 0, blocks, 0, 0, 0, low, 0, high, 0, ata, 0])
    return bytes([0xA1, pio, transfer, protocol, blocks, 0, low, high, 0, ata, 0, 0])


class Transport:
    """Shared by both systems. raw(block, receive, data) sends one command and returns the data."""
    MODES = ("scsi-blocks", "scsi-bytes", "ata16", "ata12")
    mode = None

    def raw(self, block, receive, data):
        raise NotImplementedError

    def _transfer(self, mode, receive, protocol, com_id, data):
        return self.raw(command(mode, receive, protocol, com_id, len(data)), receive, data)

    def discover(self):
        """Raw Level 0 Discovery data, or None if no wrapping works. Read-only."""
        for mode in (self.mode,) if self.mode else self.MODES:
            try:
                data = self._transfer(mode, True, 1, 1, bytes(2048))
            except TransportError:
                continue
            length = struct.unpack_from(">I", data)[0]
            if 44 < length <= 2044:
                self.mode = mode
                return data
        return None

    def receive(self, com_id, length):
        return self._transfer(self.mode, True, 1, com_id, bytes(length))

    def send(self, com_id, data):
        self._transfer(self.mode, False, 1, com_id, data)


class SgTransport(Transport):
    def __init__(self, path):
        self.fd = os.open(path, os.O_RDWR | os.O_NONBLOCK | os.O_CLOEXEC)
        self.mode = None

    def close(self):
        os.close(self.fd)

    def raw(self, block, receive, data):
        buffer = ctypes.create_string_buffer(data, len(data))
        cdb = ctypes.create_string_buffer(block, len(block))
        sense = ctypes.create_string_buffer(64)
        header = _SgHeader(
            interface_id=ord("S"), dxfer_direction=FROM_DEVICE if receive else TO_DEVICE,
            cmd_len=len(block), mx_sb_len=64, dxfer_len=len(data),
            dxferp=ctypes.addressof(buffer), cmdp=ctypes.addressof(cdb),
            sbp=ctypes.addressof(sense), timeout=30_000)
        try:
            fcntl.ioctl(self.fd, SG_IO, header)
        except OSError as error:
            raise TransportError(f"the drive did not accept the command: {error.strerror}") from None
        if header.status or header.host_status or header.driver_status & 0x07:
            raise TransportError("the drive or its USB adapter rejected the security command")
        return buffer.raw
