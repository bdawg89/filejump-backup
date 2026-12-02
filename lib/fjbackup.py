"""Shared code for the FileJump Backup tools: CLI, syncs, Nautilus extension and panel icon.

Every machine-specific setting comes from config.ini (see load_config). Module-level names such as
HOME and REMOTE are filled in from it on import; tests point FILEJUMP_BACKUP_CONFIG at their own file.
"""
import configparser
import sys
import fcntl
import os
import re
import shutil
import sqlite3
import stat
import tempfile
import time
from datetime import datetime

VERSION = "1.0.0"

# Filled in by install.sh; a source checkout falls back to its own folders.
BINDIR = "@BINDIR@"
DATADIR = "@DATADIR@"
ICONDIR = "@ICONDIR@"
_HERE = os.path.dirname(os.path.realpath(__file__))
if BINDIR.startswith("@"):
    BINDIR = os.path.normpath(os.path.join(_HERE, "..", "bin"))
if DATADIR.startswith("@"):
    DATADIR = os.path.normpath(os.path.join(_HERE, "..", "data"))
if ICONDIR.startswith("@"):
    ICONDIR = os.path.join(DATADIR, "icons")

_XDG_CONFIG = os.environ.get("XDG_CONFIG_HOME") or os.path.expanduser("~/.config")
_XDG_STATE = os.environ.get("XDG_STATE_HOME") or os.path.expanduser("~/.local/state")
CONFIG_DIR = os.path.join(_XDG_CONFIG, "filejump-backup")
CONFIG_FILE = os.environ.get("FILEJUMP_BACKUP_CONFIG") or os.path.join(CONFIG_DIR, "config.ini")

NIGHTLY_UNIT, SYNC_UNIT = "filejump-nightly", "filejump-sync"
# Unit names used before this was packaged; the panel icon still watches them during an upgrade.
LEGACY_UNITS = ("rclone-backup", "rclone-backup-quick")

DEFAULTS = {
    "backup": {
        "provider": "rclone",
        "source": "~",
        "remote": "",
        "cloud_only": "",
        "archive": "",
        "never_delete": "",
        "excludes_file": os.path.join(CONFIG_DIR, "excludes.txt"),
        "keep_versions_days": "365",
        "detect_moves": "yes",
    },
    "schedule": {
        "nightly_time": "02:00",
        "quick_sync_minutes": "15",
        "nightly_wait_hours": "0",
    },
    "rclone": {
        "rclone": "rclone",
        "config_file": "",
        "password_command": "",
        "transfers": "8",
        "download_transfers": "8",
        "checkers": "16",
        "order_by": "size,mixed,50",
    },
    "app": {
        "cloud_name": "the cloud",
        "live_progress_port": "5590",
        "panel": "icon",
    },
    "paths": {
        "state_dir": os.path.join(_XDG_STATE, "filejump-backup"),
        "log_dir": os.path.join(_XDG_STATE, "filejump-backup", "logs"),
        "lock_file": "",
        "keep_logs_days": "30",
    },
}


class ConfigError(Exception):
    pass


def _path(value):
    return os.path.abspath(os.path.expanduser(os.path.expandvars(value))) if value else ""


