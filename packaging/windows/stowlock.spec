# Packs StowLock, Python and GTK into one folder. Run by build.sh.
import os

top = os.path.abspath(os.path.join(SPECPATH, "..", ".."))
gui = os.path.join(top, "src", "stowlock", "gui")
data = [(os.path.join(gui, name), "stowlock/gui") for name in ("logo.png", "logo-line.png", "logo-tile.png")]
data += [(os.path.join(top, "data", "icons", f"{size}.png"), f"share/icons/hicolor/{size}x{size}/apps")
         for size in (48, 64, 128, 256)]
client = os.environ.get("STOWLOCK_GOOGLE_CLIENT")
if client:
    data.append((client, "stowlock"))
found = Analysis(
    [os.path.join(SPECPATH, "StowLock.py")], pathex=[os.path.join(top, "src")], datas=data,
    hiddenimports=["zxcvbn"] if os.environ.get("STOWLOCK_ZXCVBN") else [],
    excludes=["tkinter", "test", "unittest", "pydoc", "numpy", "PIL", "setuptools", "pytest"],
    hooksconfig={"gi": {"icons": ["Adwaita"], "themes": [], "languages": [],
                        "module-versions": {"Gtk": "4.0", "Gdk": "4.0", "Adw": "1"}}})
# hicolor wants its icons by program name
found.datas = [(name.replace(f"apps{os.sep}{size}.png", f"apps{os.sep}stowlock.png"), path, kind)
               for name, path, kind in found.datas
               for size in [os.path.basename(name)[:-4]]]
exe = EXE(PYZ(found.pure), found.scripts, exclude_binaries=True, name="StowLock", console=False, upx=False,
          icon=os.path.join(top, "data", "icons", "stowlock.ico"), version=os.environ["STOWLOCK_VERSION_FILE"])
COLLECT(exe, found.binaries, found.datas, name="StowLock", upx=False)
