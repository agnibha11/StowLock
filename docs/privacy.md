---
title: StowLock privacy policy
---
Last updated: 2 January 2027

StowLock runs on your computer. It has no server, no accounts, no advertising and no tracking,
and its developer receives no data from it.

## What stays on your computer

Your settings, job list and history stay on your computer. Your files are copied only between
your computer and the drives you choose. Drive passwords and recovery codes are never logged or
stored on your computer.

The drives you back up to also keep the name and optional email you entered, and the names of the
computers that use them, in the hidden file `StowLock/.profile.json`. StowLock uses this to recognize
your drive on another computer or system. Anyone who can open the drive can read this file, and you
can delete it.

## Google recovery (optional)

StowLock contacts Google only if you choose to use Google recovery.

- **Access requested:** StowLock's own hidden folder in your Google Drive (`drive.appdata`). It
  has no access to your other files, your email or your contacts.
- **What is saved:** your drive's recovery code, encrypted on your computer with a key made from
  the PSID on the drive's label. The PSID is not sent to Google. The file name contains a
  hash of the drive's serial number.
- **What it is used for:** only to set a new drive password if you forget the current one.
- **Sign-in:** happens on Google's page in your browser, so StowLock has no access to your Google
  password. The access granted is kept in memory for that task only and is never saved.
- **Sharing:** the data goes only to your own Google account. It is never sold, shared, used for
  advertising or used to train AI.

StowLock's use of information received from Google APIs follows the
[Google API Services User Data Policy](https://developers.google.com/terms/api-services-user-data-policy),
including the Limited Use requirements.

## Deleting your data

To delete the copy for a drive, select the delete button next to it under "Google recovery" in the window, or use
`stowlock security google-delete` in Ubuntu's terminal. Removing StowLock from your
Google Drive settings deletes its hidden folder. You can withdraw access at any time in your
[Google Account](https://myaccount.google.com/connections).

## Changes and questions

Changes to this policy are published on this page. Ask questions through
[GitHub issues](https://github.com/agnibha11/StowLock/issues), and never post a password, recovery code or PSID there.

[Back to StowLock](index.html)