def load_config(path=None):
    """Read config.ini into the module-level settings. Returns the ConfigParser."""
    global CONFIG_FILE, CONFIGURED, HOME, REMOTE, CLOUD_ONLY, ARCHIVE_ROOT, NEVER_DELETE, EXCLUDES_FILE
    global KEEP_VERSIONS_DAYS, NIGHTLY_TIME, QUICK_SYNC_MINUTES, NIGHTLY_WAIT_HOURS, RCLONE, RCLONE_CONFIG
    global PASSWORD_COMMAND, TRANSFERS, DOWNLOAD_TRANSFERS, CHECKERS, CLOUD_NAME, APP_NAME, RC_PORT, STATE_DIR, LOG_DIR
    global LOCKFILE, KEEP_LOGS_DAYS, MANIFEST, PAUSED_FILE, PROVIDER, _CLOUD, ORDER_BY, DETECT_MOVES, PANEL
    CONFIG_FILE = path or CONFIG_FILE
    cp = configparser.ConfigParser(interpolation=None)
    cp.read_dict(DEFAULTS)
    CONFIGURED = bool(cp.read(CONFIG_FILE, encoding="utf-8"))
    b, s, r, a, p = (cp[k] for k in ("backup", "schedule", "rclone", "app", "paths"))

    PROVIDER = b["provider"].strip() or "rclone"
    _CLOUD = None  # rebuilt for the new settings by cloud()
    HOME = _path(b["source"]).rstrip("/") or "/"
    REMOTE, CLOUD_ONLY, ARCHIVE_ROOT = b["remote"].strip(), b["cloud_only"].strip(), b["archive"].strip()
    NEVER_DELETE = [d.strip().strip("/") for d in b["never_delete"].split(",") if d.strip().strip("/")]
    EXCLUDES_FILE = _path(b["excludes_file"])
    KEEP_VERSIONS_DAYS = b.getint("keep_versions_days")
    DETECT_MOVES = b.getboolean("detect_moves")
    NIGHTLY_TIME = s["nightly_time"].strip()
    QUICK_SYNC_MINUTES = s.getint("quick_sync_minutes")
    NIGHTLY_WAIT_HOURS = s.getfloat("nightly_wait_hours")
    RCLONE = shutil.which(r["rclone"].strip()) or r["rclone"].strip()
    RCLONE_CONFIG = _path(r["config_file"].strip())
    PASSWORD_COMMAND = os.path.expanduser(r["password_command"].strip())
    TRANSFERS, CHECKERS = r.getint("transfers"), r.getint("checkers")
    DOWNLOAD_TRANSFERS = r.getint("download_transfers")
    ORDER_BY = r["order_by"].strip()
    CLOUD_NAME = a["cloud_name"].strip() or "the cloud"
    APP_NAME = "FileJump Backup"
    RC_PORT = a.getint("live_progress_port")
    PANEL = a["panel"].strip() or "icon"
    STATE_DIR, LOG_DIR = _path(p["state_dir"]), _path(p["log_dir"])
    LOCKFILE = _path(p["lock_file"]) or os.path.join(
        os.environ.get("XDG_RUNTIME_DIR") or tempfile.gettempdir(), f"filejump-backup-{os.getuid()}.lock")
    KEEP_LOGS_DAYS = p.getint("keep_logs_days")
    MANIFEST = os.path.join(STATE_DIR, "manifest.sqlite")
    PAUSED_FILE = os.path.join(STATE_DIR, "paused-until")
    return cp


def config_problems():
    """Human-readable problems with the loaded config (empty if it's usable)."""
    problems = []
    if not CONFIGURED:
        return [f"No config file at {CONFIG_FILE}. Run: filejump setup"]
    if not os.path.isdir(HOME) or HOME == "/":
        problems.append(f"source = {HOME} must be an existing folder (and not /).")
    try:
        problems += cloud().config_problems()
    except ValueError as e:  # unknown provider or backend
        problems.append(str(e))
    if len({REMOTE.rstrip("/"), CLOUD_ONLY.rstrip("/"), ARCHIVE_ROOT.rstrip("/")}) < 3:
        problems.append("remote, cloud_only and archive must be three different folders.")
    for a_name, a in (("remote", REMOTE), ("cloud_only", CLOUD_ONLY), ("archive", ARCHIVE_ROOT)):
        for b_name, b in (("remote", REMOTE), ("cloud_only", CLOUD_ONLY), ("archive", ARCHIVE_ROOT)):
            if a_name != b_name and a and b and b.startswith(a.rstrip("/") + "/"):
                problems.append(f"{b_name} can't be inside {a_name}.")
    if not re.fullmatch(r"([01]\d|2[0-3]):[0-5]\d", NIGHTLY_TIME):
        problems.append(f"nightly_time = {NIGHTLY_TIME!r} must be HH:MM (24-hour).")
    return problems


def cloud():
    """The storage backend for the configured cloud service (built by the fjcloud factory, then cached)."""
    global _CLOUD
    if _CLOUD is None:
        import fjcloud
        _CLOUD = fjcloud.create_backend(sys.modules[__name__])
    return _CLOUD


