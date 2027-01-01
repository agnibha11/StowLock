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
         "LegalCopyright": "Copyright (c) 2026 Agnibha Sarkar. GNU General Public License, version 3"}
print(f"""VSVersionInfo(ffi=FixedFileInfo(filevers={numbers}, prodvers={numbers}), kids=[
StringFileInfo([StringTable("040904B0", [{", ".join(f"StringStruct({k!r}, {v!r})" for k, v in about.items())}])]),
VarFileInfo([VarStruct("Translation", [1033, 1200])])])""")
PY
python -c "import zxcvbn" 2>/dev/null && export STOWLOCK_ZXCVBN=1
python -m PyInstaller --noconfirm --log-level WARN --distpath dist --workpath build packaging/windows/stowlock.spec
# The licences of the parts that are packed along, and where their source code is
rm -rf dist/licenses && mkdir -p dist/licenses
{
    echo "StowLock for Windows contains these programs and libraries, unchanged, as built by MSYS2."
    echo "Their source code is at the addresses below and at https://packages.msys2.org"
    echo
    { find dist/StowLock -name '*.dll' -printf '%f\n' | while read -r file; do
        pacman -Qqo "$MINGW_PREFIX/bin/$file" 2>/dev/null || true
    done; for name in python python-gobject python-cryptography adwaita-icon-theme; do
        echo "mingw-w64-ucrt-x86_64-$name"
    done; } | sort -u | while read -r package; do
        LC_ALL=C pacman -Qi "$package" | awk -F ' : ' '/^(Name|Version|URL|Licenses)/ { printf "%s%s", sep, $2; sep = " | " } END { print "" }'
        pacman -Qlq "$package" | grep -iE '/(licenses/.*[^/]|(licen[sc]e|copying)[^/]*)$' | while read -r text; do
            [ -f "$text" ] && mkdir -p "dist/licenses/${package#mingw-w64-ucrt-x86_64-}" && cp "$text" "dist/licenses/${package#mingw-w64-ucrt-x86_64-}/"
        done || true
    done
} > build/third-party.txt
mv build/third-party.txt dist/licenses/THIRD-PARTY.txt
cat dist/licenses/THIRD-PARTY.txt
du -sh dist/StowLock
iscc="/c/Program Files (x86)/Inno Setup 6/ISCC.exe"
[ -x "$iscc" ] && MSYS2_ARG_CONV_EXCL='*' "$iscc" /Qp "/DVersion=$version" packaging/windows/setup.iss
ls -la dist
