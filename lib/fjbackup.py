"""Shared code for the FileJump Backup tools: CLI, syncs, Nautilus extension and panel icon.

Every machine-specific setting comes from config.ini (see load_config). Module-level names such as
HOME and REMOTE are filled in from it on import; tests point FILEJUMP_BACKUP_CONFIG at their own file.
"""
import base64
import configparser
import fcntl
import json
import os
import re
import secrets
import shutil
import socket
import sqlite3
import stat
import subprocess
import tempfile
import time
import urllib.request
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
        "source": "~",
        "remote": "",
        "cloud_only": "",
        "archive": "",
        "never_delete": "",
        "excludes_file": os.path.join(CONFIG_DIR, "excludes.txt"),
        "keep_versions_days": "365",
    },
    "schedule": {
        "nightly_time": "02:00",
        "quick_sync_minutes": "15",
        "nightly_wait_hours": "2",
    },
    "rclone": {
        "rclone": "rclone",
        "config_file": "",
        "password_command": "",
        "transfers": "8",
        "checkers": "16",
    },
    "app": {
        "cloud_name": "the cloud",
        "live_progress_port": "5590",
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
    global PASSWORD_COMMAND, TRANSFERS, CHECKERS, CLOUD_NAME, APP_NAME, RC_PORT, STATE_DIR, LOG_DIR
    global LOCKFILE, KEEP_LOGS_DAYS, MANIFEST, PAUSED_FILE, RC_TOKEN_FILE
    CONFIG_FILE = path or CONFIG_FILE
    cp = configparser.ConfigParser(interpolation=None)
    cp.read_dict(DEFAULTS)
    CONFIGURED = bool(cp.read(CONFIG_FILE, encoding="utf-8"))
    b, s, r, a, p = (cp[k] for k in ("backup", "schedule", "rclone", "app", "paths"))

    HOME = _path(b["source"]).rstrip("/") or "/"
    REMOTE, CLOUD_ONLY, ARCHIVE_ROOT = b["remote"].strip(), b["cloud_only"].strip(), b["archive"].strip()
    NEVER_DELETE = [d.strip().strip("/") for d in b["never_delete"].split(",") if d.strip().strip("/")]
    EXCLUDES_FILE = _path(b["excludes_file"])
    KEEP_VERSIONS_DAYS = b.getint("keep_versions_days")
    NIGHTLY_TIME = s["nightly_time"].strip()
    QUICK_SYNC_MINUTES = s.getint("quick_sync_minutes")
    NIGHTLY_WAIT_HOURS = s.getfloat("nightly_wait_hours")
    RCLONE = shutil.which(r["rclone"].strip()) or r["rclone"].strip()
    RCLONE_CONFIG = _path(r["config_file"].strip())
    PASSWORD_COMMAND = os.path.expanduser(r["password_command"].strip())
    TRANSFERS, CHECKERS = r.getint("transfers"), r.getint("checkers")
    CLOUD_NAME = a["cloud_name"].strip() or "the cloud"
    APP_NAME = "FileJump Backup"
    RC_PORT = a.getint("live_progress_port")
    STATE_DIR, LOG_DIR = _path(p["state_dir"]), _path(p["log_dir"])
    LOCKFILE = _path(p["lock_file"]) or os.path.join(
        os.environ.get("XDG_RUNTIME_DIR") or tempfile.gettempdir(), f"filejump-backup-{os.getuid()}.lock")
    KEEP_LOGS_DAYS = p.getint("keep_logs_days")
    MANIFEST = os.path.join(STATE_DIR, "manifest.sqlite")
    PAUSED_FILE = os.path.join(STATE_DIR, "paused-until")
    RC_TOKEN_FILE = os.path.join(STATE_DIR, "rc-token")
    return cp


def config_problems():
    """Human-readable problems with the loaded config (empty if it's usable)."""
    problems = []
    if not CONFIGURED:
        return [f"No config file at {CONFIG_FILE}. Run: filejump setup"]
    if not os.path.isdir(HOME) or HOME == "/":
        problems.append(f"source = {HOME} must be an existing folder (and not /).")
    for key, value in (("remote", REMOTE), ("cloud_only", CLOUD_ONLY), ("archive", ARCHIVE_ROOT)):
        if ":" not in value:
            problems.append(f"{key} = {value!r} must look like REMOTE:folder (an rclone remote and a folder).")
    if len({REMOTE.rstrip("/"), CLOUD_ONLY.rstrip("/"), ARCHIVE_ROOT.rstrip("/")}) < 3:
        problems.append("remote, cloud_only and archive must be three different folders.")
    for a_name, a in (("remote", REMOTE), ("cloud_only", CLOUD_ONLY), ("archive", ARCHIVE_ROOT)):
        for b_name, b in (("remote", REMOTE), ("cloud_only", CLOUD_ONLY), ("archive", ARCHIVE_ROOT)):
            if a_name != b_name and a and b and b.startswith(a.rstrip("/") + "/"):
                problems.append(f"{b_name} can't be inside {a_name}.")
    if not re.fullmatch(r"([01]\d|2[0-3]):[0-5]\d", NIGHTLY_TIME):
        problems.append(f"nightly_time = {NIGHTLY_TIME!r} must be HH:MM (24-hour).")
    if not (shutil.which(RCLONE) or os.access(RCLONE, os.X_OK)):
        problems.append(f"rclone not found ({RCLONE}). Install rclone 1.53 or newer.")
    return problems


load_config()

PLACEHOLDER_SUFFIX = ".cloud"
PLACEHOLDER_MAGIC = b"FILEJUMP-CLOUD-PLACEHOLDER 1\n"

# rclone's remote control, so the panel icon can show live progress. Local only, password-protected.
RC_HOST, RC_USER = "127.0.0.1", "filejump"
TRANSFER_COMMANDS = {"copy", "copyto", "sync", "move", "moveto"}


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

    def __init__(self, path=None):
        self.file_res, self.dir_res = [], []
        try:
            lines = open(path or EXCLUDES_FILE, encoding="utf-8").read().splitlines()
        except OSError:
            lines = []
        for line in lines + builtin_excludes():
            p = line.strip()
            if not p or p[0] in "#;":
                continue
            prefix = "^" if p.startswith("/") else "(?:^|/)"
            body = p[1:] if p.startswith("/") else p
            if body.endswith("/**"):
                self.dir_res.append(re.compile(prefix + _glob_to_regex(body[:-3]) + "$"))
            if body.endswith("/"):
                self.dir_res.append(re.compile(prefix + _glob_to_regex(body[:-1]) + "$"))
            else:
                self.file_res.append(re.compile(prefix + _glob_to_regex(body) + "$"))

    def dir_excluded(self, rel_dir):
        return any(r.search(rel_dir) for r in self.dir_res)

    def file_excluded(self, rel):
        if any(r.search(rel) for r in self.file_res):
            return True
        parts = rel.split("/")[:-1]
        return any(self.dir_excluded("/".join(parts[:n])) for n in range(1, len(parts) + 1))


def builtin_excludes():
    """The app's own logs and state are never backed up (they change during every backup)."""
    out = []
    for d in (STATE_DIR, LOG_DIR):
        rel = rel_of(d)
        if rel:
            out.append(f"/{rel}/**")
    return out


def exclude_flags():
    """rclone filter flags equivalent to Excludes()."""
    flags = ["--exclude-from", EXCLUDES_FILE] if os.path.exists(EXCLUDES_FILE) else []
    for pattern in builtin_excludes():
        flags += ["--exclude", pattern]
    return flags


def exclude_lines():
    try:
        lines = open(EXCLUDES_FILE, encoding="utf-8").read().splitlines()
    except OSError:
        lines = []
    return [ln.strip() for ln in lines if ln.strip() and ln.strip()[0] not in "#;"] + builtin_excludes()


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


def is_regular(path):
    try:
        return stat.S_ISREG(os.lstat(path).st_mode)
    except OSError:
        return False


# ---------- rclone ----------

def log_path():
    return f"{LOG_DIR}/backup-{datetime.now():%F}.log"


def rclone_command(*args, log=True):
    """(argv, env) for running rclone with this config, logging and live progress."""
    cmd = [RCLONE, *args]
    if RCLONE_CONFIG:
        cmd += ["--config", RCLONE_CONFIG]
    if log:
        os.makedirs(LOG_DIR, exist_ok=True)
        cmd += ["--log-file", log_path(), "--log-level", "INFO"]
    env = dict(os.environ)
    if PASSWORD_COMMAND:
        env["RCLONE_PASSWORD_COMMAND"] = PASSWORD_COMMAND
    if args and args[0] in TRANSFER_COMMANDS and RC_PORT and not rc_port_in_use():
        cmd += ["--rc", "--rc-addr", f"{RC_HOST}:{RC_PORT}"]
        env.update(RCLONE_RC_USER=RC_USER, RCLONE_RC_PASS=rc_token())
    return cmd, env


def rclone(*args, log=True):
    cmd, env = rclone_command(*args, log=log)
    return subprocess.run(cmd, env=env, capture_output=True, text=True, stdin=subprocess.DEVNULL)


def transfer_flags():
    return ["--transfers", str(TRANSFERS), "--checkers", str(CHECKERS)]


def rc_token():
    """The remote-control password, created (readable only by you) on first use."""
    try:
        with open(RC_TOKEN_FILE) as f:
            token = f.read().strip()
        if token:
            return token
    except OSError:
        pass
    os.makedirs(STATE_DIR, exist_ok=True)
    tmp = f"{RC_TOKEN_FILE}.{os.getpid()}"
    with os.fdopen(os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600), "w") as f:
        f.write(secrets.token_urlsafe(24) + "\n")
    os.replace(tmp, RC_TOKEN_FILE)
    with open(RC_TOKEN_FILE) as f:
        return f.read().strip()