def save_config(values):
    """Set (section, key) -> value in config.ini (other settings are kept) and reload it."""
    cp = configparser.ConfigParser(interpolation=None)
    cp.read(CONFIG_FILE, encoding="utf-8")
    for (section, key), value in values.items():
        if not cp.has_section(section):
            cp.add_section(section)
        cp.set(section, key, str(value))
    os.makedirs(os.path.dirname(CONFIG_FILE), exist_ok=True)
    tmp = f"{CONFIG_FILE}.{os.getpid()}.tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        f.write("# FileJump Backup settings. See config.example.ini for what each one does.\n"
                "# Change them with the Settings window or `filejump setup`.\n\n")
        cp.write(f)
    os.replace(tmp, CONFIG_FILE)
    load_config()


load_config()

PLACEHOLDER_SUFFIX = ".cloud"
PLACEHOLDER_MAGIC = b"FILEJUMP-CLOUD-PLACEHOLDER 1\n"
FOLDER_MAGIC = b"FILEJUMP-CLOUD-FOLDER 1\n"  # a whole freed folder, as one shortcut


# ---------- rclone-style exclude rules ----------

def _glob_to_regex(glob):
    out, i = [], 0
    while i < len(glob):
        c = glob[i]
        if c == "\\" and i + 1 < len(glob):
            out.append(re.escape(glob[i + 1]))
            i += 2
            continue
        if glob.startswith("**", i):
            out.append(".*")
            i += 2
            continue
        if c == "*":
            out.append("[^/]*")
        elif c == "?":
            out.append("[^/]")
        elif c == "[" and "]" in glob[i + 1:]:
            j = glob.index("]", i + 1)
            out.append("[" + glob[i + 1:j].replace("\\", "\\\\") + "]")
            i = j + 1
            continue
        elif c == "{" and "}" in glob[i + 1:]:
            j = glob.index("}", i + 1)
            out.append("(?:" + "|".join(_glob_to_regex(p) for p in glob[i + 1:j].split(",")) + ")")
            i = j + 1
            continue
        else:
            out.append(re.escape(c))
        i += 1
    return "".join(out)


class Excludes:
    """The patterns in backup-excludes.txt, matched the way rclone matches them."""

    def __init__(self, path=None, lines=None):
        self.file_res, self.dir_res = [], []
        self.patterns = []  # (pattern, compiled regexes), for which_pattern()
        if lines is None:
            try:
                lines = open(path or EXCLUDES_FILE, encoding="utf-8").read().splitlines()
            except OSError:
                lines = []
        for line in list(lines) + builtin_excludes():
            p = line.strip()
            if not p or p[0] in "#;":
                continue
            prefix = "^" if p.startswith("/") else "(?:^|/)"
            body = p[1:] if p.startswith("/") else p
            before = len(self.file_res), len(self.dir_res)
            if body.endswith("/**"):
                self.dir_res.append(re.compile(prefix + _glob_to_regex(body[:-3]) + "$"))
            if body.endswith("/"):
                self.dir_res.append(re.compile(prefix + _glob_to_regex(body[:-1]) + "$"))
            else:
                self.file_res.append(re.compile(prefix + _glob_to_regex(body) + "$"))
            self.patterns.append((p, self.file_res[before[0]:], self.dir_res[before[1]:]))

    def dir_excluded(self, rel_dir):
        return any(r.search(rel_dir) for r in self.dir_res)

    def which_pattern(self, rel, is_dir=False):
        """The first exclude pattern that matches rel (a file, or a folder if is_dir), or None."""
        parts = rel.split("/")
        dirs = ["/".join(parts[:n]) for n in range(1, len(parts) + (1 if is_dir else 0))]
        for pattern, file_res, dir_res in self.patterns:
            if not is_dir and any(r.search(rel) for r in file_res):
                return pattern
            if any(r.search(d) for r in dir_res for d in dirs):
                return pattern
        return None

    def file_excluded(self, rel):
        if any(r.search(rel) for r in self.file_res):
            return True
        parts = rel.split("/")[:-1]
        return any(self.dir_excluded("/".join(parts[:n])) for n in range(1, len(parts) + 1))


