import os
import sqlite3
import subprocess
import sys

from gi.repository import GLib, GObject, Nautilus

LIBDIR = "@LIBDIR@"
if LIBDIR.startswith("@"):  # running from a source checkout
    LIBDIR = os.path.join(os.path.dirname(os.path.realpath(__file__)), "..", "lib")
sys.path.insert(0, LIBDIR)
import fjbackup as fj  # noqa: E402
import fjfolders  # noqa: E402

CLI = os.path.join(fj.BINDIR, "filejump")
SYNCED, PENDING, CLOUD = "emblem-filejump-synced", "emblem-filejump-pending", "emblem-filejump-cloud"
MAX_TRACKED = 20000


class FileJumpBackup(GObject.GObject, Nautilus.InfoProvider, Nautilus.MenuProvider):
    """Badges and right-click menu. Works with Nautilus 43+ (API 4.0) and older (API 3.0)."""
    def __init__(self):
        super().__init__()
        self._db = None
        self._db_id = None
        self._excludes = None
        self._excludes_mtime = None
        self._tracked = {}
        self._folders_db = None
        self._folders_db_id = None
        self._live_pending = set()  # folders with a not-yet-backed-up file shown since the last folder status
        self._seen_manifest = self._status_id()
        GLib.timeout_add_seconds(3, self._refresh_if_manifest_changed)

    # ---------- what's on FileJump ----------

    @staticmethod
    def _manifest_id(path=None):
        try:
            st = os.stat(path or fj.MANIFEST)
            return st.st_ino, st.st_mtime_ns
        except OSError:
            return None

    def _status_id(self):
        return self._manifest_id(), self._manifest_id(fjfolders.path())

    def _folder_state(self, rel):
        """fjfolders state of a folder, or None if it isn't listed (yet)."""
        db_id = self._manifest_id(fjfolders.path())
        if db_id is None:
            return None
        try:
            if db_id != self._folders_db_id:
                if self._folders_db is not None:
                    self._folders_db.close()
                self._folders_db = sqlite3.connect(f"file:{fjfolders.path()}?mode=ro", uri=True)
                self._folders_db_id = db_id
            row = self._folders_db.execute("SELECT state FROM folders WHERE path = ?", (rel,)).fetchone()
        except sqlite3.Error:
            self._folders_db_id = None
            return None
        return row[0] if row else None

    def _remote_size(self, rel):
        db_id = self._manifest_id()
        if db_id is None:
            return None
        try:
            if db_id != self._db_id:
                if self._db is not None:
                    self._db.close()
                self._db = sqlite3.connect(f"file:{fj.MANIFEST}?mode=ro", uri=True)
                self._db_id = db_id
            row = self._db.execute("SELECT size FROM files WHERE path = ?", (rel,)).fetchone()
        except sqlite3.Error:
            self._db_id = None
            return None
        return row[0] if row else -1

    def _excluded(self, rel):
        try:
            mtime = os.stat(fj.EXCLUDES_FILE).st_mtime_ns
        except OSError:
            mtime = None
        if mtime != self._excludes_mtime:
            self._excludes, self._excludes_mtime = fj.Excludes(), mtime
        return self._excludes.file_excluded(rel)

    def _refresh_if_manifest_changed(self):
        current = self._status_id()
        if current != self._seen_manifest:
            if current[1] != self._seen_manifest[1]:
                self._live_pending.clear()  # the new folder status covers what we'd seen
            self._seen_manifest = current
            tracked, self._tracked = self._tracked, {}
            for info in tracked.values():
                info.invalidate_extension_info()
        return True

    # ---------- badges ----------

    def update_file_info(self, file):
        if not fj.CONFIGURED or file.get_uri_scheme() != "file":
            return
        path = file.get_location().get_path()
        rel = fj.rel_of(path) if path else None
        if rel is None:
            return
        if file.is_directory():
            self._folder_badge(file, path, rel)
            return
        if fj.is_placeholder(path):
            file.add_emblem(CLOUD)
            return
        if self._excluded(rel):
            return
        remote = self._remote_size(rel)
        if remote is None:  # no list of the backup yet
            return
        try:
            size = os.lstat(path).st_size
        except OSError:
            return
        # FileJump (WebDAV) keeps no modtimes or hashes, so size is what rclone itself compares.
        file.add_emblem(SYNCED if remote == size else PENDING)
        self._track(path, file)
        if remote != size:
            self._mark_folders_pending(rel)

    def _track(self, path, file):
        if len(self._tracked) >= MAX_TRACKED:
            self._tracked.pop(next(iter(self._tracked)))
        self._tracked[path] = file

    def _folder_badge(self, file, path, rel):
        self._excluded(rel)  # refreshes the cached rules if the exclude list changed
        if self._excludes.which_pattern(rel, is_dir=True):
            return
        state = fjfolders.PENDING if rel in self._live_pending else self._folder_state(rel)
        if state is None:  # no folder status yet, or nothing in it gets backed up
            return
        file.add_emblem({fjfolders.SYNCED: SYNCED, fjfolders.PENDING: PENDING, fjfolders.CLOUD: CLOUD}[state])
        self._track(path, file)

    def _mark_folders_pending(self, rel):
        """A file Nautilus is showing isn't backed up yet: show its folders as waiting too, right away."""
        folder = os.path.dirname(rel)
        while folder and folder not in self._live_pending:
            self._live_pending.add(folder)
            info = self._tracked.get(os.path.join(fj.HOME, folder))
            if info is not None:
                GLib.idle_add(lambda i=info: i.invalidate_extension_info() and False)
            folder = os.path.dirname(folder)

    # ---------- right-click menu ----------

    def get_file_items(self, *args):
        files = args[-1]  # Nautilus < 43 passes (window, files)
        paths = [f.get_location().get_path() for f in files if f.get_uri_scheme() == "file"]
        paths = [p for p in paths if p and fj.rel_of(p) is not None]
        if not fj.CONFIGURED or not paths or len(paths) != len(files):
            return []
        placeholders = [p for p in paths if fj.is_placeholder(p)]
        folders = [p for p in paths if os.path.isdir(p)]
        regular = [p for p in paths if p not in placeholders and p not in folders]

        items = []
        if placeholders or folders:
            items.append(self._item("keep", "Always keep on this device", "download", paths))
        if regular or folders:
            items.append(self._item("free", "Free up space", "free", paths))
            items.append(self._item("backup", "Back up now", "backup", paths))
        if len(regular) == 1 and len(paths) == 1:
            items.append(self._item("history", "Version history…", "history", paths))
        if not placeholders:
            excluded = [self._excluded_any(p) for p in paths]
            if not any(excluded):
                items.append(self._item("exclude", "Don't back up", "exclude", paths))
            elif all(excluded):
                items.append(self._item("include", "Back up again", "include", paths))
        return items

    def _excluded_any(self, path):
        rel = fj.rel_of(path)
        if rel is None:
            return False
        self._excluded(rel)  # refreshes the cached rules if the file changed
        return self._excludes.which_pattern(rel, is_dir=os.path.isdir(path)) is not None

    def _item(self, name, label, command, paths):
        item = Nautilus.MenuItem(name=f"FileJumpBackup::{name}", label=label)
        item.connect("activate", lambda _item: subprocess.Popen([CLI, command, *paths], start_new_session=True))
        return item
