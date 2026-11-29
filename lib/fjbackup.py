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
    global LOCKFILE, KEEP_LOGS_DAYS, MANIFEST, PAUSED_FILE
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


def is_regular(path):
    try:
        return stat.S_ISREG(os.lstat(path).st_mode)
    except OSError:
        return False


# ---------- rclone ----------

def log_path():
    return f"{LOG_DIR}/backup-{datetime.now():%F}.log"


def rclone_command(*args, log=True):
    """(argv, env) for running rclone with this config and logging."""
    cmd = [RCLONE, *args]
    if RCLONE_CONFIG:
        cmd += ["--config", RCLONE_CONFIG]
    if log:
        os.makedirs(LOG_DIR, exist_ok=True)
        cmd += ["--log-file", log_path(), "--log-level", "INFO"]
    env = dict(os.environ)
    if PASSWORD_COMMAND:
        env["RCLONE_PASSWORD_COMMAND"] = PASSWORD_COMMAND
    return cmd, env


def rclone(*args, log=True):
    """Run rclone; uploads and moves also get live progress (see rc_call)."""
    cmd, env = rclone_command(*args, log=log)
    if not (args and args[0] in TRANSFER_COMMANDS and RC_PORT) or rc_port_in_use():
        return subprocess.run(cmd, env=env, capture_output=True, text=True, stdin=subprocess.DEVNULL)

    # A fresh password for this run only. It reaches rclone through its environment (readable only by
    # this user) and the Activity window through a private file that is removed when the run ends.
    _remove_legacy_token()
    token = secrets.token_urlsafe(32)
    cmd += ["--rc", "--rc-addr", f"{RC_HOST}:{RC_PORT}"]
    env.update(RCLONE_RC_USER=RC_USER, RCLONE_RC_PASS=token)
    proc = subprocess.Popen(cmd, env=env, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
                            stdin=subprocess.DEVNULL)
    run_file = rc_run_file()
    try:
        _write_private(run_file, json.dumps({"pid": proc.pid, "port": RC_PORT, "token": token}))
        out, err = proc.communicate()
    except BaseException:
        proc.kill()
        proc.wait()
        raise
    finally:
        _remove_run_file(run_file, proc.pid)
    return subprocess.CompletedProcess(cmd, proc.returncode, out, err)


def transfer_flags():
    return ["--transfers", str(TRANSFERS), "--checkers", str(CHECKERS)]


# ---------- live progress (rclone's remote control) ----------
#
# rclone listens on 127.0.0.1:RC_PORT during a transfer. Any local user can open a port on 127.0.0.1,
# so the password is only ever sent after checking, via /proc, that the listening socket is owned by
# this user AND held open by the rclone process this run started. No transfer, no file, no request.

def rc_run_file():
    base = os.environ.get("XDG_RUNTIME_DIR") or STATE_DIR  # XDG_RUNTIME_DIR is private (0700)
    return os.path.join(base, f"filejump-backup-rc-{os.getuid()}.json")


def _write_private(path, text):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    tmp = f"{path}.{os.getpid()}.{secrets.token_hex(4)}"
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
    with os.fdopen(fd, "w") as f:
        f.write(text)
    os.replace(tmp, path)


def _remove_run_file(path, pid):
    try:
        with open(path) as f:
            if json.load(f).get("pid") != pid:
                return  # another run's file
        os.remove(path)
    except (OSError, ValueError):
        pass


def _remove_legacy_token():
    """Versions before 1.0.0 kept one long-lived password in STATE_DIR/rc-token."""
    try:
        os.remove(os.path.join(STATE_DIR, "rc-token"))
    except OSError:
        pass


def rc_port_in_use():
    if not RC_PORT:
        return True
    with socket.socket() as s:
        s.settimeout(0.2)
        return s.connect_ex((RC_HOST, RC_PORT)) == 0


def _loopback_listener_inodes(port):
    """Socket inodes listening on 127.0.0.1:port that belong to this user, from /proc/net/tcp."""
    wanted = {f"0100007F:{port:04X}", f"7F000001:{port:04X}"}  # little- / big-endian kernels
    inodes = set()
    try:
        with open("/proc/net/tcp") as f:
            lines = f.read().splitlines()[1:]
    except OSError:
        return inodes
    for line in lines:
        fields = line.split()
        if len(fields) > 9 and fields[1] in wanted and fields[3] == "0A" and fields[7] == str(os.getuid()):
            inodes.add(fields[9])
    return inodes


def _rc_listener_is_ours(pid, port):
    inodes = _loopback_listener_inodes(port)
    if not inodes:
        return False
    fd_dir = f"/proc/{int(pid)}/fd"
    try:
        fds = os.listdir(fd_dir)
    except OSError:
        return False
    for fd in fds:
        try:
            link = os.readlink(os.path.join(fd_dir, fd))
        except OSError:
            continue
        if link.startswith("socket:[") and link[8:-1] in inodes:
            return True
    return False


_rc_opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))  # never send this via a proxy