def builtin_excludes():
    """The app's own logs and state are never backed up (they change during every backup), nor folders
    still being downloaded (their files are already in the cloud, and some are only partly here)."""
    out = []
    for d in (STATE_DIR, LOG_DIR):
        rel = rel_of(d)
        if rel:
            out.append(f"/{rel}/**")
    out += [f"/{glob_escape(rel)}/**" for rel in downloading_folders()]
    out += [f"/{glob_escape(rel)}/**" for rel, _fstype in other_mounts()]
    return out


# Mounted inside the home folder but not this computer's own disks: network shares, FUSE mounts (a cloud
# drive like ~/FileJump, sshfs, phones, rootless containers) and RAM disks. Backing these up would copy
# a whole cloud drive or server into the backup, or things that vanish at reboot. Ordinary disk
# partitions mounted in home (ext4, btrfs, xfs, ntfs, ...) are still backed up.
SKIP_FS_PREFIXES = ("fuse.",)
SKIP_FS = {"nfs", "nfs4", "cifs", "smb3", "smbfs", "9p", "afs", "ceph", "glusterfs", "davfs", "sshfs",
           "tmpfs", "ramfs", "overlay", "autofs"}
MOUNTINFO = "/proc/self/mountinfo"


def _unescape_mount(path):
    return re.sub(r"\\([0-7]{3})", lambda m: chr(int(m.group(1), 8)), path)


def other_mounts(mountinfo=None):
    """[(rel, filesystem type)] of mounts inside the home folder that aren't backed up (see SKIP_FS)."""
    try:
        lines = open(mountinfo or MOUNTINFO, encoding="utf-8", errors="surrogateescape").read().splitlines()
    except OSError:
        return []
    home = HOME.rstrip("/") + "/"
    out = {}
    for line in lines:
        left, _, right = line.partition(" - ")
        fields, rest = left.split(), right.split()
        if len(fields) < 5 or not rest:
            continue
        point, fstype = _unescape_mount(fields[4]), rest[0]
        if point.startswith(home) and (fstype.startswith(SKIP_FS_PREFIXES) or fstype in SKIP_FS):
            out[point[len(home):]] = fstype
    # Only the outermost one matters: everything below it is skipped with it.
    rels = sorted(out)
    return [(rel, out[rel]) for rel in rels if not any(rel.startswith(o + "/") for o in rels if o != rel)]


DOWNLOADING = "downloading-folders"


def downloading_folders():
    """Folders being brought back from a folder shortcut (Folder.cloud) that haven't finished.

    Listed while the download runs, and kept if it's stopped part way, until its shortcut is gone."""
    try:
        rels = open(os.path.join(STATE_DIR, DOWNLOADING), encoding="utf-8").read().splitlines()
    except OSError:
        return []
    return [rel for rel in rels if rel and os.path.exists(os.path.join(HOME, rel) + PLACEHOLDER_SUFFIX)]


def set_downloading(rel, on):
    rels = [r for r in downloading_folders() if r != rel] + ([rel] if on else [])
    os.makedirs(STATE_DIR, exist_ok=True)
    tmp = os.path.join(STATE_DIR, DOWNLOADING + ".tmp")
    with open(tmp, "w", encoding="utf-8") as f:
        f.write("".join(r + "\n" for r in rels))
    os.replace(tmp, os.path.join(STATE_DIR, DOWNLOADING))


def exclude_lines():
    try:
        lines = open(EXCLUDES_FILE, encoding="utf-8").read().splitlines()
    except OSError:
        lines = []
    return [ln.strip() for ln in lines if ln.strip() and ln.strip()[0] not in "#;"] + builtin_excludes()


def glob_escape(text):
    """Make a literal path safe to use as an rclone filter pattern."""
    return re.sub(r"([*?\[\]{}\\])", r"\\\1", text)


def exclude_pattern_for(path):
    """The exclude pattern for exactly this file or folder, or None if it's outside the source."""
    rel = rel_of(path)
    if rel is None:
        return None
    return f"/{glob_escape(rel)}/**" if os.path.isdir(path) and not os.path.islink(path) else f"/{glob_escape(rel)}"


