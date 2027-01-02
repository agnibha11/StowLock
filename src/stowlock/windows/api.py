"""The Windows functions StowLock calls, with their exact types."""
import ctypes
import os
import struct
from ctypes import wintypes as w

READ, WRITE, OVERLAPPED = 0x80000000, 0x40000000, 0x40000000
INVALID = ctypes.c_void_p(-1).value
TEXT, WORD, LONG, HANDLE, POINTER = w.LPCWSTR, w.WORD, w.DWORD, w.HANDLE, ctypes.c_void_p


class Guid(ctypes.Structure):
    _fields_ = [("data", ctypes.c_ubyte * 16)]

    @classmethod
    def of(cls, text):
        import uuid
        return cls.from_buffer_copy(uuid.UUID(text).bytes_le)


class Overlapped(ctypes.Structure):
    _fields_ = [("internal", POINTER), ("internal_high", POINTER), ("offset", LONG), ("offset_high", LONG),
                ("event", HANDLE)]


def _library(name, functions):
    library = ctypes.WinDLL(name, use_last_error=True)
    for function, (result, *arguments) in functions.items():
        found = getattr(library, function)
        found.restype, found.argtypes = result, arguments
    return library


if os.name == "nt":
    kernel32 = _library("kernel32", {
        "CreateFileW": (HANDLE, TEXT, LONG, LONG, POINTER, LONG, LONG, HANDLE),
        "CloseHandle": (w.BOOL, HANDLE),
        "DeviceIoControl": (w.BOOL, HANDLE, LONG, POINTER, LONG, POINTER, LONG, POINTER, POINTER),
        "SetErrorMode": (w.UINT, w.UINT),
        "GetSystemWindowsDirectoryW": (w.UINT, w.LPWSTR, w.UINT),
        "GetFileAttributesW": (LONG, TEXT),
        "SetFileAttributesW": (w.BOOL, TEXT, LONG),
        "FindFirstVolumeW": (HANDLE, w.LPWSTR, LONG),
        "FindNextVolumeW": (w.BOOL, HANDLE, w.LPWSTR, LONG),
        "FindVolumeClose": (w.BOOL, HANDLE),
        "GetVolumePathNameW": (w.BOOL, TEXT, w.LPWSTR, LONG),
        "GetVolumePathNamesForVolumeNameW": (w.BOOL, TEXT, POINTER, LONG, POINTER),
        "GetVolumeInformationW": (w.BOOL, TEXT, w.LPWSTR, LONG, POINTER, POINTER, POINTER, w.LPWSTR, LONG),
        "GetDiskFreeSpaceExW": (w.BOOL, TEXT, POINTER, POINTER, POINTER),
        "CreateEventW": (HANDLE, POINTER, w.BOOL, w.BOOL, TEXT),
        "OpenEventW": (HANDLE, LONG, w.BOOL, TEXT),
        "SetEvent": (w.BOOL, HANDLE),
        "ResetEvent": (w.BOOL, HANDLE),
        "WaitForSingleObject": (LONG, HANDLE, LONG),
        "WaitForMultipleObjects": (LONG, LONG, POINTER, w.BOOL, LONG),
        "GetOverlappedResult": (w.BOOL, HANDLE, POINTER, POINTER, w.BOOL),
        "CancelIoEx": (w.BOOL, HANDLE, POINTER),
        "ReadDirectoryChangesW": (w.BOOL, HANDLE, POINTER, LONG, w.BOOL, LONG, POINTER, POINTER, POINTER),
        "SetThreadExecutionState": (LONG, LONG),
        "GetSystemPowerStatus": (w.BOOL, POINTER),
        "GetCurrentProcess": (HANDLE,),
        "GetCurrentThreadId": (LONG,),
        "K32EnumProcesses": (w.BOOL, POINTER, LONG, POINTER),
        "OpenProcess": (HANDLE, LONG, w.BOOL, LONG),
        "QueryFullProcessImageNameW": (w.BOOL, HANDLE, LONG, w.LPWSTR, POINTER),
        "SetPriorityClass": (w.BOOL, HANDLE, LONG),
        "CreateNamedPipeW": (HANDLE, TEXT, LONG, LONG, LONG, LONG, LONG, LONG, POINTER),
        "ConnectNamedPipe": (w.BOOL, HANDLE, POINTER),
        "GetNamedPipeClientProcessId": (w.BOOL, HANDLE, POINTER),
        "SetNamedPipeHandleState": (w.BOOL, HANDLE, POINTER, POINTER, POINTER),
        "GetProcessId": (LONG, HANDLE),
        "ReadFile": (w.BOOL, HANDLE, POINTER, LONG, POINTER, POINTER),
        "WriteFile": (w.BOOL, HANDLE, POINTER, LONG, POINTER, POINTER),
        "FlushFileBuffers": (w.BOOL, HANDLE),
        "GetFileInformationByHandleEx": (w.BOOL, HANDLE, ctypes.c_int, POINTER, LONG),
        "SetFileInformationByHandle": (w.BOOL, HANDLE, ctypes.c_int, POINTER, LONG),
        "GetFinalPathNameByHandleW": (LONG, HANDLE, w.LPWSTR, LONG, LONG),
        "SetFileTime": (w.BOOL, HANDLE, POINTER, POINTER, POINTER),
        "LocalFree": (POINTER, POINTER),
        "GetModuleHandleW": (HANDLE, TEXT),
    })
    cfgmgr32 = _library("cfgmgr32", {
        "CM_Get_Device_Interface_List_SizeW": (LONG, POINTER, POINTER, TEXT, LONG),
        "CM_Get_Device_Interface_ListW": (LONG, POINTER, TEXT, POINTER, LONG, LONG),
        "CM_Get_Device_Interface_PropertyW": (LONG, TEXT, POINTER, POINTER, POINTER, POINTER, LONG),
        "CM_Locate_DevNodeW": (LONG, POINTER, TEXT, LONG),
        "CM_Get_Parent": (LONG, POINTER, LONG, LONG),
        "CM_Request_Device_EjectW": (LONG, LONG, POINTER, w.LPWSTR, LONG, LONG),
        "CM_Register_Notification": (LONG, POINTER, POINTER, POINTER, POINTER),
        "CM_Unregister_Notification": (LONG, HANDLE),
    })
    ntdll = _library("ntdll", {"NtFlushBuffersFileEx": (w.LONG, HANDLE, LONG, POINTER, LONG, POINTER)})
    # Without this, Windows itself shows a message about every empty card reader.
    kernel32.SetErrorMode(0x8001)