def rc_call(method, timeout=0.5):
    """Ask the running transfer something (e.g. "core/stats"); None if no transfer of ours is running."""
    if not RC_PORT:
        return None
    try:
        with open(rc_run_file()) as f:
            run = json.load(f)
        pid, port, token = int(run["pid"]), int(run["port"]), str(run["token"])
    except (OSError, ValueError, KeyError, TypeError):
        return None
    if not _rc_listener_is_ours(pid, port):
        return None  # still starting, finished, or someone else is on the port: never send the password
    auth = base64.b64encode(f"{RC_USER}:{token}".encode()).decode()
    req = urllib.request.Request(f"http://{RC_HOST}:{port}/{method}", data=b"{}", method="POST",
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


# ---------- rclone config and its password ----------

PASSWORD_KEY = "filejump-backup@localhost"


def _rclone_base():
    return [RCLONE] + (["--config", RCLONE_CONFIG] if RCLONE_CONFIG else [])


def rclone_config_path():
    try:
        r = subprocess.run([*_rclone_base(), "config", "file"], capture_output=True, text=True,
                           stdin=subprocess.DEVNULL, timeout=30)
    except (OSError, subprocess.TimeoutExpired):
        return ""
    lines = [ln.strip() for ln in r.stdout.splitlines() if ln.strip()]
    return lines[-1] if lines else ""


def rclone_config_encrypted(path=None):
    try:
        with open(path or rclone_config_path(), "rb") as f:
            return b"RCLONE_ENCRYPT_V" in f.read(4096)
    except OSError:
        return False


def list_remotes(password_command=None):
    """Names of the rclone remotes ("name:"). Raises RuntimeError if rclone can't read its config."""
    env = dict(os.environ)
    command = PASSWORD_COMMAND if password_command is None else password_command
    if command:
        env["RCLONE_PASSWORD_COMMAND"] = command
    try:
        r = subprocess.run([*_rclone_base(), "listremotes", "--ask-password=false"], env=env,
                           capture_output=True, text=True, stdin=subprocess.DEVNULL, timeout=60)
    except (OSError, subprocess.TimeoutExpired) as e:
        raise RuntimeError(f"Couldn't run rclone: {e}")
    if r.returncode != 0:
        raise RuntimeError((r.stderr.strip().splitlines() or ["rclone couldn't read its config"])[-1])
    return [x.strip() for x in r.stdout.splitlines() if x.strip()]


def password_command_works(command=None):
    command = PASSWORD_COMMAND if command is None else command
    if not command:
        return False
    try:
        r = subprocess.run(command, shell=True, capture_output=True, stdin=subprocess.DEVNULL, timeout=60)
    except subprocess.TimeoutExpired:
        return False
    return r.returncode == 0 and r.stdout.strip() != b""


def verify_rclone_password(password):
    """True if password unlocks the rclone config (it's given to rclone in its environment only)."""
    env = {k: v for k, v in os.environ.items() if k != "RCLONE_PASSWORD_COMMAND"}
    env["RCLONE_CONFIG_PASS"] = password
    try:
        r = subprocess.run([*_rclone_base(), "listremotes", "--ask-password=false"], env=env,
                           capture_output=True, stdin=subprocess.DEVNULL, timeout=60)
    except (OSError, subprocess.TimeoutExpired):
        return False
    return r.returncode == 0


def store_rclone_password(password):
    """Keep the rclone config password GPG-encrypted so backups can run unattended.

    Uses a dedicated passphrase-less key (created if needed). Returns the password_command to save.
    Raises RuntimeError with a readable message on failure.
    """
    if not password:
        raise RuntimeError("The password is empty.")
    if not shutil.which("gpg"):
        raise RuntimeError("gpg isn't installed (package gnupg or gnupg2).")
    if subprocess.run(["gpg", "--batch", "--list-secret-keys", PASSWORD_KEY], capture_output=True).returncode != 0:
        r = subprocess.run(["gpg", "--batch", "--passphrase", "", "--quick-gen-key",
                            f"FileJump Backup <{PASSWORD_KEY}>", "default", "default", "never"],
                           capture_output=True, text=True)
        if r.returncode != 0:
            raise RuntimeError("Couldn't create the GPG key: " + (r.stderr.strip().splitlines() or ["?"])[-1])
    out = os.path.join(CONFIG_DIR, "rclone-pass.gpg")
    os.makedirs(CONFIG_DIR, exist_ok=True)
    tmp = f"{out}.{os.getpid()}.tmp"
    r = subprocess.run(["gpg", "--batch", "--yes", "--trust-model", "always", "--encrypt", "-r", PASSWORD_KEY,
                        "-o", tmp], input=password.encode(), capture_output=True)
    if r.returncode != 0:
        if os.path.exists(tmp):
            os.remove(tmp)
        raise RuntimeError("Couldn't encrypt the password: "
                           + (r.stderr.decode(errors="replace").strip().splitlines() or ["?"])[-1])
    os.chmod(tmp, 0o600)
    os.replace(tmp, out)
    return f"gpg --quiet --batch --decrypt {out}"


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