def rc_port_in_use():
    if not RC_PORT:
        return True
    with socket.socket() as s:
        s.settimeout(0.2)
        return s.connect_ex((RC_HOST, RC_PORT)) == 0


_rc_opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))  # never send this via a proxy


def rc_call(method, timeout=0.5):
    """Ask the running transfer something (e.g. "core/stats"); None if nothing is running."""
    if not RC_PORT:
        return None
    try:
        with open(RC_TOKEN_FILE) as f:
            token = f.read().strip()
    except OSError:
        return None
    auth = base64.b64encode(f"{RC_USER}:{token}".encode()).decode()
    req = urllib.request.Request(f"http://{RC_HOST}:{RC_PORT}/{method}", data=b"{}", method="POST",
                                 headers={"Content-Type": "application/json", "Authorization": "Basic " + auth})
    try:
        with _rc_opener.open(req, timeout=timeout) as r:
            return json.load(r)
    except (OSError, ValueError):
        return None


def file_list(rels):
    f = tempfile.NamedTemporaryFile("w", prefix="filejump-", suffix=".list", delete=False, encoding="utf-8")
    f.write("".join(r + "\n" for r in rels))
    f.close()
    return f.name


def with_list(rels, *args):
    """Run rclone with --files-from-raw set to rels."""
    lst = file_list(rels)
    try:
        return rclone(*args, "--files-from-raw", lst)
    finally:
        os.unlink(lst)


