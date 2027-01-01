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
<img src="docs/images/security.png" width="32%" alt="Unlocking a drive or using a recovery code">

</div>

StowLock looks after the files on your external drive. It makes scheduled backups with
older versions, keeps folders in sync, and unlocks self-encrypting drives. Everything is
available in a desktop window and in the terminal, with no account and no cloud.

> [!IMPORTANT]
> StowLock is in early development. Drive password features have been tested only on a
> simulated drive, not on real hardware. Keep a second copy of anything important.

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
| **Drive security** | Status, unlock and password recovery for TCG Opal 2 self-encrypting USB drives |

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

```bash
git clone https://github.com/agnibha11/StowLock.git
cd StowLock
sh packaging/build-deb.sh
sudo apt install ./dist/stowlock_0.5.1_all.deb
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

For USB drives that encrypt themselves using the TCG Opal 2 standard. To find out whether
yours does, run this check, which only reads from the drive:

```bash
stowlock security status
```

| Command | What it does | Available |
|---|---|:---:|
| `security status` | Show whether a password is set | ✓ |
| `security unlock`, `lock` | Unlock or lock the drive | ✓ |
| `security recover` | Set a new password using your recovery code | ✓ |
| `security recovery-code` | Create a recovery code | Pending |
| `security enable`, `change`, `disable` | Set, change or remove the password | Pending |
| `security google-save`, `google-recover`, `google-delete` | Keep a recovery code in your own Google account, locked with the PSID | Pending |
| `security erase` | Factory reset using the PSID on the drive's label | Pending |

Commands marked *Pending* are built but turned off until they have been tested on real drives.

> [!NOTE]
> StowLock may not be able to unlock a drive whose password was set with Seagate Toolkit,
> because Toolkit may store the password in a different form. This has not been tested yet.

### Drives with built-in encryption

#### Seagate and LaCie

These drives have AES-256 hardware encryption and are listed by Seagate as working with
[Seagate Secure](https://www.seagate.com/manuals/lacie/software/toolkit/secure). StowLock's password
features are expected to work on them, but **none has been tested with StowLock yet**.

| Hard drives | Opal standard |
|---|---|
| Seagate One Touch with Password | Expected |
| Seagate One Touch with Hub | Expected |
| Seagate Backup Plus Ultra Touch | [Confirmed by Seagate](https://github.com/Seagate/openSeaChest/issues/32) |
| LaCie Mobile Drive Secure | Expected |
| LaCie Rugged Secure | Expected |
| LaCie Rugged USB-C, only if its label shows a SID and PSID | Expected |
| LaCie Rugged RAID Shuttle | Not known, as it holds two disks |

| SSDs | Opal standard |
|---|---|
| LaCie Mobile SSD Secure | Expected |
| LaCie Rugged SSD | Expected |

Seagate also advertises password protection on the Ultra Touch hard drive, but its manual does not
list that model. Names alike can differ: a One Touch without "with Password" may have no encryption.
Run `stowlock security status` to be sure.

#### Other brands

We have not found a ready-made external hard drive from another brand that uses the Opal 2 standard.
One internal hard drive series does, and can be used in a USB adapter that passes on Opal commands:

| Internal hard drive | Opal standard |
|---|---|
| Toshiba MQ01ABU-W series (2.5-inch, 320 and 500 GB) | [Opal 2, tested by WinMagic](https://winmagic.com/en/data-security-support/drive-compatibility/toshiba) |

Most USB adapters do not pass on these commands. The Sabrent EC-SS31 has been
[reported to work on Linux](https://github.com/Drive-Trust-Alliance/sedutil/issues/128). Toshiba's drives
can also be set to erase themselves when connected to another computer, so check a used one first.

#### Password features do not work on

| Drive | Why |
|---|---|
| WD My Passport and My Book | WD's own password system |
| Toshiba Canvio | Toshiba's own Windows software |
| Buffalo MiniStation | Buffalo's own password system |
| Transcend StoreJet | Transcend's own software |
| Samsung portable SSDs | Samsung's own password system |
| HGST Travelstar Z7K500 and 7K750 Opal models | The older Opal 1 standard |

Backup, sync and import work on any USB drive that Ubuntu can write to, including these.

> [!WARNING]
> Opal tools have been [reported to ruin some external drives](https://wiki.archlinux.org/title/Self-encrypting_drives),
> such as WD My Book. Never force password commands on a drive that is not listed as expected to work.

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
  the optional Google recovery, once it is turned on. See the [privacy policy](docs/privacy.md).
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
