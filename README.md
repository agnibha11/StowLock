<div align="center">

<img src="data/icons/256.png" width="128" alt="StowLock logo">

# StowLock

**Backup, sync and password security for external drives on Ubuntu.**

[![Tests](https://github.com/agnibha11/StowLock/actions/workflows/test.yml/badge.svg?branch=main)](https://github.com/agnibha11/StowLock/actions/workflows/test.yml)
[![Ubuntu 20.04 to 26.10](https://img.shields.io/badge/Ubuntu-20.04_to_26.10-E95420?logo=ubuntu&logoColor=white)](#compatibility)
[![License: MIT](https://img.shields.io/badge/License-MIT-2f7f86)](LICENSE)

[Features](#features) · [Install](#installation) · [Get started](#getting-started) · [Commands](#command-reference) · [Drive security](#drive-security) · [FAQ](#faq)

<img src="docs/images/home.png" width="32%" alt="Home screen with drives, activities and jobs">
<img src="docs/images/restore.png" width="32%" alt="Restoring a file from an earlier version">
<img src="docs/images/security.png" width="32%" alt="Setting, changing or recovering a drive password">

</div>

StowLock looks after the files on your external drive. It makes scheduled backups with
older versions, keeps folders in sync, and protects self-encrypting drives with a password. Everything is
available in a desktop window and in the terminal, with no account and no cloud.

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
| **Password protection** | Set, change or remove the password of a self-encrypting drive, with a recovery code in case you forget it. See [supported drives](#supported-drives) |

## Compatibility

| Ubuntu | Terminal | Desktop window |
|---|:---:|:---:|
| 26.10 | ✓ | ✓ |
| 26.04 LTS | ✓ | ✓ |
| 24.04 LTS | ✓ | ✓ |
| 22.04 LTS | ✓ | ✓ |
| 20.04 LTS | ✓ | – |

The window needs GTK 4, which Ubuntu 20.04 does not include. Every change is tested
automatically on all five releases.

Backup and sync work with drives of any brand, in any format Ubuntu can write to,
including exFAT, NTFS, FAT32 and ext4.

## Installation

Download `stowlock_0.6.0_all.deb` from the [latest release](https://github.com/agnibha11/StowLock/releases/latest),
then install it from your Downloads folder:

```bash
cd ~/Downloads
sudo apt install ./stowlock_0.6.0_all.deb
```

Or build it from source:

```bash
git clone https://github.com/agnibha11/StowLock.git
cd StowLock
sh packaging/build-deb.sh
sudo apt install ./dist/stowlock_0.6.0_all.deb
```

StowLock then appears in your app list. Press the Super key and type its name.

To uninstall, run `sudo apt remove stowlock`. Your backups and settings are kept.

## Getting started

Connect your drive, open **StowLock** from the app menu and follow the setup. Choose your
folders, and from then on the backup starts each time you connect the drive.

<img src="docs/images/progress.png" width="420" alt="Progress window during a backup">

To do the same in a terminal:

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

## Command reference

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
stay where they are. Open **Security** in the window, or use the terminal:

```bash
stowlock security enable
```

You choose a password and get a recovery code. From then on, the drive asks for the password each
time it is connected. Seagate and LaCie drives also need the secure code (SID) from their label.

Your password and recovery code are never sent to the drive as you type them. StowLock first turns
each one into a key using scrypt, a deliberately slow method that makes guessing hard, and an ID
built into the drive. The same password therefore gives a different key on every drive.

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
> unlock the drive, and StowLock cannot unlock a drive locked with other software. If you have used
> Toolkit, see [Can I use StowLock on a drive I used with Seagate Toolkit?](#faq)

### Supported drives

**Backup, sync and import** work on any USB drive that Ubuntu can write to.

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
been tested on a real drive of these models yet. To check yours, run `stowlock security status`, which
only reads from the drive.

On any other drive, StowLock refuses to set, change or remove a password, because Opal tools have been
[reported to ruin some of them](https://wiki.archlinux.org/title/Self-encrypting_drives).

Have you tried StowLock's password features? Please [share your result](https://github.com/agnibha11/StowLock/issues),
without any password, recovery code, SID or PSID.

### If you forget your password

- **With a recovery code:** `stowlock security recover` unlocks the drive and lets you choose
  a new password. Your files stay. The code is created while you still know the password, and
  shown once. Keep it somewhere safe, away from the drive.
- **Without a recovery code:** nobody can recover the files, including StowLock. Many drives
  have a PSID on the label that can reset them for reuse, which erases everything.

### Privacy

- StowLock has no tracking and no server, and sends nothing over the internet. The only exception is
  the optional Google recovery, which is not part of this version yet. See the [privacy policy](docs/privacy.md).
- Drive passwords and recovery codes are never stored or logged.
- Internal and system disks are always refused by the security commands.

## FAQ

**When does a backup plan start?**
A few seconds after the drive is connected and unlocked, while you are logged in. Only new and
changed files are copied. A backup that was interrupted carries on at the next connection.

**Why is progress shown in a window and not in the notification?**
Ubuntu's notifications cannot show a progress bar. You can hide the window at any time, and a
notification still tells you when the backup is complete. To turn the window off, use
`stowlock service --progress off`. Ubuntu 20.04 shows notifications only.

**Why does StowLock open when I connect my drive?**
It opens for drives with a password that you have unlocked or set up with StowLock, so you can
get started right away. The background service must be on. To turn this off, use the switch on
the home page or `stowlock service --auto-open off`.

**Can I use StowLock on a drive I used with Seagate Toolkit?**
Yes. Unlock the drive in Toolkit first if it is locked. What works depends on how you used it:

- **You never set a password in Toolkit:** everything works, and nothing needs to be erased.
- **You turned the password off in Toolkit:** backup, sync and import work, and your files stay.
  StowLock cannot set its own password, because the drive still remembers the one from Toolkit.
- **You want to move the password to StowLock:** copy your files somewhere else, reset the drive
  with its PSID, then set a password in StowLock. The reset erases everything. Formatting the drive is
  not enough.

**Can I read my backups without StowLock?**
Yes. They are ordinary files in the `StowLock` folder on your drive.

**Are my backups encrypted?**
Not by StowLock. They are protected only if the drive encrypts itself and has a password.

**Does the computer stay awake during a backup?**
Yes, while files are being copied, unless it is running on battery. Closing the lid can still
put it to sleep. To turn this off, use `stowlock service --keep-awake off`.

**How many versions are kept?**
The newest 30. Change this with `--keep`, or use `--keep 0` to keep them all.

**What happens if a file changes in both places?**
Sync keeps both copies.

**What is not supported?**
RAID setup and LED colours. Empty folders are not copied. On exFAT, NTFS and FAT32, two names
that differ only in upper and lower case cannot both be stored, so StowLock reports the second.

## Contributing

Bug reports and pull requests are welcome in
[Issues](https://github.com/agnibha11/StowLock/issues). Reports from people with
self-encrypting drives are especially useful: include the drive model and the output of
`stowlock security status`. Never post a password, recovery code or PSID.

To run StowLock and its tests from source:

```bash
PYTHONPATH=src python3 -m stowlock gui
python3 -m pytest
```

## License

StowLock is released under the [MIT License](LICENSE). Its drive security code is derived
from Seagate's [TCGstorageAPI](https://github.com/Seagate/TCGstorageAPI), under the Apache
License 2.0. See [NOTICE](NOTICE).

StowLock is an independent project and is not affiliated with or endorsed by Seagate.
Seagate and Toolkit are trademarks of their respective owners.

## Credits

Created by [Agnibha Sarkar](https://github.com/agnibha11), and built with the help of
[Claude](https://claude.com/claude-code) by Anthropic.
