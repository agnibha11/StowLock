"""What StowLock.exe does. People only ever start the window; StowLock starts the rest itself."""
import ctypes
import os
import subprocess
import sys

from .. import system


def own_openssl():
    """OpenSSL would read settings, and load code they name, from a folder that exists only on the
    computer that built it. Anyone could create that folder on this one."""
    own = os.path.dirname(os.path.abspath(sys.executable))
    os.environ.update(OPENSSL_CONF=os.path.join(own, "openssl.cnf"), OPENSSL_MODULES=own, OPENSSL_ENGINES=own)


def shield():
    """For the part with administrator rights: trust nothing that programs without them can change.

    Any program can set environment variables for its user, and Windows hands them to elevated
    programs too. Some name folders to load code from, for OpenSSL, .NET or PowerShell.
    """
    room = ctypes.create_unicode_buffer(300)
    ctypes.windll.kernel32.GetSystemWindowsDirectoryW(room, 300)
    root, drive = room.value, room.value[:2]
    own = os.path.dirname(os.path.abspath(sys.executable))
    kept = {"SystemRoot": root, "windir": root, "SystemDrive": drive, "ProgramData": drive + "\\ProgramData",
            "TEMP": root + "\\Temp", "TMP": root + "\\Temp", "ComSpec": root + "\\System32\\cmd.exe",
            "PATH": f"{root}\\System32;{root}", "PATHEXT": ".COM;.EXE",
            "PSModulePath": root + "\\System32\\WindowsPowerShell\\v1.0\\Modules"}
    for name in list(os.environ):
        if name.upper() not in {k.upper() for k in kept}:
            del os.environ[name]
    os.environ.update(kept)
    own_openssl()
    os.chdir(own)
    # Libraries come only from StowLock's own folder and from Windows, never from PATH.
    ctypes.windll.kernel32.SetDefaultDllDirectories(0x1000)


def main(arguments):
    if os.sep == "/" and os.environ.pop("MSYSTEM", None):
        # Started from Git Bash, where this Python writes paths with "/". Windows needs "\\" in long ones.
        return subprocess.call(system.command(*arguments))
    job = arguments[0] if arguments else ""
    if getattr(sys, "frozen", False):
        own_openssl()
    if job == "--security-helper" and len(arguments) == 2:
        shield()
        from . import elevate
        return elevate.serve(arguments[1])
    if job == "--background":
        from .. import daemon
        return daemon.main()
    if job == "--progress" and len(arguments) == 3:
        from ..gui import progress
        return progress.run(*arguments[1:])
    if job in ("--stop", "--remove"):  # used by the installer, so that files can be replaced or removed
        shield()
        from . import service
        if job == "--remove":
            try:
                service.switch(False)
            finally:
                service.quit_all(sys.executable)
        else:
            service.stop()
        return 0
    from ..gui import app
    return app.main(arrived=job == "--arrived")


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