def file_system(path):
    """The kind of drive that a path is on, such as NTFS, exFAT or FAT32. "" when Windows does not tell."""
    root, kind = ctypes.create_unicode_buffer(32768), ctypes.create_unicode_buffer(261)
    if not kernel32.GetVolumePathNameW(path, root, len(root)) or \
            not kernel32.GetVolumeInformationW(root.value, None, 0, None, None, None, kind, 261):
        return ""
    return kind.value


def hide(path):
    """Mark a file as hidden. Nothing is said about a drive that cannot keep that."""
    now = kernel32.GetFileAttributesW(path)
    if now != 0xFFFFFFFF and not now & (0x2 | 0x400):  # not through a link
        kernel32.SetFileAttributesW(path, now | 0x2)


def changes(folder):
    """{name: when it was last touched in any way, also by a program that set its old date again}."""
    found, room, way = {}, ctypes.create_string_buffer(1 << 16), 15  # from the start, and then 14: go on
    with Device(folder, 1, 0x02000000, share=7) as open_:
        while kernel32.GetFileInformationByHandleEx(open_.handle, way, room, len(room)):
            way, at, step = 14, 0, 1
            while step:
                step, touched, size = struct.unpack_from("<I28xQ20xI", room, at)
                found[room.raw[at + 68:at + 68 + size].decode("utf-16-le", "surrogatepass")] = touched
                at += step
        if ctypes.get_last_error() != 18:  # there are no more files
            raise error()
    return found