def read_exclude_file():
    """All lines of the exclude list, comments included."""
    try:
        with open(EXCLUDES_FILE, encoding="utf-8") as f:
            return f.read().splitlines()
    except OSError:
        return []


def write_exclude_file(lines):
    os.makedirs(os.path.dirname(EXCLUDES_FILE), exist_ok=True)
    tmp = f"{EXCLUDES_FILE}.{os.getpid()}.tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        f.write("\n".join(lines).rstrip("\n") + "\n")
    os.replace(tmp, EXCLUDES_FILE)


# ---------- paths ----------

def rel_of(path):
    """Path relative to HOME, or None if it is outside HOME or can't go in an rclone file list."""
    path = os.path.abspath(path)
    if not path.startswith(HOME + "/") or "\n" in path:
        return None
    return path[len(HOME) + 1:]


def iter_files(paths, excludes):
    """Yield (abs, rel) for regular, non-excluded files in paths (folders are walked)."""
    for p in paths:
        rel = rel_of(p)
        if rel is None:
            continue
        if os.path.isdir(p) and not os.path.islink(p):
            for dirpath, dirnames, filenames in os.walk(p):
                drel = rel_of(dirpath)
                dirnames[:] = [d for d in dirnames if not excludes.dir_excluded(drel + "/" + d)]
                for name in filenames:
                    full = os.path.join(dirpath, name)
                    frel = drel + "/" + name
                    if "\n" not in name and is_regular(full) and not excludes.file_excluded(frel):
                        yield full, frel
        elif is_regular(p) and not excludes.file_excluded(rel):
            yield os.path.abspath(p), rel


def scan_source(excludes=None):
    """Yield (rel, stat) for every regular file under the source folder that gets backed up."""
    excludes = excludes or Excludes()
    for dirpath, dirnames, filenames in os.walk(HOME):
        drel = os.path.relpath(dirpath, HOME)
        drel = "" if drel == "." else drel + "/"
        dirnames[:] = [d for d in dirnames if not excludes.dir_excluded(drel + d)]
        for name in filenames:
            rel = drel + name
            try:
                st = os.lstat(os.path.join(dirpath, name))
            except OSError:
                continue
            if stat.S_ISREG(st.st_mode) and "\n" not in name and not excludes.file_excluded(rel):
                yield rel, st


def is_regular(path):
    try:
        return stat.S_ISREG(os.lstat(path).st_mode)
    except OSError:
        return False


# ---------- logs ----------

def log_path():
    return f"{LOG_DIR}/backup-{datetime.now():%F}.log"


def unit_names(kind):
    """systemd unit names (without suffix) that run backups: kind is "nightly" or "sync"."""
    return (NIGHTLY_UNIT, LEGACY_UNITS[0]) if kind == "nightly" else (SYNC_UNIT, LEGACY_UNITS[1])


# ---------- lock / pause ----------

def acquire_lock(timeout):
    """The sync lock (an fd), waiting up to timeout seconds; None = as long as it takes."""
    fd = os.open(LOCKFILE, os.O_WRONLY | os.O_CREAT, 0o644)
    if timeout is None:
        fcntl.flock(fd, fcntl.LOCK_EX)
        return fd
    deadline = time.monotonic() + timeout
    while True:
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            return fd
        except BlockingIOError:
            if time.monotonic() >= deadline:
                os.close(fd)
                return None
            time.sleep(1)


def paused_until():
    try:
        t = int(open(PAUSED_FILE).read().strip())
    except (OSError, ValueError):
        return None
    return t if t > time.time() else None


def write_state(name, text):
    os.makedirs(STATE_DIR, exist_ok=True)
    with open(f"{STATE_DIR}/{name}", "w") as f:
        f.write(text + "\n")


def read_time(name):
    """Epoch seconds from an ISO timestamp state file, or 0."""
    try:
        return datetime.fromisoformat(open(f"{STATE_DIR}/{name}").read().strip()).timestamp()
    except (OSError, ValueError):
        return 0


def now_iso():
    return datetime.now().astimezone().isoformat(timespec="seconds")


