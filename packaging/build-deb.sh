#!/bin/sh
# Build dist/stowlock_VERSION_all.deb. One package works on every supported release.
set -eu
cd "$(dirname "$0")/.."
version=$(sed -n 's/^__version__ = "\(.*\)"/\1/p' src/stowlock/__init__.py)
root=$(mktemp -d)
trap 'rm -rf "$root"' EXIT
chmod 755 "$root"
lib=$root/usr/lib/python3/dist-packages
share=$root/usr/share
mkdir -p "$lib" "$root/DEBIAN" dist
cp -r src/stowlock "$lib/"
rm -rf "$lib/stowlock/windows"  # only used on Windows
# A release may carry the Google client, which is kept outside the source:
# STOWLOCK_GOOGLE_CLIENT=/path/to/google-client.json sh packaging/build-deb.sh
if [ -n "${STOWLOCK_GOOGLE_CLIENT:-}" ]; then
    install -m644 "$STOWLOCK_GOOGLE_CLIENT" "$lib/stowlock/google-client.json"
fi
find "$lib" -name __pycache__ -prune -exec rm -rf {} +
install -Dm755 packaging/stowlock "$root/usr/bin/stowlock"
install -Dm755 packaging/security-helper "$root/usr/libexec/stowlock/security-helper"
install -Dm644 data/stowlock.service "$root/usr/lib/systemd/user/stowlock.service"
install -Dm644 data/io.github.agnibha11.stowlock.policy "$share/polkit-1/actions/io.github.agnibha11.stowlock.policy"
install -Dm644 data/io.github.agnibha11.StowLock.desktop "$share/applications/io.github.agnibha11.StowLock.desktop"
for size in 48 64 128 256 512; do
    install -Dm644 "data/icons/$size.png" "$share/icons/hicolor/${size}x$size/apps/stowlock.png"
done
for file in LICENSE NOTICE LICENSES/Apache-2.0-TCGstorageAPI.md README.md; do
    install -Dm644 "$file" "$share/doc/stowlock/$(basename "$file")"
done
cp "$share/doc/stowlock/LICENSE" "$share/doc/stowlock/copyright"
find "$lib" -type f -exec chmod 644 {} +
find "$root" -type d -exec chmod 755 {} +
cat > "$root/DEBIAN/control" <<CONTROL
Package: stowlock
Version: $version
Architecture: all
Maintainer: StowLock contributors <noreply@github.com>
Section: utils
Priority: optional
Homepage: https://github.com/agnibha11/StowLock
Depends: python3 (>= 3.8), udisks2, util-linux, pkexec | policykit-1
Recommends: python3-gi, gir1.2-gtk-4.0, gir1.2-adw-1, python3-zxcvbn, libnotify-bin, smartmontools, python3-cryptography, exfatprogs | exfat-utils
Description: Backup, sync and password security for external drives
 Scheduled backups with versions, a Mirror folder, two-way sync, import from
 cards, and passwords for TCG Opal self-encrypting USB drives, from a window
 or the terminal.
CONTROL
cat > "$root/DEBIAN/postinst" <<'POST'
#!/bin/sh
set -e
if [ "$1" = configure ] && command -v py3compile >/dev/null; then py3compile -p stowlock || true; fi
POST
cat > "$root/DEBIAN/prerm" <<'PRE'
#!/bin/sh
set -e
find /usr/lib/python3/dist-packages/stowlock -name __pycache__ -prune -exec rm -rf {} + || true
PRE
chmod 755 "$root/DEBIAN/postinst" "$root/DEBIAN/prerm"
# gzip, because dpkg on Ubuntu 20.04 cannot always read newer compression
dpkg-deb --root-owner-group -Zgzip --build "$root" "dist/stowlock_${version}_all.deb"