def set_date(path, changed):
    """Like os.utime, which would hold up the whole program, and its window, until a slow drive has answered."""
    ticks = ctypes.c_longlong(changed // 100 + 116444736000000000)  # counted from the year 1601
    with Device(path, 0x100, share=7) as file:
        if not kernel32.SetFileTime(file.handle, None, ctypes.byref(ticks), ctypes.byref(ticks)):
            raise error()


def _name_of(handle, form=0x2 | 0x8):  # as Windows itself writes it
    """Where an open file or folder really is. "" when Windows does not tell, as for some virtual drives."""
    room = ctypes.create_unicode_buffer(32768)
    size = kernel32.GetFinalPathNameByHandleW(handle, room, len(room), form)
    return room.value if 0 < size < len(room) else ""


def leads_to(path):
    """Where a link to a folder, or a folder in which a drive is mounted, leads to. The answer has neither in it."""
    with Device(path, 0x80, 0x02000000, share=7) as folder:
        return _name_of(folder.handle, 1) or os.path.realpath(path)  # by the drive's own name, which has no letter


def in_place(handle, path):
    """Whether an open file or folder is in the folder that its path says, and not where a link there leads to."""
    with Device(os.path.dirname(path), 0x80, 0x02200000, share=7) as folder:  # the folder or the link itself
        inside, where = _name_of(folder.handle), _name_of(handle)
    return not inside or not where or where.rpartition("\\")[0].casefold() == inside.rstrip("\\").casefold()


def is_below(handle, root, parts):
    """Whether an open folder is the one that root and parts name, with no link on the way down from root."""
    with Device(root, 0x80, 0x02000000, share=7) as folder:
        top, where = _name_of(folder.handle), _name_of(handle)
    return not top or not where or where.casefold() == "\\".join([top.rstrip("\\"), *parts]).casefold()


def rename(old, new):
    """os.rename(), or False when the file is not in the folder that its path says."""
    name = new.encode("utf-16-le", "surrogatepass")
    with Device(old, 0x10000, 0x02200000, share=3) as file:  # the right to rename it, or the link itself
        if not in_place(file.handle, old):
            return False
        data = struct.pack("=I4xQI", 0, 0, len(name)) + name + b"\0\0"
        if not kernel32.SetFileInformationByHandle(file.handle, 3, data, len(data)):
            raise error()
    return True


def delete(path):
    """os.unlink() and os.rmdir(), or False when the file is not in the folder that its path says."""
    with Device(path, 0x10000, 0x02200000, share=7) as file:
        if not in_place(file.handle, path):
            return False
        # Its name goes at once even if a program reads it. Drives without that only know the second way.
        if not kernel32.SetFileInformationByHandle(file.handle, 21, struct.pack("=I", 1 | 2), 4) and (
                ctypes.get_last_error() not in (1, 50, 87) or
                not kernel32.SetFileInformationByHandle(file.handle, 4, b"\1", 1)):
            raise error()
    return True


def write_out(number):
    """Hand an open file to its drive, which may still keep it in its own memory. False if Windows cannot do that."""
    import msvcrt
    answer = (ctypes.c_size_t * 2)()
    return ntdll.NtFlushBuffersFileEx(msvcrt.get_osfhandle(number), 2, None, 0, answer) == 0  # 2: no wait for that memory


def save_names(path):
    """Have every name on the drive of this path written out. False if Windows cannot do that.

    Only flushing the drive's top folder does this without administrator rights. A flush of the folder itself
    and a rename that "writes through" both come back with the name still only in memory.
    """
    root = ctypes.create_unicode_buffer(32768)
    if not kernel32.GetVolumePathNameW(path, root, len(root)):
        return False
    try:
        with Device(root.value, 4, 0x02000000, share=7) as top:  # the right to add folders, which everyone has
            return bool(kernel32.FlushFileBuffers(top.handle))
    except OSError:
        return False


def file_error():
    """Windows' own number for the last failed read or write of a file, for which Python only has a rough one."""
    number = ctypes.CDLL("ucrtbase").__getattr__("__doserrno")
    number.restype, number.argtypes = ctypes.POINTER(ctypes.c_ulong), ()
    return number()[0]


def error():
    return ctypes.WinError(ctypes.get_last_error())


class Device:
    """An open drive, volume or folder."""

    def __init__(self, path, access=0, flags=0, share=3):
        self.handle = kernel32.CreateFileW(path, access, share, None, 3, flags, None)
        if self.handle == INVALID:
            self.handle = None
            raise error()

    def control(self, code, data=b"", room=0):
        given = ctypes.create_string_buffer(data, len(data)) if data else None
        answer = ctypes.create_string_buffer(room) if room else None
        size = LONG()
        if not kernel32.DeviceIoControl(self.handle, code, given, len(data), answer, room,
                                        ctypes.byref(size), None):
            raise error()
        return answer.raw[:size.value] if room else b""

    def close(self):
        if self.handle is not None:
            kernel32.CloseHandle(self.handle)
            self.handle = None

    def __enter__(self):
        return self

    def __exit__(self, *_):
        self.close()
