"""Send SCSI commands to a drive through Windows. Needs administrator rights."""
import ctypes
from ctypes import wintypes as w

from ..opal.transport import Transport, TransportError
from . import api

PASS_THROUGH_DIRECT = 0x4D014


class _Request(ctypes.Structure):
    """SCSI_PASS_THROUGH_DIRECT, followed by room for the drive's reason when it refuses."""
    _fields_ = [
        ("length", w.USHORT), ("status", ctypes.c_ubyte), ("path", ctypes.c_ubyte), ("target", ctypes.c_ubyte),
        ("unit", ctypes.c_ubyte), ("command_length", ctypes.c_ubyte), ("sense_length", ctypes.c_ubyte),
        ("direction", ctypes.c_ubyte), ("size", w.ULONG), ("timeout", w.ULONG), ("data", ctypes.c_void_p),
        ("sense_offset", w.ULONG), ("command", ctypes.c_ubyte * 16), ("sense", ctypes.c_ubyte * 32)]


class WindowsTransport(Transport):
    def __init__(self, path):
        self.device, self.mode = api.Device(path, api.READ | api.WRITE), None

    def close(self):
        self.device.close()

    def raw(self, block, receive, data):
        # Some USB adapters want the data to start at a round address.
        room = ctypes.create_string_buffer(len(data) + 4096)
        start = -ctypes.addressof(room) % 4096
        ctypes.memmove(ctypes.addressof(room) + start, data, len(data))
        request = _Request(length=_Request.sense.offset, command_length=len(block), sense_length=32,
                           direction=1 if receive else 0, size=len(data), timeout=30,
                           data=ctypes.addressof(room) + start, sense_offset=_Request.sense.offset)
        request.command[:len(block)] = block
        size = w.DWORD()
        if not api.kernel32.DeviceIoControl(self.device.handle, PASS_THROUGH_DIRECT, ctypes.byref(request),
                                            ctypes.sizeof(request), ctypes.byref(request), ctypes.sizeof(request),
                                            ctypes.byref(size), None):
            raise TransportError(f"the drive did not accept the command: {api.error().strerror}")
        if request.status:
            raise TransportError("the drive or its USB adapter rejected the security command")
        return room.raw[start:start + len(data)]
