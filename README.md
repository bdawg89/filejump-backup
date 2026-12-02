# FileJump Backup

OneDrive-style backup for Linux, built on [rclone](https://rclone.org). It backs up a folder (normally
your home folder) to **any rclone remote**: FileJump, Google Drive, Dropbox, S3, WebDAV, SFTP and so on.

- **Automatic:** changed files go up every 15 minutes, and a full backup runs every night.
- **Version history:** changed and deleted files are kept for a year (configurable). Restore with a right-click.
- **Free up space:** turn files into online-only `.cloud` placeholders; double-click one to get the file back.
- **Badges in Nautilus:** each file shows backed up, waiting to upload, or online only.
- **Panel icon** with a live **Activity** window showing what's uploading, how fast, and how long is left.
- **Never-delete folders:** e.g. deleting a photo from `~/Pictures` never deletes it from the backup.
- **Notifications** when a backup finishes or fails.
- **Settings window** for exclusions, never-delete folders, schedule, password and more; or right-click
  anything in Files and choose **Don't back up**.

Contents:
- [Requirements](#requirements)
- [Install](#install)
- [Everyday use](#everyday-use)
- [What gets backed up, and when](#what-gets-backed-up-and-when)
- [Where things are in the cloud](#where-things-are-in-the-cloud)
- [Configuration](#configuration)
- [Command line](#command-line)
- [Common tasks](#common-tasks)
- [Troubleshooting](#troubleshooting)
- [Security](#security)
- [How it works](#how-it-works)
- [Installed files](#installed-files)
- [Uninstall](#uninstall)
- [Limitations](#limitations)
- [Development](#development)

---

## Requirements

| | Needed for | Debian / Ubuntu | Fedora | Arch |
|---|---|---|---|---|
| **rclone 1.53+** | everything | `rclone` | `rclone` | `rclone` |
| **Python 3.9+** | everything | `python3` | `python3` | `python` |
| GnuPG | storing an encrypted rclone config's password | `gnupg` | `gnupg2` | `gnupg` |
| PyGObject + GTK 3 | panel icon, Activity window, notifications | `python3-gi gir1.2-gtk-3.0` | `python3-gobject gtk3` | `python-gobject gtk3` |
| Ayatana AppIndicator | panel icon | `gir1.2-ayatanaappindicator3-0.1` | `libayatana-appindicator-gtk3` | `libayatana-appindicator` |
| nautilus-python | badges and right-click menu | `python3-nautilus` | `nautilus-python` | `python-nautilus` |
| zenity | dialogs (confirmations, version list) | `zenity` | `zenity` | `zenity` |
| xdg-utils, shared-mime-info | opening `.cloud` files | `xdg-utils shared-mime-info` | same | same |

Also needed:
- **systemd** (user services), for the schedule.
- **A desktop:** the panel icon works on KDE, COSMIC, Cinnamon, MATE, Xfce and Budgie. On **GNOME**, install the
  *AppIndicator and KStatusNotifierItem Support* extension (Ubuntu has it by default).
- **Nautilus** (GNOME Files) for badges and the right-click menu. Other file managers still get everything else.

The installer checks all of this and prints the exact install command for your system.

Tested on Pop!_OS 24.04 (COSMIC). The installer and tests also run on Debian 12, Ubuntu 24.04, Fedora 41
and Arch.

---

## Install

1. **Set up rclone for your cloud storage** (skip if `rclone listremotes` already shows it):

   ```bash
   rclone config
   ```

   See [rclone's docs](https://rclone.org/docs/) for your provider. If you want your backup encrypted
   in the cloud, set up a [crypt remote](https://rclone.org/crypt/) on top and back up to that.

2. **Install**:

   ```bash
   ./install.sh --install-deps
   ```

   `--install-deps` installs missing packages with `sudo`; leave it out to just be told what's missing.
   Everything else installs into your home folder (`~/.local`); nothing system-wide is changed.

3. **Answer the setup questions.** Setup starts by itself. It asks:
   - which rclone remote to use, and the folder names on it;
   - which folder to back up (default: your home folder);
   - which folders should never have deletions copied to the backup;
   - how long to keep old versions, and when to run the nightly backup;
   - for an encrypted rclone config: the password, which it stores GPG-encrypted so backups can run
     while you're away.

   It then checks everything works and turns on the schedule. Run `filejump setup` again any time to
   change your answers.

4. **Restart Nautilus** (`nautilus -q`) to see the badges. The panel icon starts by itself, and at
   every login.

Options: `--no-gui` (servers: no panel icon, badges or dialogs), `--no-setup`, `--no-enable`,
`--prefix DIR`, `--yes`. **Upgrade** by running `./install.sh` again from a newer copy. Your config,
history and state are kept.

---

## Everyday use

### COSMIC panel applet

On COSMIC, the status can live in the top panel as a proper applet. Install with
`./install.sh --cosmic-applet`; it needs Rust, plus the development packages below.

- **The icon** shows the backup state. Clicking it opens a popup with:
  - the status and last sync time;
  - overall progress, and each file uploading with its own progress bar;
  - **Queued actions**, with **Cancel** on waiting ones;
  - recently synced files;
  - **Sync now**, **Pause 2 h / Resume**, **Settings** and **Log**.
- **Right-click it** for the menu the tray icon had:
  - Show activity…, Sync now;
  - Pause syncing for 2, 8 or 24 hours, or Resume;
  - Open my files, View backup log, Settings….
- **It replaces the tray icon** below, so you don't get two.
- **Switching:** `filejump panel icon` goes back to the tray icon, and `filejump panel applet` returns
  to the applet. The applet is added just left of the system tray; move it in Settings > Desktop >
  Panel.
- **Build packages:**
  - Debian/Ubuntu/Pop!_OS: `libxkbcommon-dev libfontconfig-dev libfreetype-dev libexpat1-dev pkgconf`
  - Fedora: `libxkbcommon-devel fontconfig-devel freetype-devel expat-devel`
  - Arch: `libxkbcommon fontconfig freetype2 expat`
- **The code** is in `applet/`, built from System76's COSMIC applet template on libcosmic. It gets its
  data from `filejump watch`, which prints the status as JSON every 2 seconds.

### Panel icon

The icon shows one of four states: **backed up**, **syncing**, **paused**, or **error** (the last sync
failed, and nothing has succeeded since). Its menu:

- **Status line:** e.g. "Uploading 2 files · 92% · 5 h left". Click it for the Activity window.
- **Last synced …**
- **Show activity…**
- **Sync now:** uploads changed files now, and ends a pause.
- **Pause syncing:** for 2, 8 or 24 hours. Pausing also skips the nightly backup.
- **Resume syncing:** ends the pause and syncs now.
- **Open my files** and **View backup log**.

### Settings

Open **Settings…** from the panel icon or the Activity window, or **FileJump Backup Settings** from
your app launcher. It has five tabs:

| Tab | What you can change |
|---|---|
| **General** | The folder to back up; the rclone remote and the backup, versions and online-only folders on it; the name used in messages; the never-delete folders |
| **Exclusions** | What's never uploaded. **Exclude a folder…**, **Exclude a file…**, **Add a pattern…** (with examples), **Remove**. Type any path under **Check a file or folder** to see whether it's backed up and which rule excludes it. |
| **Schedule** | Nightly backup time, how often changed files upload, how long the nightly waits for a running sync, how long versions and logs are kept |
| **Password & account** | Whether the stored rclone config password works, and a place to store a new one (see below); **Open rclone config in a terminal** to change your cloud login or add a remote; **Test the saved settings** (runs `filejump check`) |
| **Advanced** | Files uploaded and checked at once, the live-progress port, the rclone program and config file, and where the exclude list, state and logs live |

**Save** applies the changes and updates the timers if the schedule changed. Settings that don't
make sense (for example, no remote) are refused, and your config is left as it was.

**Storing the rclone config password:**
1. Type the password twice and click **Check and store**.
2. rclone checks that the password actually unlocks your config. A wrong one is never stored.
3. It's kept GPG-encrypted, and backups use it straight away.

Do this again after changing the password in rclone.

### The queue

Everything the backup does is a **job** in one queue, run by a small background service
(`filejump-worker.service`):
- **Right-click actions:** Back up now, Free up space, Always keep on this device / double-click, and
  Restore.
- **The 15-minute sync.**
- **The nightly steps:** the full check, then refreshing the badge list and folder badges, removing
  old versions and tidying logs.

The timers only add jobs.

- **Questions come first.** "Free up 2 GB?" or which version to restore is asked when you click, so
  nothing interrupts you later.
- **Jobs run side by side when they don't touch the same files,** up to 3 at once:
  - a right-click action on other files runs straight away, even during a long upload;
  - an action on files a sync is working on waits for it, with one notification;
  - the nightly full check touches everything, so other jobs wait for it.
- **Order is kept:** a later job on the same files never overtakes an earlier one, and the nightly
  steps run one after another (old versions are only removed after a successful full check).
- **Pause syncing pauses the whole queue.** Nothing new starts until you resume, though folder badges
  still update.
- **Where to see it:** the Activity window and the COSMIC applet list what's running and waiting. Use
  **Stop** on a running job (it stops rclone mid-transfer) and **Cancel** on a waiting one. In a terminal:
  - `filejump queue` shows what's queued, running and recently finished;
  - `filejump cancel ID` cancels or stops a job;
  - add `--wait` to `filejump backup/free/download` to wait and print how it went.
- **Problems** come as a notification. The Activity window and applet list **Recently finished** jobs:
  yours, and any automatic job that failed.
- **Failed uploads are retried** after 5, 15 and 60 minutes. Only if they still fail does the icon show
  an error.
- **After a crash or restart,** a job that was interrupted runs again. Every job is safe to repeat.
- **Don't back up / Back up again** only edit the exclude list, so they don't queue.

### Activity window

Open it from the panel menu, or **FileJump Backup** in your app launcher. It shows:
- overall progress, speed and time left;
- every file uploading now, with its own progress bar;
- the last 40 files synced, or why one failed. Click a file to show it in Nautilus.

### Badges (Nautilus)

| Badge | On a file | On a folder |
|---|---|---|
| Green tick | Backed up: the cloud has this file at the same size | Everything in it is backed up |
| Blue arrows | Waiting to upload: new or changed since the last upload | Something in it is waiting to upload |
| Cloud | Online only: double-click to download (also on a folder shortcut) | Everything in it is online-only |
| none | Excluded on purpose, or the backup hasn't been listed yet | Excluded, empty, or not checked yet |

**Folder badges:**
- **Where they come from:** the 15-minute sync and the nightly backup work them out while scanning (they
  already look at every file), and save them in `folders.sqlite` in the state folder.
- **They react straight away:** when Files shows a file waiting to upload, the folders above it switch to
  waiting at once. Right-click actions start a sync so their folders catch up within seconds.
- **While syncing is paused:** nothing uploads, but the 15-minute run still updates the folder badges.

### Right-click menu (Nautilus)

| Item | What it does |
|---|---|
| **Back up now** | Uploads the selected files or folders immediately |
| **Free up space** | Moves them to the cloud and leaves small `name.cloud` placeholders; a whole folder becomes one shortcut |
| **Always keep on this device** | Downloads online-only files back (placeholders, or whole folders) |
| **Version history…** | One file: lists older versions. Pick one and click **Restore**. |
| **Don't back up** / **Back up again** | Adds or removes an exclusion for exactly these files or folders |

### COSMIC Files

COSMIC Files can't show badges yet; there's an open request for it,
[pop-os/cosmic-files#1935](https://github.com/pop-os/cosmic-files/issues/1935).

It does have custom right-click actions, so the installer adds ours there:
- **Back up now**, **Free up space**, **Always keep on this device**, **Version history…** (files),
  **Don't back up** and **Back up again**.
- COSMIC Files can't yet show actions only for certain files, so they appear for everything. On the
  wrong kind of item, an action just says so (for example "There are no online-only files here").
- Your own actions in `~/.config/cosmic/com.system76.CosmicFiles/v1/context_actions` are kept.
  `filejump cosmic-files remove` takes ours out again, and so does the uninstaller.
- Double-clicking a `.cloud` placeholder works in COSMIC Files too.

**Placeholders (`.cloud`)** are tiny files.
- You can move and rename them; the file downloads to wherever the placeholder is, under its new name.
- A download won't overwrite a different file with the same name.
- Deleting a placeholder leaves the file in online-only storage (`cloud_only`).

**Freeing a whole folder** replaces it with one shortcut, `Folder.cloud`, shown with a folder-and-cloud icon:
- **To get it back:** double-click it, or right-click > **Always keep on this device**. The whole
  folder downloads back to where it was, empty subfolders included, and opens.
- **What it lists:** every file and where it is in online-only storage, so files freed earlier, or
  renamed, come back to the right place.
- **When it stays a folder:** if something in it can't go online-only (excluded files, or files that
  changed meanwhile). Then each freed file gets its own placeholder as above.
- **If part of a download fails:** the folder comes back with a placeholder for each missing file, so
  you can retry those.

**Restoring a version** replaces the file on your computer. The current version is saved to the history
first, so a restore can be undone.

---

## What gets backed up, and when

| When | What happens |
|---|---|
| **Every 15 minutes** (`quick_sync_minutes`) | Files **created or changed** since the last run are uploaded; moved files are moved in the cloud; **deleted** files go to version history |
| **Nightly at 02:00** (`nightly_time`) | Full sync: uploads changes, and moves files you deleted out of the backup into the version history. Then lists the backup for the badges and drops versions older than `keep_versions_days`. If the computer was off, it runs at the next start-up. |
| **Back up now** | Right away |

- **Never-delete folders** (`never_delete`, e.g. `Pictures, Documents`): deleting a file there never
  removes it from the backup. Everywhere else, the nightly sync moves deleted files into the version
  history, where they stay for `keep_versions_days`.
- **Excluded** files are never uploaded. The list is in `~/.config/filejump-backup/excludes.txt`, using
  [rclone filter patterns](https://rclone.org/filtering/): `/foo/**` is a folder at the top,
  `foo/**` is any folder named foo, and `*.iso` matches by name. The default excludes:
  - caches, `node_modules` and `__pycache__`
  - Flatpak and Snap data
  - the Trash
  - virtual machines
  - browser caches
  - Steam games

  The app's own logs and state are always excluded. So are drives mounted inside your home folder
  from elsewhere: network shares (NFS, SMB), FUSE mounts such as a cloud drive mounted with
  `rclone mount`, sshfs or a phone, and RAM disks. Disk partitions mounted in home are still backed up.
- **One sync at a time.** A 15-minute sync that comes due while another sync runs is skipped. The
  nightly backup waits for a running sync and then runs. Set `nightly_wait_hours` to make it give up
  after that many hours and skip the night instead (0, the default, means as long as it takes).
- **Right-click actions never fail because a backup is running.** They go into a queue (below).

---

## Where things are in the cloud

| Setting | Default folder | Contents |
|---|---|---|
| `remote` | `Backup_<computer>` | Your files, as of the last sync |
| `archive` | `Backup_<computer>_Versions/YYYY-MM-DD/` | Versions replaced or deleted on that day; Version history reads these |
| `cloud_only` | `Backup_<computer>_OnlineOnly` | Files made online-only (they're no longer in `remote`) |

Several computers can share one remote. Each gets its own folders.

Which service you use is the `provider` setting:
- **`filejump`:** FileJump, over WebDAV.
- **`rclone`:** any rclone remote; this is the default.

Change it in Settings > General > **Cloud service**, or with `filejump setup`.

---

## Configuration

`~/.config/filejump-backup/config.ini`. `filejump setup` writes it. Every setting is explained in
[`data/config.example.ini`](data/config.example.ini), installed as
`~/.local/share/filejump-backup/config.example.ini`. After changing the `[schedule]`, run
`filejump install-units`. Check your changes with `filejump check`.

Exclude list: `~/.config/filejump-backup/excludes.txt`. It applies on the next sync.

---

## Command line

```bash
filejump setup                 # create or change the config
filejump check                 # check config, rclone, password, remote and timers
filejump status                # syncing on/paused, last success, last failure
filejump sync-now              # upload changed files now (ends a pause)
filejump pause 8               # pause for 8 hours
filejump resume
filejump backup PATH...        # back up these now
filejump free PATH...          # make online-only
filejump download PATH...      # bring online-only files back
filejump open FILE.cloud       # download and open
filejump history FILE          # version history / restore
filejump queue                 # actions waiting to run (filejump queue cancel ID)
filejump exclude PATH...       # stop backing these up
filejump include PATH...       # back them up again
filejump install-units         # rewrite and turn on the timers from the config
filejump-tray --activity       # the Activity window
filejump-tray --settings       # the Settings window
```

Run a backup yourself:

```bash
systemctl --user start filejump-nightly.service
```

```bash
systemctl --user start filejump-sync.service
```

---

## Common tasks

**Get back a deleted file.** In a never-delete folder it's still in the backup. Otherwise it's in
`<archive>/<date it was deleted>/…`. Copy it back:

```bash
rclone copy "mycloud:Backup_laptop_Versions/2026-11-20/Projects/notes.txt" ~/Projects/
```

(For an encrypted rclone config, first export the password command from your `config.ini`:
`export RCLONE_PASSWORD_COMMAND="…"`.)

**Restore everything onto a new computer.** Install rclone and set up the same remote, then:

```bash
rclone copy mycloud:Backup_laptop ~ --progress
```

```bash
rclone copy mycloud:Backup_laptop_OnlineOnly ~ --progress
```

Keep your rclone config password (and the crypt password, if you use crypt) somewhere other than this
computer, e.g. a password manager. The stored copy can only be unlocked on this computer.

**Change the rclone config password.**
1. In Settings, go to **Password & account**.
2. Click **Open rclone config in a terminal** and choose *Set configuration password*.
3. Back in Settings, type the new password under **rclone config password** and click
   **Check and store**.

Or run `filejump setup` in a terminal.

**Stop everything for a while.** Use the panel icon's **Pause**, or:

```bash
systemctl --user disable --now filejump-nightly.timer filejump-sync.timer
```

Turn it back on with `filejump install-units`.

---

## Troubleshooting

**Run the checklist first:**

```bash
filejump check
```

**What did the timers do?**

```bash
systemctl --user list-timers 'filejump-*'
```

```bash
journalctl --user -u filejump-nightly -u filejump-sync --since today
```

**Logs:** `~/.local/state/filejump-backup/logs/backup-YYYY-MM-DD.log`, kept for `keep_logs_days`.
Search them for `ERROR`.

**Panel icon shows an error.** Open **View backup log**. A file that changes or disappears while it's
uploading (browser profiles, app databases) doesn't count as a failure; the next sync picks it up. Real
failures are usually the network or the provider, and the next sync retries.

**No panel icon.**
- Run `filejump-tray` in a terminal to see why.
- On GNOME, install the AppIndicator extension.
- Elsewhere, make sure your panel has a tray / status area applet.

**No badges.**
- Restart Nautilus with `nautilus -q`.
- Badges appear after the first nightly backup has listed the cloud. To list it now, run
  `systemctl --user start filejump-nightly.service`.
- Check nautilus-python is installed: `filejump check`.

**The Activity window says details come from the log.** Live progress couldn't start for that sync,
usually because something else is using port 5590. Change `live_progress_port`. Backups work either way.

**"Couldn't decrypt" / rclone asks for a password.** The stored password no longer matches. Run
`filejump setup` and store it again.

---

## Security

- **Your backup is only as private as the remote.** Use an rclone [crypt](https://rclone.org/crypt/)
  remote for end-to-end encryption.
- **Your home folder includes secrets:** `~/.ssh`, `~/.gnupg`, browser profiles, and `rclone.conf`.
  With the defaults, they're backed up, along with the GPG key and the encrypted rclone password that
  key unlocks. So anyone who can read the backup can unlock your rclone config. Either use crypt, or add
  `/.gnupg/**` and `/.config/rclone/**` to the excludes.
- **The stored rclone password** is encrypted to a dedicated GPG key with no passphrase, so backups can
  run unattended. Anyone logged in as you on this computer can decrypt it. That's the same as the access
  rclone itself needs.
- **Live progress** uses rclone's remote control on `127.0.0.1`, only while a transfer is running.
  - Each transfer gets a new random password. It's passed to rclone in its environment and to the
    Activity window in a file in your private runtime folder (`$XDG_RUNTIME_DIR`), deleted when the
    transfer ends.
  - Any local user can listen on a `127.0.0.1` port, so the window only sends the password after
    checking in `/proc` that the listening socket belongs to you and to the rclone process that run
    started.
  - If someone else holds the port, the transfer runs without live progress.
- **No root:** everything runs as your user.

---

## How it works

**Cloud services** sit behind one interface (`lib/fjcloud/`), in two pluggable layers:

- A **storage backend** moves files. The interface is `StorageBackend` in `base.py`. The built-in
  `RcloneBackend` (`rclone_backend.py`) does it with rclone.
- A **provider** is the service itself (`providers.py`). The built-in ones are **FileJump** and
  **Any rclone remote**. A provider says which backend reaches the service, what the service can do
  (for example, FileJump keeps no modification times or checksums), and how to set up an account.

The factory (`registry.py`) builds the right backend from `provider` in `config.ini`. The rest of the
app only calls the backend's operations, such as upload, mirror, move, download, sizes and prune, and
never runs rclone itself.


- **Comparing files:** rclone compares by size, plus modification time and checksums where the remote
  supports them. The badges and the 15-minute sync compare by size, which works on every remote. A
  same-size edit is caught by the nightly sync on remotes with modification times or hashes.
- **15-minute sync** (`filejump-sync`):
  1. Walks the source, skipping excluded folders, for files whose modified *or* changed time is newer
     than the last run. The changed time catches copies that keep an old date.
  2. Uploads just those with `rclone copy --files-from-raw --no-traverse`.
  3. If rclone reports errors, checks the remote. A file only counts as failed if it didn't change.
- **Nightly** (`filejump-nightly`):
  1. `rclone sync --backup-dir <archive>/<date>`, skipping never-delete folders.
  2. `rclone copy` for the never-delete folders.
  3. Streams `rclone lsf -R` into `manifest.sqlite`.
  4. Deletes archive versions older than `keep_versions_days`.
- **The queue** (`lib/fjqueue.py` scheduler, `lib/fjjobs.py` kinds, `lib/fjsync.py` automatic jobs):
  - Jobs are JSON files in `STATE_DIR/queue`; finished ones go to `queue/history`.
  - Each job **claims** what it touches: paths, a cloud area (e.g. versions) or "everything". The worker
    starts jobs, each as its own process (`filejump run-job ID`), whenever their claims don't conflict
    with running or earlier waiting jobs.
  - A sync claims everything while it scans, then only the files it moves, deletes and uploads.
  - The nightly group links its steps with `after` / `after_ok`.
- **Free up space:**
  1. Uploads anything missing.
  2. Moves files server-side from `remote` to `cloud_only` and checks their sizes there.
  3. Replaces each local file with a placeholder, unless it changed meanwhile.

  Download reverses this. Placeholders have a `FILEJUMP-CLOUD-PLACEHOLDER` header and their own file
  type (`application/x-filejump-cloud`), which opens with `filejump open`.
- **Live progress:** uploads run with rclone's remote control on `127.0.0.1:<live_progress_port>`, with
  a password made for that run (see [Security](#security)). The Activity window polls `core/stats` every
  second. Without it, the window reads rclone's progress lines from the log.

**Speed.** Many services cap each connection's speed; FileJump gives each upload a few hundred KB/s.
So the speed comes from three things:

- **Many uploads at once** (`transfers`):
  - **FileJump:** 50 at once fills about 100 Mbit/s.
  - **Faster connection:** raise it in Settings > Advanced; 100 is a good start.
  - **If the service pushes back:** lower it again. The backup log then shows `429` or "too many requests".
- **Fewer downloads at once** (`download_transfers`, default 8): bringing back online-only files uses
  its own, lower limit. With dozens of big downloads at once, FileJump's connections can stall at a few
  bytes a second.
  - **Free space is checked first:** a download that wouldn't leave at least 2 GB free isn't started;
    it says how much it needs and how much to free up.
  - **A stopped folder download:** download the `Folder.cloud` shortcut again and it carries on into the
    folder; files already here aren't fetched again. Until it finishes, the folder isn't backed up.
- **Biggest files first** (`order_by = size,mixed,50`): half the upload slots take the largest files,
  so a 9 GB video starts at the beginning instead of crawling alone at the end.
  - **The limit:** one big file can't go faster than one connection. Over WebDAV, rclone can't split it.
- **Not uploading moved files** (`detect_moves`): when a file of 1 MB or more disappears from one place
  and a file with the same name and size appears somewhere else, the cloud copy is moved instead of
  uploading again.
  - **When it doesn't match:** two candidates with the same name and size, or small files. They're uploaded as usual.
  - **Out of a never-delete folder:** the cloud copy is copied rather than moved, so the backup keeps it there.

**Provider-specific notes:**
- **Server-side moves:** Free up space and Download move files on the server. On remotes without
  server-side move (some WebDAV and SFTP setups), rclone downloads and re-uploads instead, which is slower.
- **Version history and Free up space** need `archive`, `cloud_only` and `remote` on the same remote.

---

## Installed files

| Path | What |
|---|---|
| `~/.local/bin/filejump` | CLI; also what the menu and placeholders run |
| `~/.local/bin/filejump-sync`, `filejump-nightly` | The two backup jobs |
| `~/.local/bin/filejump-tray` | Panel icon and Activity window |
| `~/.local/bin/cosmic-applet-filejump` | COSMIC panel applet (with `--cosmic-applet`) |
| `~/.local/lib/filejump-backup/` | Shared code (`fjbackup.py`, `fjactivity.py`, `fjsettings.py`) and the cloud-service package `fjcloud/` |
| `~/.local/share/nautilus-python/extensions/filejump_backup.py` | Nautilus badges and menu |
| `~/.local/share/filejump-backup/` | Default excludes, example config, this README, the list of installed files |
| `~/.local/share/{icons,mime,applications}/…` | Icons, the `.cloud` file type, launchers |
| `~/.config/systemd/user/filejump-{nightly,sync}.{service,timer}` | Schedule (written by `filejump install-units`) |
| `~/.config/autostart/filejump-tray.desktop` | Starts the panel icon at login |
| `~/.config/filejump-backup/` | `config.ini`, `excludes.txt`, `rclone-pass.gpg` |
| `~/.local/state/filejump-backup/` | `manifest.sqlite` (what's in the cloud), `folders.sqlite` (folder badges), last success/failure, pause; `logs/` |

---

## Uninstall

```bash
./uninstall.sh
```

This removes the app and its timers. It keeps your config, logs and state; add `--purge` to delete
those too. **Your cloud backup is never touched.**

---

## Limitations

- **Deletes** reach the backup within 15 minutes (to version history). Two exceptions wait for the
  nightly check, so a briefly missing folder (an unplugged drive, a folder being moved) isn't treated
  as deleted:
  - more than 500 deletions at once;
  - every file of a top-level folder that has disappeared.
- **Moves and renames:** files of 1 MB or more are moved in the cloud within a sync. Smaller ones are
  uploaded again at the new path, and the old copy goes to version history.
- **Not instant:** it checks every few minutes rather than watching every folder, because large home
  folders exceed Linux's file-watch limit.
- **Remotes without modification times or hashes** (e.g. some WebDAV services) can't notice an edit
  that leaves a file exactly the same size.
- **Interrupted uploads restart from the beginning** on most remotes.
- **Badges need Nautilus.** COSMIC Files gets the right-click actions but no badges (see above).
  Dolphin, Nemo and Thunar get neither.
- **Online-only files** are in `cloud_only`, outside the version history, until you download them again.

---

## Adding a cloud service

**If rclone already supports the service** (most do), you only need a provider. Add it to
`lib/fjcloud/providers.py`:

```python
@register_provider
class GoogleDrive(Provider):
    name = "gdrive"                    # what goes in config.ini: provider = gdrive
    display_name = "Google Drive"
    backend = "rclone"                 # reached through rclone
    order = 20                         # position in the setup/Settings list
    capability_overrides = {}          # e.g. {"modtimes": False} if the service can't keep them
    setup_help = "Create the remote with `rclone config`: storage: drive, then sign in in the browser."

    def matches(self, kind):           # which existing rclone remotes look like this service
        return kind == "drive"

    def backend_options(self):         # extra rclone flags for this service's transfers
        return ["--drive-chunk-size", "64M"]
```

It then appears in `filejump setup` and in Settings > General > Cloud service.

**If the service needs its own API or SDK instead of rclone**, also write a backend:

1. Add a module in `lib/fjcloud/` with a `StorageBackend` subclass decorated with `@register_backend("name")`.
2. Implement every abstract method in `base.py`. Python refuses to create a backend that's missing one.
3. Optionally:
   - `check`, `config_problems`, `setup_problems`, `accounts`;
   - `live_progress`, `log_progress` and `recent` for the Activity window;
   - the `PasswordProtected` mixin, if account details need a stored password.
4. Import the module in `lib/fjcloud/__init__.py`, and point a provider at it with `backend = "name"`.

**Tests:**
- `tests/fake_backend.py` is a complete example backend. `python3 tests/test_e2e.py --backend fake`
  runs every scenario through it.
- `tests/test_factory.py` shows the smallest possible one.

## Development

```bash
python3 tests/test_e2e.py
```

```bash
python3 tests/test_e2e.py --backend fake
```

```bash
python3 tests/test_factory.py
```

```bash
python3 tests/test_rc.py
```

```bash
python3 tests/test_nautilus.py
```

```bash
python3 tests/test_cosmic.py
```

```bash
python3 tests/test_queue.py
```

```bash
python3 tests/test_settings.py
```

```bash
tests/test_install.sh
```

```bash
tests/test_distros.sh
```

1. **`test_e2e.py`** is the end-to-end test. It uses local folders as the "remote" and needs only
   Python and rclone.
   With `--backend fake` it runs everything through a pure-Python test backend instead of rclone,
   which proves the app reaches the cloud only through the backend interface.
2. **`test_factory.py`** checks provider and backend registration, the error messages, switching
   service, and that a new minimal backend plugs in.
3. **`test_rc.py`** checks that live progress only ever sends its password to the rclone process a
   run started: never to another program holding the port, and never when nothing is running.
4. **`test_nautilus.py`** drives the Nautilus extension through a stand-in for Nautilus: file and folder
   badges, folders reacting to a new file straight away, and the right-click menu.
5. **`test_cosmic.py`** checks the COSMIC Files actions: your own actions kept, ours refreshed without
   duplicates, removed cleanly, and an unreadable file left alone.
6. **`test_queue.py`** checks the queue's rules: what may run while a sync works, order, cancelling,
   being told once, one runner at a time, and a crashed sync not blocking it.
7. **`test_settings.py`** covers the Settings window (skipped without a display), `exclude`/`include`,
   and password storage with a throwaway GPG keyring.
8. **`test_install.sh`** installs into a throwaway home folder, checks the result, upgrades, then
   uninstalls.
9. **`test_distros.sh`** runs these in Debian, Ubuntu, Fedora and Arch containers. It needs Docker.

All code runs straight from a checkout too: `bin/filejump check`.
