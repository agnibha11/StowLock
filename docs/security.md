---
title: StowLock security
---

# Security

How StowLock protects your drive and your computer, and what no software can protect you from.

## Passwords

- Your password and recovery code never leave your computer and are never stored. The drive gets a key
  made from them with scrypt, a deliberately slow method that makes guessing hard, and an ID built
  into the drive. The same password gives a different key on every drive.
- The drive itself checks the key, encrypts the files and allows only a few guesses before it has to
  be plugged in again.
- If a change is interrupted, for example by a pulled cable, the drive still opens with the old or the new
  password. The tests interrupt it at every single step.
- No other program can use the drive while its password is being changed.
- A new password that is easy to guess is refused, in the window and in the terminal, also when you change it
  or use your recovery code.

## Administrator rights

- The window, backups and sync run without them. Only one small helper has them, for password commands,
  a drive's health and preparing a drive after a reset. The system asks for permission each time.
- The helper checks every request again, works only on external USB drives, and ignores settings and
  libraries that other programs could have prepared for it.
- On Windows, the request goes through a private channel that only the helper can open.

## Files on a drive

StowLock treats everything on a drive as untrusted, as someone else may have changed it. Backups, sync and
restore never follow links that lead out of their own folders. A backup list that is damaged or forged is
put aside, and the next backup goes on without it. This includes lists that would fill the computer's memory
or never end. File names that Windows cannot use are reported and left alone. Restoring puts files back only
into folders that are in your settings, or into one that you choose. A restored file never gets special rights,
and never lets everyone on the computer change it. Hidden characters in names are replaced before they are shown, as
they could make a program look like a picture.

## The downloads

GitHub builds the Windows installer from the public code. The steps that others wrote for this are fixed to one
exact version, so nobody can swap them unnoticed. The only thing that is not in the public code is the key that
Google gives StowLock for Google recovery.

## Known flaws in similar tools

StowLock is checked against published flaws of drive and backup software:

| Flaw | Example | In StowLock |
|---|---|---|
| The installer loads libraries that someone put next to it | [CVE-2025-9267](https://www.cve.org/CVERecord?id=CVE-2025-9267), Seagate Toolkit | The installer loads them only from Windows' own folder |
| A background service with an unquoted path starts another program | [CVE-2025-9043](https://www.cve.org/CVERecord?id=CVE-2025-9043), Seagate Toolkit | There is no such service, and every path is quoted |
| Passwords are turned into keys too weakly | [CVE-2021-36750](https://www.cve.org/CVERecord?id=CVE-2021-36750), ENC DataVault, sold with USB drives of several brands | scrypt, with a different result on every drive |
| Links make a restore write to other places | [CVE-2025-8612](https://www.cve.org/CVERecord?id=CVE-2025-8612), AOMEI Backupper | Such links are refused, and restoring runs without administrator rights |
| OpenSSL reads settings from a folder that anyone can create | [CVE-2020-10138](https://www.cve.org/CVERecord?id=CVE-2020-10138), Acronis Cyber Backup | It looks only in StowLock's own folder |
| A service with full rights takes commands from a file that anyone can change | [CVE-2026-1995](https://www.cve.org/CVERecord?id=CVE-2026-1995), IDrive | There is no such service, and the helper takes its request only through the private channel |
| A packed program loads code from a folder that another program names | [GHSA-9fxf-4qw3-ghmr](https://github.com/pyinstaller/pyinstaller/security/advisories/GHSA-9fxf-4qw3-ghmr), PyInstaller | StowLock is packed in the way that is not affected, and its own test tries this |
| Installed in a folder of its own, other people who use the computer can change a program that runs with full rights | [CVE-2026-16157](https://www.cve.org/CVERecord?id=CVE-2026-16157), Duplicati | The installer accepts only Windows' protected folder for programs |
| A drive's name that starts with a dash is taken for a command | [CVE-2026-111581](https://www.cve.org/CVERecord?id=CVE-2026-111581), libblockdev, which Ubuntu uses for drives | Such names are refused |
| A driver does not check who uses it | [CVE-2026-12780](https://www.cve.org/CVERecord?id=CVE-2026-12780), AOMEI Backupper | StowLock installs no driver |

## What StowLock cannot protect you from

- **An unlocked drive.** It stays unlocked until it loses power, also while the computer sleeps or restarts.
  Unplug it when you leave it unattended.
- **Flaws inside the drive.** Its own electronics do the encryption, and
  [some models have had flaws](https://www.kb.cert.org/vuls/id/395981).
- **An infected computer.** While the drive is unlocked, other programs can read its files like you can.
- **Losing both the password and the recovery code.** Nobody can open the drive then.

## Reporting a problem

Please [open an issue](https://github.com/agnibha11/StowLock/issues) without details that could be misused, and ask for
a private way to send them. Never include a password, recovery code, SID or PSID.