# ---------- manifest (what's in the cloud, for the badges) ----------

def build_manifest(out=None):
    """List everything in the backup into a fresh manifest. True on success; the old one is kept on failure."""
    import fjcloud
    out = out or MANIFEST
    tmp = out + ".tmp"
    os.makedirs(os.path.dirname(out), exist_ok=True)
    for stale in (tmp, tmp + "-journal"):  # a journal from an interrupted build would be replayed
        if os.path.exists(stale):
            os.remove(stale)
    db = sqlite3.connect(tmp)
    try:
        with db:
            db.execute("CREATE TABLE files (path TEXT PRIMARY KEY, size INTEGER NOT NULL) WITHOUT ROWID")
            db.executemany("INSERT OR REPLACE INTO files VALUES (?, ?)", cloud().iter_sizes(fjcloud.Area.BACKUP))
        ok = True
    except RuntimeError:
        ok = False
    finally:
        db.close()
    if not ok:
        for stale in (tmp, tmp + "-journal"):
            if os.path.exists(stale):
                os.remove(stale)
        return False
    os.replace(tmp, out)
    return True


def manifest_update(upsert=(), delete=()):
    """Patch the manifest after an upload/move; the nightly run rebuilds it from the remote anyway."""
    if not os.path.exists(MANIFEST):
        return
    db = sqlite3.connect(MANIFEST, timeout=30)
    try:
        with db:
            db.executemany("INSERT OR REPLACE INTO files VALUES (?, ?)", list(upsert))
            db.executemany("DELETE FROM files WHERE path = ?", [(r,) for r in delete])
    finally:
        db.close()


# ---------- online-only placeholders ----------

def _magic(path):
    if not path.endswith(PLACEHOLDER_SUFFIX):
        return None
    try:
        with open(path, "rb") as f:
            head = f.read(max(len(PLACEHOLDER_MAGIC), len(FOLDER_MAGIC)))
    except OSError:
        return None
    for magic in (PLACEHOLDER_MAGIC, FOLDER_MAGIC):
        if head.startswith(magic):
            return magic
    return None


def is_placeholder(path):
    """A .cloud placeholder: an online-only file, or a whole online-only folder."""
    return _magic(path) is not None


def is_folder_placeholder(path):
    return _magic(path) == FOLDER_MAGIC


def read_placeholder(path):
    fields = {}
    with open(path, encoding="utf-8", errors="replace") as f:
        f.readline()
        for line in f:
            key, sep, value = line.rstrip("\n").partition("=")
            if not sep:
                break
            fields[key] = value
    return fields["path"], int(fields["size"])


def write_placeholder(path, rel, size):
    with open(path, "wb") as f:
        f.write(PLACEHOLDER_MAGIC)
        f.write(f"path={rel}\nsize={size}\nfreed={now_iso()}\n\n".encode())
        f.write(f"This file is stored online only, in {CLOUD_NAME} ({CLOUD_ONLY}).\n"
                "Double-click it, or right-click > Always keep on this device, to download it.\n".encode())


def read_folder_placeholder(path):
    """{"path": folder rel when freed, "files": [(stored rel in cloud_only, size, rel inside the folder)],
    "dirs": [empty folders inside it]}"""
    out = {"path": "", "files": [], "dirs": []}
    section = None
    with open(path, encoding="utf-8", errors="surrogateescape") as f:
        f.readline()
        for line in f:
            line = line.rstrip("\n")
            if line in ("[files]", "[folders]"):
                section = line
            elif section == "[files]" and line:
                size, stored, inner = line.split("\t", 2)
                out["files"].append((stored, int(size), inner))
            elif section == "[folders]" and line:
                out["dirs"].append(line)
            elif section is None and line.startswith("path="):
                out["path"] = line[5:]
    return out


