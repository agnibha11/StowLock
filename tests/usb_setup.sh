#!/bin/sh
# Get a disposable Ubuntu test machine ready for usb_check.py: install StowLock's package and a
# virtual USB port, and give this user the permission that a password prompt would give.
set -eu
sh packaging/build-deb.sh
sudo apt-get update -q
tools=${1:-}
modinfo -n vhci_hcd exfat || tools="$tools linux-modules-extra-$(uname -r)"
# shellcheck disable=SC2086
sudo apt-get install -qy --no-install-recommends ./dist/*.deb exfatprogs smartmontools python3-zxcvbn $tools
sudo modprobe -a vhci_hcd exfat
head -3 /sys/devices/platform/vhci_hcd.0/status

echo '{"action": "status", "device": "/dev/sdz"}' > /tmp/ask
if pkexec /usr/libexec/stowlock/security-helper < /tmp/ask; then
    echo "the helper ran without permission"; exit 1
fi

ours=io.github.agnibha11.stowlock.security
if [ -d /etc/polkit-1/localauthority ]; then  # Ubuntu 22.04 and older
    printf '[Test]\nIdentity=unix-user:%s\nAction=org.freedesktop.udisks2.*;%s\nResultAny=yes\nResultInactive=yes\nResultActive=yes\n' \
        "$USER" $ours | sudo tee /etc/polkit-1/localauthority/50-local.d/10-test.pkla
else
    echo "polkit.addRule(function(action, subject) { if (subject.user == '$USER' && (action.id.indexOf('org.freedesktop.udisks2.') == 0 || action.id == '$ours')) return polkit.Result.YES; });" |
        sudo tee /etc/polkit-1/rules.d/10-test.rules
fi
sudo systemctl restart polkit
sudo loginctl enable-linger "$USER"
sudo systemctl start udisks2
