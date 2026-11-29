"""Backup status of every folder, for the Nautilus badges.

Working this out when Nautilus asks would mean walking every file under a folder, so the sync jobs, which
already walk every file, record it in STATE_DIR/folders.sqlite instead:

    PENDING  something inside isn't backed up yet
    CLOUD    everything inside is online-only (freed up)
    SYNCED   otherwise

Only folders with at least one file that gets backed up are listed; the others get no badge.
"""
import os
import sqlite3

import fjbackup as fj

SYNCED, PENDING, CLOUD = 0, 1, 2


def path():
    return os.path.join(fj.STATE_DIR, "folders.sqlite")


class Tally:
    """Feed it every file the scan finds (add), then save() once the uploads are done."""

    def __init__(self):
        self.manifest = _open_manifest()
        self.per_dir = {}       # folder -> [files, online-only files] directly inside it
        self.not_backed_up = []  # (rel, size) of files the manifest didn't have at that size

    @property
    def usable(self):
        return self.manifest is not None

    def add(self, rel, size):
        folder = os.path.dirname(rel)
        counts = self.per_dir.get(folder)
        if counts is None:
            counts = self.per_dir[folder] = [0, 0]
        counts[0] += 1
        if rel.endswith(fj.PLACEHOLDER_SUFFIX) and fj.is_placeholder(os.path.join(fj.HOME, rel)):
            counts[1] += 1  # the file itself is in the cloud; the placeholder needn't be backed up first
            return
        row = self.manifest.execute("SELECT size FROM files WHERE path = ?", (rel,)).fetchone()
        if not row or row[0] != size:
            self.not_backed_up.append((rel, size))

    def save(self):
        """Write folders.sqlite, re-checking the not-yet-backed-up files against the manifest as it is now."""
        if not self.usable:
            return False
        self.manifest.close()
        now = _open_manifest()
        if now is None:
            return False
        try:
            pending = [rel for rel, size in self.not_backed_up
                       if (now.execute("SELECT size FROM files WHERE path = ?", (rel,)).fetchone() or (None,))[0] != size]
        finally:
            now.close()

        totals = {}  # folder -> [files, online-only files] in it and below
        for folder, (files, cloud) in self.per_dir.items():
            while folder:
                t = totals.get(folder)
                if t is None:
                    t = totals[folder] = [0, 0]
                t[0] += files
                t[1] += cloud
                folder = os.path.dirname(folder)
        pending_dirs = set()
        for rel in pending:
            folder = os.path.dirname(rel)
            while folder and folder not in pending_dirs:
                pending_dirs.add(folder)
                folder = os.path.dirname(folder)

        def state(folder, files, cloud):
            if folder in pending_dirs:
                return PENDING
            return CLOUD if cloud == files else SYNCED

        out = path()
        tmp = f"{out}.{os.getpid()}.tmp"
        os.makedirs(os.path.dirname(out), exist_ok=True)
        db = sqlite3.connect(tmp)
        try:
            with db:
                db.execute("CREATE TABLE folders (path TEXT PRIMARY KEY, state INTEGER NOT NULL) WITHOUT ROWID")
                db.executemany("INSERT INTO folders VALUES (?, ?)",
                               ((f, state(f, n, c)) for f, (n, c) in totals.items()))
        finally:
            db.close()
        os.replace(tmp, out)
        return True


def _open_manifest():
    if not os.path.exists(fj.MANIFEST):
        return None
    try:
        return sqlite3.connect(f"file:{fj.MANIFEST}?mode=ro", uri=True)
    except sqlite3.Error:
        return None


def refresh():
    """Recompute every folder's status now (a full scan, no uploads). Returns False without a manifest."""
    tally = Tally()
    if not tally.usable:
        return False
    for rel, st in fj.scan_source():
        tally.add(rel, st.st_size)
    return tally.save()
