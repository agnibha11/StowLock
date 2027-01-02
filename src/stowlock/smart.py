"""Ask a drive about its health directly, where there is no smartctl or nothing it could go through. Only reads."""
import struct

from .opal.transport import TransportError

VALUES, LIMITS = 0xD0, 0xD1


def _commands(feature):
    """SMART READ, in the two wrappings that USB cases understand."""
    yield bytes([0x85, 4 << 1, 0x0E, 0, feature, 0, 1, 0, 0, 0, 0x4F, 0, 0xC2, 0, 0xB0, 0])
    yield bytes([0xA1, 4 << 1, 0x0E, feature, 1, 0, 0x4F, 0xC2, 0, 0xB0, 0, 0])


def _ask(transport, feature):
    for command in _commands(feature):
        try:
            data = transport.raw(command, True, bytes(512))
        except TransportError:
            continue
        if any(data) and not sum(data) & 0xFF:  # the block carries its own checksum
            return data
    return None


def parse(values, limits):
    """The same form as smartctl's JSON, for health.assess()."""
    lowest = {limits[at]: limits[at + 1] for at in range(2, 362, 12)} if limits else {}
    table, passed, found = [], True if limits else None, {}
    for at in range(2, 362, 12):
        number, flags, value = struct.unpack_from("<BHB", values, at)
        if not number:
            continue
        raw = int.from_bytes(values[at + 5:at + 11], "little")
        table.append({"id": number, "raw": {"value": raw & (0xFFFF if number == 5 else 0xFFFFFFFF)}})
        if flags & 1 and 0 < value <= lowest.get(number, 0):
            passed = False
        if number == 9:
            found["power_on_time"] = {"hours": raw & 0xFFFFFF}
        if number == 194:
            found["temperature"] = {"current": raw & 0xFF}
    return {**found, "smart_status": {"passed": passed}, "ata_smart_attributes": {"table": table}}


def read(transport):
    values = _ask(transport, VALUES)
    return parse(values, _ask(transport, LIMITS)) if values else {}
