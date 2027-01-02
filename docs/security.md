---
title: StowLock security
---

# Security

This page describes how StowLock protects your drive and your computer, and the limits of that protection.

## Passwords

- StowLock never stores your password or recovery code on your computer and never sends them in plain text. The
  drive receives a key derived with scrypt, a function designed to resist guessing, and an ID built into the
  drive. The same password produces a different key on every drive.
- The optional Google recovery saves a copy of the recovery code, encrypted with the PSID, in your own Google account.
- The drive itself checks the key, encrypts the files and accepts only a few attempts before it must
  be reconnected.
- If a change is interrupted, for example when the cable is disconnected, the drive still opens with the old or
  the new password. Automated tests interrupt this process at every step.
- No other program can use the drive while its password is being changed.
- Weak passwords are refused in the window and in the terminal, including when you change the password or use
  your recovery code.

## Administrator rights

- The window, backups and sync run without them. Only one small helper program uses them, for password commands,
  drive health checks and preparing a drive after a reset. The system asks for permission each time.
- The helper checks every request again, works only on external USB drives, and ignores settings and
  libraries that other programs could have tampered with.
- To read the health of a Seagate drive on Ubuntu, the helper takes over the drive from the system for a few seconds.
  It does so only after all files on the drive are closed, sends only questions that read, and always returns the
  drive, even if it is interrupted.
- On Windows, the request goes through a private channel that only the helper can open.

## Files on a drive

StowLock treats everything on a drive as untrusted, as someone else may have changed it. Backups, sync and
restore never follow links that lead out of their own folders, even if a folder is replaced by a link while it is
being copied. This also applies to StowLock's own folders on the drive. The notes about renamed folders and the
checksums are treated in the same way: a forged note cannot rename or read anything outside the backup. A damaged or forged backup list is
set aside, and the next backup continues without it. This includes lists designed to exhaust the computer's memory
or to run endlessly. File names that Windows does not support are reported and skipped. Restoring puts files back only
into folders that are in your settings, or into one that you choose. Restored files never receive special
permissions and are never writable by all users. Hidden characters in names are replaced before they are shown,
because they can disguise a program as an image.

## Release builds

GitHub builds the Windows installer from the public code. Third-party build steps are pinned to exact
versions, so they cannot be replaced unnoticed. The only part that is not in the public code is StowLock's Google key,
which is used for Google recovery.

## Known flaws in similar tools

StowLock is checked against published flaws of drive and backup software:

| Flaw | Example | In StowLock |
|---|---|---|
| The installer loads libraries placed next to it | [CVE-2025-9267](https://www.cve.org/CVERecord?id=CVE-2025-9267), Seagate Toolkit | The installer loads them only from Windows' own folder |
| A background service with an unquoted path starts another program | [CVE-2025-9043](https://www.cve.org/CVERecord?id=CVE-2025-9043), Seagate Toolkit | There is no such service, and every path is quoted |
| Keys are derived from passwords with a weak method | [CVE-2021-36750](https://www.cve.org/CVERecord?id=CVE-2021-36750), ENC DataVault, sold with USB drives of several brands | scrypt, with a different result on every drive |
| Links cause a restore to write outside its folder | [CVE-2025-8612](https://www.cve.org/CVERecord?id=CVE-2025-8612), AOMEI Backupper | Such links are refused, and restoring runs without administrator rights |
| A folder that is replaced by a link during a copy leads to other files | [CVE-2026-53797](https://www.cve.org/CVERecord?id=CVE-2026-53797), rsync | Each folder stays open while it is used, and links in its place are refused. A test replaces a folder at every step |
| OpenSSL reads settings from a folder that any user can create | [CVE-2020-10138](https://www.cve.org/CVERecord?id=CVE-2020-10138), Acronis Cyber Backup | It looks only in StowLock's own folder |
| A privileged service reads commands from a file that any user can change | [CVE-2026-1995](https://www.cve.org/CVERecord?id=CVE-2026-1995), IDrive | There is no such service, and the helper takes its request only through the private channel |
| The unpacked installer can be replaced before it receives administrator rights | [CVE-2026-100282](https://www.cve.org/CVERecord?id=CVE-2026-100282), WD Drive Utilities and WD Security | Only administrators can change the unpacked installer, which a test confirms |
| One permission is reused for other requests | [CVE-2026-41048](https://www.cve.org/CVERecord?id=CVE-2026-41048), qSnapper | The system asks again for each request |
| A packed program loads code from a folder chosen by another program | [GHSA-9fxf-4qw3-ghmr](https://github.com/pyinstaller/pyinstaller/security/advisories/GHSA-9fxf-4qw3-ghmr), PyInstaller | StowLock uses a packaging mode that is not affected, which a test confirms |
| In a custom installation folder, other users can change a program that runs with full rights | [CVE-2026-16157](https://www.cve.org/CVERecord?id=CVE-2026-16157), Duplicati | The installer accepts only Windows' protected folder for programs |
| A drive's name that starts with a dash is interpreted as a command | [CVE-2026-111581](https://www.cve.org/CVERecord?id=CVE-2026-111581), libblockdev, which Ubuntu uses for drives | Such names are refused |
| A driver does not verify which program uses it | [CVE-2026-12780](https://www.cve.org/CVERecord?id=CVE-2026-12780), AOMEI Backupper | StowLock installs no driver |

## Limits of protection

- **An unlocked drive.** It stays unlocked until it loses power, also while the computer sleeps or restarts.
  Unplug it when you leave it unattended.
- **Flaws inside the drive.** The drive's own hardware performs the encryption, and
  [some models have had flaws](https://www.kb.cert.org/vuls/id/395981).
- **An infected computer.** While the drive is unlocked, other programs can read its files with your permissions.
- **Losing both the password and the recovery code.** The files can then no longer be recovered.

## Reporting a problem

Please [open an issue](https://github.com/agnibha11/StowLock/issues) without details that could be misused, and ask for
a private channel to send them. Never include a password, recovery code, SID or PSID.
