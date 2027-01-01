"""What StowLock.exe does. People only ever start the window; StowLock starts the rest itself."""
import os
import subprocess
import sys

from .. import system


def main(arguments):
    if os.sep == "/" and os.environ.pop("MSYSTEM", None):
        # Started from Git Bash, where this Python writes paths with "/". Windows needs "\\" in long ones.
        return subprocess.call(system.command(*arguments))
    job = arguments[0] if arguments else ""
    if job == "--security-helper" and len(arguments) == 2:
        from . import elevate
        return elevate.serve(arguments[1])
    if job == "--background":
        from .. import daemon
        return daemon.main()
    if job == "--progress" and len(arguments) == 3:
        from ..gui import progress
        return progress.run(*arguments[1:])
    if job in ("--stop", "--remove"):  # used by the installer, so that files can be replaced or removed
        from . import service
        if job == "--remove":
            service.switch(False)
        else:
            service.stop()
        return 0
    from ..gui import app
    return app.main(arrived=job == "--arrived")


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
