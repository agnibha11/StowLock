#!/bin/sh
# Build dist/StowLock-VERSION-setup.exe in an MSYS2 UCRT64 shell with GTK 4, libadwaita,
# PyGObject and PyInstaller. The installer step needs Inno Setup 6.
set -eu
cd "$(dirname "$0")/../.."
version=$(sed -n 's/^__version__ = "\(.*\)"/\1/p' src/stowlock/__init__.py)
mkdir -p dist build
export STOWLOCK_VERSION_FILE="$PWD/build/version.txt"
python - "$version" > build/version.txt <<'PY'
import sys
numbers = tuple(map(int, sys.argv[1].split("."))) + (0,)
about = {"CompanyName": "Agnibha Sarkar", "FileDescription": "StowLock", "ProductName": "StowLock",
         "FileVersion": sys.argv[1], "ProductVersion": sys.argv[1], "OriginalFilename": "StowLock.exe",
         "LegalCopyright": "MIT License"}
print(f"""VSVersionInfo(ffi=FixedFileInfo(filevers={numbers}, prodvers={numbers}), kids=[
StringFileInfo([StringTable("040904B0", [{", ".join(f"StringStruct({k!r}, {v!r})" for k, v in about.items())}])]),
VarFileInfo([VarStruct("Translation", [1033, 1200])])])""")
PY
python -c "import zxcvbn" 2>/dev/null && export STOWLOCK_ZXCVBN=1
python -m PyInstaller --noconfirm --log-level WARN --distpath dist --workpath build packaging/windows/stowlock.spec
# The licences of the parts that are packed along
rm -rf dist/licenses && mkdir -p dist/licenses
find dist/StowLock -name '*.dll' -printf '%f\n' | while read -r file; do
    pacman -Qqo "$MINGW_PREFIX/bin/$file" 2>/dev/null || true
done | sort -u | while read -r package; do
    short=${package#mingw-w64-ucrt-x86_64-}
    [ -d "$MINGW_PREFIX/share/licenses/$short" ] && cp -r "$MINGW_PREFIX/share/licenses/$short" dist/licenses/ || echo "no licence text: $short"
done
du -sh dist/StowLock
iscc="/c/Program Files (x86)/Inno Setup 6/ISCC.exe"
[ -x "$iscc" ] && MSYS2_ARG_CONV_EXCL='*' "$iscc" /Qp "/DVersion=$version" packaging/windows/setup.iss
ls -la dist