def unit_names(kind):
    """systemd unit names (without suffix) that run backups: kind is "nightly" or "sync"."""
    return (NIGHTLY_UNIT, LEGACY_UNITS[0]) if kind == "nightly" else (SYNC_UNIT, LEGACY_UNITS[1])


def remote_sizes(root, rels):
    """{rel: size} for those rels that exist under root (only their parent folders are listed)."""
    if not rels:
        return {}
    r = with_list(rels, "lsf", "-R", "--files-only", "--format", "sp", "--separator", "\t", root)
    if r.returncode != 0:
        raise RuntimeError(f"Couldn't reach {CLOUD_NAME}: " + (r.stderr.strip().splitlines() or ["unknown error"])[-1])
    sizes = {}
    for line in r.stdout.splitlines():
        size, _, rel = line.partition("\t")
        if size.isdigit():
            sizes[rel] = int(size)
    return sizes


def archive_dir_name():
    """Today's archive folder, the same one the nightly run's --backup-dir uses."""
    return f"{ARCHIVE_ROOT}/{datetime.now():%F}"


# ---------- lock / pause ----------

def acquire_lock(timeout):
    fd = os.open(LOCKFILE, os.O_WRONLY | os.O_CREAT, 0o644)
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


# ---------- manifest (what's on FileJump) ----------

def build_manifest(out=None):
    """List everything in the backup into a fresh manifest (for the badges). True on success.

    Streams the listing, so a very large backup doesn't need much memory. Keeps the old manifest on failure.
    """
    out = out or MANIFEST
    tmp = out + ".tmp"
    for stale in (tmp, tmp + "-journal"):  # a journal from an interrupted build would be replayed
        if os.path.exists(stale):
            os.remove(stale)
    cmd, env = rclone_command("lsf", "-R", "--files-only", "--format", "sp", "--separator", "\t",
                              "--checkers", str(CHECKERS), REMOTE)
    proc = subprocess.Popen(cmd, env=env, stdout=subprocess.PIPE, stdin=subprocess.DEVNULL)

    def rows():
        for line in proc.stdout:
            size, sep, path = line.rstrip(b"\n").partition(b"\t")
            if sep and size.isdigit():
                yield path.decode("utf-8", "replace"), int(size)

    db = sqlite3.connect(tmp)
    try:
        with db:
            db.execute("CREATE TABLE files (path TEXT PRIMARY KEY, size INTEGER NOT NULL) WITHOUT ROWID")
            db.executemany("INSERT OR REPLACE INTO files VALUES (?, ?)", rows())
    finally:
        db.close()
        proc.stdout.close()
    if proc.wait() != 0:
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

def is_placeholder(path):
    if not path.endswith(PLACEHOLDER_SUFFIX):
        return False
    try:
        with open(path, "rb") as f:
            return f.read(len(PLACEHOLDER_MAGIC)) == PLACEHOLDER_MAGIC
    except OSError:
        return False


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
