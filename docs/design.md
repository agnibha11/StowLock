# StowLock design

## Why
Seagate Toolkit has no Linux version and its source is not public. StowLock is an
independent Ubuntu app that does the same jobs, from a terminal or a window.
It is not affiliated with Seagate and uses none of its branding.

## Goals
- Backup, Restore, Mirror, Sync, Import on any external drive.
- Password security on self-encrypting drives that speak TCG Opal 2.
- Guided first-time setup and a local profile. No account server, no Gmail sign-in:
  everything works offline, and a cloud login would not protect the drive.
- Everything in the window is also available as a command.

## Non-goals
- RAID setup and LED colours: no public protocol, and no hardware to test with.
- Cloud storage.

## What would make this a failure
Losing a file, or locking someone out of a drive. So:
- Files are written to a temporary name, flushed, then renamed into place.
- Anything replaced or deleted is moved to a versions or archive folder first.
- A job is tied to a filesystem UUID. If that filesystem is not mounted, the job
  waits; it never writes into an empty mount folder.
- A missing job folder stops the job. It is never read as "everything was deleted".
- A sync that would delete more than half of the files stops and asks.
- If both sides changed, both copies are kept.
- Security commands refuse internal and system disks. Commands that change a
  drive's security settings stay off by default until tried on real hardware.

## Approaches considered
| Choice | Picked | Why not the other |
|---|---|---|
| File engine | One Python engine | rsync has no two-way sync and no tolerance for per-file version records |
| Versions | Plain files plus manifests | Hard-link snapshots do not work on exFAT, the usual format of these drives |
| Security | Python port of Seagate's TCGstorageAPI | The original needs a specific Boost/Python build and exits the process on errors. sedutil is GPL and hashes passwords its own way |
| Window | GTK 4.6 and libadwaita 1.1 features only | Newer widgets would drop Ubuntu 22.04 |

## Layout on the drive
    StowLock/<computer>/
      Backups/<job>/current/...            newest copy, ordinary files
      Backups/<job>/versions/<run>/...     what that run replaced or removed
      Backups/<job>/manifests/<run>.json.gz
      Mirror/...   Sync/<job>/...
      Archive/<job>/<run>/...              files removed or replaced by a sync
      Imports/<card>/<date>/...

To restore run T, each file listed in manifest T comes from the earliest later
run that replaced it, or from `current` if none did.

## Security
Passwords go to the drive as their UTF-8 bytes (at most 32). They are passed to
the privileged helper on standard input, never on a command line, and are never
stored or logged. Drives allow only a few wrong guesses before a power cycle, so
StowLock makes one attempt per request.
Whether a password set by Toolkit is sent unchanged is unknown until tested.
