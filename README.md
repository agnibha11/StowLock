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

<img src="docs/images/tour.gif" width="520" alt="A tour of StowLock: setting up a backup, watching it run, finding a file to restore, the security page and the reports">

</div>

StowLock creates scheduled, versioned backups on your external drive, keeps folders in sync, and protects
self-encrypting drives with a password.

> [!IMPORTANT]
> StowLock is in early development. Drive password features have been tested only on
> simulated drives, not on real hardware. Keep a separate copy of your files before you set a password.

## Features

| | |
|---|---|
| **Backup plans** | Backs up the folders you choose each time the drive is connected, and from every 10 minutes to every month |
| **Live progress** | A progress window opens when a backup starts, and a notification confirms when it is complete |
| **Reports** | The result of every backup, sync, restore and drive action, with the error message if it failed |
| **Versions** | Earlier versions of changed and deleted files are kept on the drive, spread over hours, days and months |
| **Renames** | A renamed or moved folder is renamed on the drive, not copied again |
| **Checked copies** | Copies are checked for damage a few at a time, and replaced from the original if needed |
| **Restore** | Everything at once, or the files you choose, to the original folders or another one |
| **Sync** | Keeps folders identical on your computer and your drive, as files change or when you start it. Deleted files are kept in an archive |
| **Import** | Copies from memory cards and USB sticks, skipping files imported before |
| **Drive health** | Warns when a drive is failing, full or read-only |
| **Two systems, one drive** | Use the same drive and password on Windows and Ubuntu. Each system keeps its own plans and backups |
| **Password protection** | Set, change or remove the password of a self-encrypting drive, with a recovery code for a forgotten password. See [supported drives](#supported-drives) |
| **Google recovery** | Optional: an encrypted copy of your recovery code in your own Google account |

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
server editions closest to Windows 10 and 11.

Backup and sync work with drives of any brand, in any format your system supports: exFAT, NTFS and FAT32,
and on Ubuntu also ext4. Choose exFAT for a drive that you use on both systems.

## Installation

### Windows

1. Download `StowLock-0.8.1-setup.exe` from the [latest release](https://github.com/agnibha11/StowLock/releases/latest) and open it.
2. The installer is not signed yet, so Windows may show "Windows protected your PC". Choose **More info**,
   then **Run anyway**.
3. Open **StowLock** from the Start menu.

To uninstall, open **Settings**, **Apps**, **Installed apps**. Your backups and settings are kept.

### Ubuntu

Download `stowlock_0.8.1_all.deb` from the [latest release](https://github.com/agnibha11/StowLock/releases/latest),
then install it from your Downloads folder:

```bash
cd ~/Downloads
sudo apt install ./stowlock_0.8.1_all.deb
```

Or build it from source:

```bash
git clone https://github.com/agnibha11/StowLock.git
cd StowLock
sh packaging/build-deb.sh
sudo apt install ./dist/stowlock_0.8.1_all.deb
```

To uninstall, run `sudo apt remove stowlock`. Your backups and settings are kept.

## Getting started

Connect your drive, open **StowLock** from the Start menu or app list and follow the setup. Choose your
folders and a frequency. A backup also starts each time you connect the drive.

To run the setup in a terminal on Ubuntu:

```bash
stowlock setup
```

To create a backup plan:

```bash
stowlock drives
stowlock backup "My files" ~/Documents ~/Pictures --drive MYDRIVE --every hourly --connect
stowlock service on
```

To restore files:

```bash
stowlock restore
stowlock restore "My files" --to ~/Restored
```

Files are restored to their original location only if that folder is still part of a backup plan on this computer. After a
new installation or on another computer, restore them to a folder of your choice.

## Switching from Seagate Toolkit

StowLock can replace Toolkit. The steps depend on whether a password was ever set in Toolkit:

- **No password was ever set:** start using StowLock. No reset is needed.
- **A password was set, even if it was turned off later:** backup, sync and import work immediately while the
  drive is unlocked. To set a StowLock password, the drive must be reset once, because Toolkit's keys remain on
  the drive.

To reset the drive, open **Security** and choose **Start** under "Coming from Seagate Toolkit?". StowLock guides
you through these steps:

1. Copy the files you need to another drive. **The reset erases all files on it.**
2. Enter the PSID, the 32-character code printed on the drive's label.
3. StowLock resets the drive and formats it for both Windows and Ubuntu.
4. Set your StowLock password, copy your files back and make a new backup plan. Plans from before the reset no longer run.

Formatting alone does not remove Toolkit's keys. After the reset, uninstall Toolkit or stop its backup plans.

## Using Windows and Ubuntu on one computer

Install StowLock on both systems. StowLock recognizes the drive during the second setup.

- **The password is the same.** A drive locked on one system opens with the same password or recovery code on the other.
- **Plans are separate.** Each system has its own folders, schedules and settings, and its backup starts
  automatically when you connect the drive there.
- **Backups are kept apart** on the drive, such as `MYPC (Windows)` and `MYPC (Ubuntu)`. From either system,
  you can restore files from both.

Eject the drive or shut down the computer completely before you start the other system. Windows' "fast startup" and
hibernation keep the drive in use, which can damage files.

## Command reference

These commands are available on Ubuntu. On Windows, all features are in the window.

| Command | What it does |
|---|---|
| `stowlock setup` | First-time setup, step by step |
| `stowlock drives` | List external drives |
| `stowlock health` | Check whether a drive is failing |
| `stowlock backup` | Create a backup plan |
| `stowlock restore` | List backups and restore files |
| `stowlock sync` | Keep a folder the same on the computer and the drive |
| `stowlock import` | Import from a card or USB stick |
| `stowlock jobs` | List your jobs |
| `stowlock pause`, `resume` | Pause or resume a job, also while it is running |
| `stowlock edit` | Change the folders, frequency or versions of a job, also while it is running |
| `stowlock run` | Run one job or all of them now |
| `stowlock security` | Drive password security |
| `stowlock service` | Turn background jobs on or off |
| `stowlock history` | Show past runs and their errors |
| `stowlock eject` | Safely eject a drive |
| `stowlock gui` | Open the window |

Add `--help` to any command for its options.

## Drive security

StowLock uses the encryption built into the drive. It protects the entire drive, and existing files are
kept. Open **Security** in the window, or use the terminal on Ubuntu:

```bash
stowlock security enable
```

You choose a password and receive a recovery code. The drive then requires the password each time it is
connected. Seagate and LaCie drives also require the secure code (SID) from their label.

Your password and recovery code are never sent to the drive in plain text. StowLock derives a key from
each one with scrypt, a function designed to resist guessing, and an ID built into the drive. The same
password therefore produces a different key on every drive.

An unlocked drive stays unlocked until it loses power, even while the computer sleeps. Unplug it when you leave it
unattended. The [security page](docs/security.md) explains how StowLock protects your drive and your computer.

| Command | What it does |
|---|---|
| `security status` | Show whether a password is set |
| `security enable`, `change`, `disable` | Set, change or remove the password. Files are kept |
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
| Toshiba MQ01ABU-W series (internal) | Requires a USB adapter that supports Opal commands, such as the [Sabrent EC-SS31](https://github.com/Drive-Trust-Alliance/sedutil/issues/128) |

The list is based on information from [Seagate](https://www.seagate.com/manuals/lacie/software/toolkit/secure)
and [WinMagic](https://winmagic.com/en/data-security-support/drive-compatibility/toshiba). StowLock has not
been tested on a real drive of these models yet. To check your drive, open **Security** and choose **Check**, or run
`stowlock security status`. This only reads from the drive.

On any other drive, StowLock does not set, change or remove passwords, because Opal tools have been
[reported to damage some models](https://wiki.archlinux.org/title/Self-encrypting_drives).

Test results from real drives are welcome in [Issues](https://github.com/agnibha11/StowLock/issues). Never include a
password, recovery code, SID or PSID.

### If you forget your password

- **With a recovery code:** choose **Use recovery code** in the window, or run `stowlock security recover`, to
  unlock the drive and choose a new password. Your files are kept. The code is shown only once, when it is created.
  Store it in a safe place, separate from the drive.
- **With your Google account:** if the code is saved there, choose **Forgot password?** under Google recovery, sign in
  to Google and enter the PSID from the drive's label. See [Google recovery](#google-recovery).
- **Without a recovery code:** the files cannot be recovered. Many drives have a PSID on the label, which
  resets the drive for reuse and erases everything.

### Google recovery

StowLock can save an encrypted copy of your recovery code in your own Google account:

1. Open **Security** and choose **Save** under "Google recovery", or run `stowlock security google-save`.
2. Enter the recovery code and the PSID, the 32-character code printed on the drive's label.
3. Sign in to Google in your browser.

The code is encrypted with the PSID before it leaves your computer. Recovery requires both your Google account and the
PSID, so keep a note of the PSID separate from the drive. StowLock can access only its own hidden folder in your Google
Drive.

Google recovery is included in the released packages. Builds from source do not include it, because it requires StowLock's
own Google key.

### Privacy

- StowLock has no tracking and no server. It uses the internet only for the optional Google recovery. See the [privacy policy](docs/privacy.md).
- Drive passwords and recovery codes are never logged or stored on your computer.
- The security commands never accept internal or system disks.

## FAQ

**When does a backup plan start?**<br>
A few seconds after the drive is connected and unlocked, and then as often as its **Frequency** says while the drive
stays connected: every 10 or 30 minutes, every hour, day, week or month. Only new and changed files are copied. Hourly
and more frequent runs show no window or message, unless there is a problem. An interrupted backup continues at the
next connection.

**Does StowLock keep running after I close it?**<br>
Minimizing the window keeps it running. On Windows, its icon then moves next to the clock. Closing the window with **X**
exits StowLock: running backups stop, and no backup starts until you connect the drive again or open StowLock.

**What opens when I connect my drive?**<br>
A small progress window, as soon as a backup starts. Select **Open StowLock** in it to open the main window, which then
shows the progress itself. You can hide the progress window at any time. To turn it off, use the switch on the home page
or `stowlock service --progress off`. Ubuntu 20.04 shows notifications only.

**Can I change or stop a backup while it is running?**<br>
Yes. Pause, edit and remove are always available. After an edit, the backup continues with the new settings.

**Where do I find out why a backup failed?**<br>
In **Reports** on the home page. Each report lists the error and the files with problems, and can be copied
for a bug report. On Ubuntu, `stowlock history --details` shows the same.

**Why does the main window open when I connect my drive?**<br>
It opens only when the drive is locked, so that you can enter the password, and only if background jobs are on. To turn
this off, use the switch on the home page or `stowlock service --auto-open off`.

**Can I use StowLock on a drive I used with Seagate Toolkit?**<br>
Yes. If you ever set a password in Toolkit, the drive needs one reset before StowLock can set its own. See
[Switching from Seagate Toolkit](#switching-from-seagate-toolkit).

**Does StowLock support macOS?**<br>
No, macOS is not supported yet.

**Why does Windows ask for permission when I unlock a drive?**<br>
Drive password commands require administrator rights on both systems. Only a small helper program runs with these
rights, and only for that task.

**Can I read my backups without StowLock?**<br>
Yes. They are regular files in the `StowLock` folder on your drive.

**Are my backups encrypted?**<br>
Not by StowLock itself. They are protected only on a self-encrypting drive with a password.

**Does the computer stay awake during a backup?**<br>
Yes, while files are being copied, unless it is running on battery. Closing the lid may still
put it to sleep. To turn this off, use the switch on the home page or `stowlock service --keep-awake off`.

**How many versions are kept?**<br>
15 for a new plan. Recent versions are kept close together and older ones further apart, so 15 versions reach back
several months even with a frequency of 10 minutes. Change the number when you edit the plan, or with `--keep`. Use 0 to
keep all versions.

**What happens if a file changes in both places?**<br>
Sync keeps both copies.

**Why does my Seagate drive disconnect for a moment when I check its health on Ubuntu?**<br>
Linux blocks health queries to Seagate USB drives in their fast mode. StowLock closes the files on the drive, asks it
in its basic USB mode, and connects it again. This takes a few seconds and only reads from the drive. Close any files
that are open on it first.

**What do I see in the backup folder on the drive?**<br>
Your files, in the same folders as on the computer, such as `current/home/asha/Documents`. Earlier versions are in
`versions`. You can open and copy them without StowLock.

**Where is Mirror?**<br>
It is part of Sync. Existing Mirror folders continue to work.

**What is not supported?**<br>
RAID setup, LED colours and macOS. Empty folders are not copied. On Windows, files stored only in OneDrive
are skipped and listed until they are downloaded. On exFAT, NTFS and FAT32, two names
that differ only in upper and lower case cannot both be stored, so StowLock reports the second.

## Contributing

Bug reports and pull requests are welcome in
[Issues](https://github.com/agnibha11/StowLock/issues). Reports about
self-encrypting drives are especially useful. Include the drive model and the output of
`stowlock security status`. Never post a password, recovery code or PSID.

| Branch | For |
|---|---|
| `main` | Stable code for both systems, used for releases |
| `windows` | Development of the Windows version |
| `ubuntu` | Development of the Ubuntu version |

Both share the same code. The Windows-only parts are in `src/stowlock/windows`. Changes are made in the branch
for the system and merged into `main` once the tests pass on both.

To run StowLock and its tests from source on Ubuntu:

```bash
PYTHONPATH=src python3 -m stowlock gui
python3 -m pytest
```

The Windows installer is built with `packaging/windows/build.sh` in an [MSYS2](https://www.msys2.org) UCRT64 shell.
The [workflow](.github/workflows/windows.yml) lists the requirements.

## License

StowLock is released under the [GNU General Public License, version 3](LICENSE). Its drive security
code is derived from Seagate's [TCGstorageAPI](https://github.com/Seagate/TCGstorageAPI), under the
Apache License 2.0. See [NOTICE](NOTICE).

StowLock is an independent project and is not affiliated with or endorsed by Seagate.
Seagate and Toolkit are trademarks of their respective owners.

## Credits

Created by [Agnibha Sarkar](https://github.com/agnibha11), and built with the help of
[Claude](https://claude.com/claude-code) by Anthropic.
