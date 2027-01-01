# StowLock

Backup, sync and password security for external drives on Ubuntu, from a window
or the terminal. An independent, open-source alternative for people who miss
Seagate Toolkit on Linux. Not affiliated with Seagate.

> **Early version.** Keep another copy of anything important.
> Unlocking password-protected drives has only been tested on a simulated drive.

## Features

| | |
|---|---|
| **Backup** | Hourly to monthly, with older versions of changed and deleted files |
| **Restore** | Any version, whole or file by file, also on another computer |
| **Mirror** | One folder kept the same on the computer and the drive |
| **Sync** | The same for folders you choose; deleted files go to an archive |
| **Import** | From cards and USB sticks, skipping what was imported before |
| **Security** | Check and unlock TCG Opal 2 self-encrypting USB drives |
| **Setup** | A guided first start and a local profile, with no account or cloud |

Setting, changing and removing a drive password is written but turned off until
it has been tried on real drives. RAID setup and LED colours are not supported.

## Ubuntu versions

| Ubuntu | Terminal | Window |
|---|---|---|
| 22.04, 24.04, 26.04, 26.10 | yes | yes |
| 20.04 | yes | no, it has no GTK 4 |

Any drive format Ubuntu can write works, including exFAT, NTFS, FAT and ext4.

## Install

```bash
sh packaging/build-deb.sh
sudo apt install ./dist/stowlock_0.1.0_all.deb
```

Then open **StowLock** from the app menu, or:

```bash
stowlock setup
```

## Terminal examples

```bash
stowlock drives
stowlock backup "My files" ~/Documents ~/Pictures --drive MYDRIVE --every daily --at 18:00
stowlock mirror --drive MYDRIVE
stowlock run                      # run every job now
stowlock restore                  # list backups and versions
stowlock restore "My files" --to ~/Restored
stowlock security unlock
stowlock service on               # schedules and live sync in the background
```

`stowlock COMMAND --help` explains each one.

## Good to know

- Backups are ordinary files under `StowLock/` on the drive, readable without StowLock.
- Backups keep the newest 30 versions unless you choose otherwise. `--keep 0` keeps all.
- Files are not encrypted by StowLock. Only a self-encrypting drive's own password protects them.
- A name that exFAT or NTFS cannot store, such as `what?.txt`, is stored as `what%3F.txt`
  and restored under its real name. Sync reports such files instead of renaming them.
- Two names that differ only in upper and lower case cannot both be stored on exFAT,
  NTFS or FAT. StowLock reports the second one.
- Empty folders are not backed up or synced.
- A forgotten drive password cannot be recovered.

## Development

```bash
python3 -m pytest
PYTHONPATH=src python3 -m stowlock gui
```

How it works and why is in [docs/design.md](docs/design.md).

## Licence

MIT. The drive security code is derived from Seagate's
[TCGstorageAPI](https://github.com/Seagate/TCGstorageAPI) under the Apache License 2.0;
see [NOTICE](NOTICE).