def write_folder_placeholder(path, rel, files, dirs):
    total = sum(size for _, size, _ in files)
    with open(path, "w", encoding="utf-8", errors="surrogateescape") as f:
        f.write(FOLDER_MAGIC.decode())
        f.write(f"path={rel}\nfiles={len(files)}\nsize={total}\nfreed={now_iso()}\n\n")
        f.write(f"This folder is stored online only, in {CLOUD_NAME} ({CLOUD_ONLY}): {len(files)} files, "
                f"{human_size(total)}.\nDouble-click it, or right-click > Always keep on this device, "
                "to download it again.\n\n[files]\n")
        f.writelines(f"{size}\t{stored}\t{inner}\n" for stored, size, inner in files)
        f.write("[folders]\n")
        f.writelines(f"{d}\n" for d in dirs)


def _folder_contents(path):
    """(files, dirs, problem) for a folder whose files should all be placeholders."""
    files, dirs = [], []
    for dirpath, dirnames, filenames in os.walk(path):
        inner_dir = os.path.relpath(dirpath, path)
        inner_dir = "" if inner_dir == "." else inner_dir + "/"
        for d in dirnames:
            if os.path.islink(os.path.join(dirpath, d)):
                return None, None, "it contains links to other folders"
        if dirpath != path and not dirnames and not filenames:
            dirs.append(inner_dir.rstrip("/"))
        for name in filenames:
            full, inner = os.path.join(dirpath, name), inner_dir + name
            if "\t" in inner or "\n" in inner:
                return None, None, "a name in it contains a tab or line break"
            if is_folder_placeholder(full):
                sub, prefix = read_folder_placeholder(full), inner[:-len(PLACEHOLDER_SUFFIX)]
                files += [(stored, size, f"{prefix}/{i}") for stored, size, i in sub["files"]]
                dirs += [f"{prefix}/{d}" for d in sub["dirs"]]
            elif is_placeholder(full):
                stored, size = read_placeholder(full)
                files.append((stored, size, inner[:-len(PLACEHOLDER_SUFFIX)]))
            else:
                return None, None, "not everything in it is online-only (some files are excluded or changed)"
    return files, dirs, None


def collapse_folder(path):
    """Replace a folder whose files are all online-only with one folder placeholder (FOLDER.cloud).

    Returns (placeholder path, None), or (None, reason) and leaves the folder as it was.
    """
    path = os.path.abspath(path).rstrip("/")
    rel = rel_of(path)
    if rel is None or not os.path.isdir(path) or os.path.islink(path):
        return None, "it isn't a folder in the backed-up folder"
    target = path + PLACEHOLDER_SUFFIX
    if os.path.lexists(target):
        return None, f"{os.path.basename(target)} already exists next to it"
    files, dirs, problem = _folder_contents(path)
    if problem:
        return None, problem
    if not files:
        return None, "there's nothing online-only in it"
    # Move it aside (atomic), check again that nothing new appeared, then replace it with the shortcut.
    aside = os.path.join(os.path.dirname(path), f".{os.path.basename(path)}.filejump-collapsing")
    os.rename(path, aside)
    again, _, problem = _folder_contents(aside)
    if problem or sorted(again) != sorted(files):
        os.rename(aside, path)
        return None, problem or "it changed while freeing up space"
    tmp = target + ".tmp"
    write_folder_placeholder(tmp, rel, files, dirs)
    os.replace(tmp, target)
    shutil.rmtree(aside)
    return target, None


# ---------- desktop notifications ----------

def notify(summary, body="", urgency=1, icon="filejump-tray-ok"):
    """Desktop notification over D-Bus; silently does nothing without a desktop session."""
    try:
        from gi.repository import Gio, GLib
        bus = Gio.bus_get_sync(Gio.BusType.SESSION, None)
        bus.call_sync("org.freedesktop.Notifications", "/org/freedesktop/Notifications",
                      "org.freedesktop.Notifications", "Notify",
                      GLib.Variant("(susssasa{sv}i)", (APP_NAME, 0, icon, summary, body, [],
                                                       {"urgency": GLib.Variant("y", urgency)}, -1)),
                      None, Gio.DBusCallFlags.NONE, 5000, None)
    except Exception:
        pass


def human_size(n):
    for unit in ("bytes", "KB", "MB", "GB", "TB"):
        if n < 1024 or unit == "TB":
            return f"{n:.0f} {unit}" if unit == "bytes" else f"{n:.1f} {unit}"
        n /= 1024
