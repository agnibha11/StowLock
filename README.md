<div align="center">

<img src="data/icons/256.png" width="128" alt="StowLock logo">

# StowLock

**Backup, sync and password security for external drives on Windows and Ubuntu.**

[![Tests](https://github.com/agnibha11/StowLock/actions/workflows/test.yml/badge.svg?branch=main)](https://github.com/agnibha11/StowLock/actions/workflows/test.yml)
[![Windows](https://github.com/agnibha11/StowLock/actions/workflows/windows.yml/badge.svg?branch=main)](https://github.com/agnibha11/StowLock/actions/workflows/windows.yml)
[![Windows 10 and 11](https://img.shields.io/badge/Windows-10_and_11-2b4796)](#compatibility)
[![Ubuntu 20.04 to 26.10](https://img.shields.io/badge/Ubuntu-20.04_to_26.10-E95420?logo=ubuntu&logoColor=white)](#compatibility)
[![License: GPL-3.0](https://img.shields.io/badge/License-GPL--3.0-2b4796)](LICENSE)

[Features](#features) · [Install](#installation) · [Get started](#getting-started) · [Switch from Toolkit](#switching-from-seagate-toolkit) · [Drive security](#drive-security) · [Commands](#command-reference) · [FAQ](#faq)

<img src="docs/images/tour.gif" width="520" alt="A tour of StowLock: setting up a backup, watching it run, finding a file to restore, and the security page">

</div>

StowLock looks after the files on your external drive. It makes scheduled backups with
older versions, keeps folders in sync, and protects self-encrypting drives with a password.

> [!IMPORTANT]
> StowLock is in early development. Drive password features have been tested only on
> simulated drives, not on real hardware. Copy your files somewhere else before you set a password.

## Features

| | |
|---|---|
| **Backup plans** | Choose your folders once. Backup starts by itself when the drive is connected, or hourly to monthly |
| **Live progress** | A progress bar while files are copied, and a message when the backup is complete |
| **Versions** | Older copies of changed and deleted files are kept on the drive |
| **Restore** | Any version, in full or file by file, to the original place or a new folder |
| **Mirror** | One folder kept identical on your computer and your drive |
| **Sync** | Two-way sync for the folders you choose, with deleted files kept in an archive |
| **Import** | Copies from memory cards and USB sticks, skipping files imported before |
| **Drive health** | Warns when a drive is failing, full or read-only |
| **Two systems, one drive** | Use the same drive and password on Windows and Ubuntu. Each system keeps its own plans and backups |
| **Password protection** | Set, change or remove the password of a self-encrypting drive, with a recovery code in case you forget it. See [supported drives](#supported-drives) |
| **Google recovery** | Optional: a locked copy of your recovery code in your own Google account |

## Compatibility

| System | Desktop window | Terminal |
|---|:---:|:---:|
| Windows 11 | ✓ | – |
| Windows 10 (22H2) | ✓ | – |
| Ubuntu 26.10 | ✓ | ✓ |
| Ubuntu 26.04 LTS | ✓ | ✓ |
| Ubuntu 24.04 LTS | ✓ | ✓ |
| Ubuntu 22.04 LTS | ✓ | ✓ |
| Ubuntu 20.04 LTS | – | ✓ |

**macOS is not supported yet.** Windows needs a 64-bit Intel or AMD processor. The window needs GTK 4, which
Ubuntu 20.04 does not include.

Every change is tested automatically on all five Ubuntu releases and on Windows Server 2022 and 2025, the
closest relatives of Windows 10 and 11 that GitHub offers for testing.

Backup and sync work with drives of any brand, in any format your system can write to: exFAT, NTFS and FAT32,
and on Ubuntu also ext4. Choose exFAT for a drive that you use on both systems.

## Installation

### Windows

1. Download `StowLock-0.7.0-setup.exe` from the [latest release](https://github.com/agnibha11/StowLock/releases/latest) and open it.
2. The installer is not signed yet, so Windows may show "Windows protected your PC". Choose **More info**,
   then **Run anyway**.
3. Open **StowLock** from the Start menu.

To uninstall, open **Settings**, **Apps**, **Installed apps**. Your backups and settings are kept.

### Ubuntu

Download `stowlock_0.7.0_all.deb` from the [latest release](https://github.com/agnibha11/StowLock/releases/latest),
then install it from your Downloads folder:

```bash
cd ~/Downloads
sudo apt install ./stowlock_0.7.0_all.deb
```

Or build it from source:

```bash
git clone https://github.com/agnibha11/StowLock.git
cd StowLock
sh packaging/build-deb.sh
sudo apt install ./dist/stowlock_0.7.0_all.deb
```

StowLock then appears in your app list. Press the Super key and type its name.

To uninstall, run `sudo apt remove stowlock`. Your backups and settings are kept.

## Getting started

Connect your drive, open **StowLock** from the Start menu or app list and follow the setup. Choose your
folders, and from then on the backup starts each time you connect the drive.

To do the same in a terminal on Ubuntu:

```bash
stowlock setup
```

To set up a backup plan yourself:

```bash
stowlock drives
stowlock backup "My files" ~/Documents ~/Pictures --drive MYDRIVE --every connect
stowlock service on
```

To get files back:

```bash
stowlock restore
stowlock restore "My files" --to ~/Restored
```

Files go back to their original place only if that folder is still part of a backup plan on this computer. After a new
installation or on another computer, restore to a folder of your choice.

## Switching from Seagate Toolkit

StowLock can replace Toolkit completely. What you need to do depends on how you used it:

- **You never set a password in Toolkit:** just start using StowLock. Nothing is erased.
- **You set a password in Toolkit, even if you turned it off later:** backup, sync and import work right away
  while the drive is unlocked. To set a StowLock password, the drive must be reset once, because Toolkit keeps
  its own keys on the drive.

To reset the drive, open **Security** and choose **Start** under "Coming from Seagate Toolkit?". StowLock guides
you through it:

1. Copy everything you need off the drive. **The reset erases all files on it.**
2. Enter the PSID, the 32-character code printed on the drive's label.
3. StowLock resets the drive and makes it ready for files on both Windows and Ubuntu.
4. Set your StowLock password, copy your files back and make a new backup plan. Plans from before the reset no longer run.

Formatting the drive is not enough. After this you no longer need Toolkit, so uninstall it or stop its backup plans.

## Using Windows and Ubuntu on one computer

Install StowLock on both systems. The drive remembers its owner, so the second setup takes only a moment.

- **The password is the same.** A drive locked on one system opens with the same password or recovery code on the other.
- **Plans are separate.** Each system has its own folders, schedules and settings, and its backup starts by
  itself when you connect the drive there.
- **Backups are kept apart** on the drive, such as `MYPC (Windows)` and `MYPC (Ubuntu)`. From either system,
  you can restore files from both.

Eject the drive, or shut the computer down fully, before you start the other system. Windows' "fast startup" and
hibernation leave the drive in use, and files can then be damaged.

## Command reference

These commands are for Ubuntu. On Windows, everything is in the window.

| Command | What it does |
|---|---|
| `stowlock setup` | First-time setup, step by step |
| `stowlock drives` | List external drives |
| `stowlock health` | Check whether a drive is failing |
| `stowlock backup` | Create a backup plan |
| `stowlock restore` | List backups and restore files |
| `stowlock mirror` | Create a Mirror folder |
| `stowlock sync` | Keep a folder in sync |
| `stowlock import` | Import from a card or USB stick |
| `stowlock jobs` | List your jobs |
| `stowlock pause`, `resume` | Stop a job from running by itself, or let it run again |
| `stowlock edit` | Change the folders, schedule or versions of a job |
| `stowlock run` | Run one job or all of them now |
| `stowlock security` | Drive password security |
| `stowlock service` | Turn background jobs on or off |
| `stowlock history` | Show what has run |
| `stowlock eject` | Make a drive safe to unplug |
| `stowlock gui` | Open the window |

Add `--help` to any command for its options.

## Drive security

StowLock uses the encryption built into the drive, so the whole drive is protected and your files
stay where they are. Open **Security** in the window, or use the terminal on Ubuntu:

```bash
stowlock security enable
```

You choose a password and get a recovery code. From then on, the drive asks for the password each
time it is connected. Seagate and LaCie drives also need the secure code (SID) from their label.

Your password and recovery code are never sent to the drive as you type them. StowLock first turns
each one into a key using scrypt, a deliberately slow method that makes guessing hard, and an ID
built into the drive. The same password therefore gives a different key on every drive.

An unlocked drive stays unlocked until it loses power, even while the computer sleeps, so unplug it when you leave it
unattended. The [security page](docs/security.md) explains how StowLock protects your drive and your computer.

| Command | What it does |
|---|---|
| `security status` | Show whether a password is set |
| `security enable`, `change`, `disable` | Set, change or remove the password. Your files stay |
| `security unlock`, `lock` | Unlock or lock the drive |
| `security recovery-code` | Create a new recovery code |
| `security recover` | Set a new password using your recovery code |
| `security erase` | Factory reset using the PSID on the drive's label. Erases everything |

> [!NOTE]
> Passwords set with StowLock work only in StowLock. Other software, including Seagate Toolkit, cannot
> unlock the drive, and StowLock cannot unlock a drive locked with other software. See
> [Switching from Seagate Toolkit](#switching-from-seagate-toolkit).

> [!WARNING]
> Windows may offer to format or initialize a drive that is still locked. Choose **Cancel**, then unlock it in StowLock.

### Supported drives

**Everything except password protection** works on any external USB drive, whatever its brand.

**Password protection** works with the encryption built into these hard drives, which follows the
TCG Opal 2 standard:

| Hard drive | Notes |
|---|---|
| Seagate One Touch with Password | |
| Seagate One Touch with Hub | |
| Seagate Backup Plus Ultra Touch | [Opal confirmed by Seagate](https://github.com/Seagate/openSeaChest/issues/32) |
| LaCie Mobile Drive Secure | |
| LaCie Rugged Secure | |
| LaCie Rugged USB-C | Only if the label shows a SID and PSID |
| Toshiba MQ01ABU-W series (internal) | Needs a USB adapter that passes on Opal commands, such as the [Sabrent EC-SS31](https://github.com/Drive-Trust-Alliance/sedutil/issues/128) |

The list is based on information from [Seagate](https://www.seagate.com/manuals/lacie/software/toolkit/secure)
and [WinMagic](https://winmagic.com/en/data-security-support/drive-compatibility/toshiba). StowLock has not
been tested on a real drive of these models yet. To check yours, open **Security** and choose **Check**, or run
`stowlock security status`. This only reads from the drive.

On any other drive, StowLock only refuses to set, change or remove a password, because Opal tools have been
[reported to ruin some of them](https://wiki.archlinux.org/title/Self-encrypting_drives).

Have you tried StowLock's password features? Please [share your result](https://github.com/agnibha11/StowLock/issues),
without any password, recovery code, SID or PSID.

### If you forget your password

- **With a recovery code:** choose **Use recovery code** in the window, or run `stowlock security recover`, to
  unlock the drive and choose a new password. Your files stay. The code is created while you still know the password, and
  shown once. Keep it somewhere safe, away from the drive.
- **With your Google account:** if you saved the code there, choose **Forgot password?** under Google recovery. You sign in
  to Google and enter the PSID from the drive's label. See [Google recovery](#google-recovery).
- **Without a recovery code:** nobody can recover the files, including StowLock. Many drives
  have a PSID on the label that can reset them for reuse, which erases everything.

### Google recovery

Paper gets lost. If you like, StowLock also keeps your recovery code in your own Google account:

1. Open **Security** and choose **Save** under "Google recovery", or run `stowlock security google-save`.
2. Enter the recovery code and the PSID, the 32-character code printed on the drive's label.
3. Sign in to Google in your browser.

The code is encrypted with the PSID before it leaves your computer, so you need both the Google account and the PSID to use
it. Write down the PSID and keep it away from the drive. StowLock can see only its own hidden folder in your Google Drive.

The released packages include this. If you build StowLock from source, it is turned off, because Google gives each app its own key.

### Privacy

- StowLock has no tracking and no server, and sends nothing over the internet. The only exception is
  Google recovery, and only if you choose to use it. See the [privacy policy](docs/privacy.md).
- Drive passwords and recovery codes are never stored or logged.
- Internal and system disks are always refused by the security commands.

## FAQ

**When does a backup plan start?**
A few seconds after the drive is connected and unlocked, while you are logged in. Only new and
changed files are copied. A backup that was interrupted carries on at the next connection.

**Why is progress shown in a window and not in the notification?**
Ubuntu's notifications cannot show a progress bar. You can hide the window at any time, and a
notification still tells you when the backup is complete. To turn the window off, use the switch on the
home page or `stowlock service --progress off`. Ubuntu 20.04 shows notifications only.

**Why does StowLock open when I connect my drive?**
It opens for drives with a password, so you can unlock them right away. Background jobs must be turned on. To turn this off, use the switch on
the home page or `stowlock service --auto-open off`.

**Can I use StowLock on a drive I used with Seagate Toolkit?**
Yes. If you ever set a password in Toolkit, the drive needs one reset before StowLock can set its own. See
[Switching from Seagate Toolkit](#switching-from-seagate-toolkit).

**Does StowLock work on a Mac?**
Not yet.

**Why does Windows ask for permission when I unlock a drive?**
Talking to the drive's lock needs administrator rights on both systems. Only a small helper gets them, and only
for that one task.

**Can I read my backups without StowLock?**
Yes. They are ordinary files in the `StowLock` folder on your drive.

**Are my backups encrypted?**
Not by StowLock. They are protected only if the drive encrypts itself and has a password.

**Does the computer stay awake during a backup?**
Yes, while files are being copied, unless it is running on battery. Closing the lid can still
put it to sleep. To turn this off, use the switch on the home page or `stowlock service --keep-awake off`.

**How many versions are kept?**
The newest 30. Change this when you edit the plan, or with `--keep`. Use 0 to keep them all.

**What happens if a file changes in both places?**
Sync keeps both copies.

**Why is there no health report for my Seagate drive on Ubuntu?**
Linux does not let programs read the health of Seagate USB drives. StowLock still warns when the drive is full or
read-only.

**What is not supported?**
RAID setup, LED colours and macOS. Empty folders are not copied. On Windows, files that are only in OneDrive's
cloud are skipped and listed until you open them once. On exFAT, NTFS and FAT32, two names
that differ only in upper and lower case cannot both be stored, so StowLock reports the second.

## Contributing

Bug reports and pull requests are welcome in
[Issues](https://github.com/agnibha11/StowLock/issues). Reports from people with
self-encrypting drives are especially useful: include the drive model and the output of
`stowlock security status`. Never post a password, recovery code or PSID.

| Branch | For |
|---|---|
| `main` | Everything, for both systems. Releases are made from it |
| `windows` | Work on the Windows version |
| `ubuntu` | Work on the Ubuntu version |

Both share the same code. The Windows-only parts are in `src/stowlock/windows`. Changes go to the system's branch
first, and then to `main` once the tests pass on both.

To run StowLock and its tests from source on Ubuntu:

```bash
PYTHONPATH=src python3 -m stowlock gui
python3 -m pytest
```

The Windows installer is built with `packaging/windows/build.sh` in an [MSYS2](https://www.msys2.org) UCRT64 shell.
The [workflow](.github/workflows/windows.yml) lists what it needs.

## License

StowLock is released under the [GNU General Public License, version 3](LICENSE). Its drive security
code is derived from Seagate's [TCGstorageAPI](https://github.com/Seagate/TCGstorageAPI), under the
Apache License 2.0. See [NOTICE](NOTICE).

StowLock is an independent project and is not affiliated with or endorsed by Seagate.
Seagate and Toolkit are trademarks of their respective owners.

## Credits

Created by [Agnibha Sarkar](https://github.com/agnibha11), and built with the help of
[Claude](https://claude.com/claude-code) by Anthropic.
