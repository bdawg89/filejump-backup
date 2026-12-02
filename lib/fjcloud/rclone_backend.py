"""The rclone backend: reaches any of rclone's storage services. Settings come from [rclone] in config.ini.

Locations (the REMOTE/ARCHIVE_ROOT/CLOUD_ONLY settings) are rclone paths such as "filejump:Backup_Laptop".
"""
import base64
import json
import os
import re
import secrets
import shlex
import shutil
import socket
import subprocess
import tempfile
import urllib.request
from datetime import datetime

from . import rclone_log
from .base import Area, Capabilities, PasswordProtected, Result, StorageBackend
from .registry import register_backend

MIN_VERSION = (1, 53)
TRANSFER_COMMANDS = {"copy", "copyto", "sync", "move", "moveto"}
PASSWORD_KEY = "filejump-backup@localhost"
# rclone's remote control, so the Activity window can show live progress. Local only, password-protected.
RC_HOST, RC_USER = "127.0.0.1", "filejump"
_REMOTE_ROOT = re.compile(r"^:?[^:/]*:")  # "name:" or ":backend:"


@register_backend("rclone")
class RcloneBackend(StorageBackend, PasswordProtected):
    default_capabilities = Capabilities(live_progress=True)

    # ---------- running rclone ----------

    @property
    def s(self):
        return self.settings

    def _base(self):
        return [self.s.RCLONE] + (["--config", self.s.RCLONE_CONFIG] if self.s.RCLONE_CONFIG else [])

    def command(self, *args, log=True):
        """(argv, env) for running rclone with this config and logging."""
        cmd = [self.s.RCLONE, *args]
        if self.s.RCLONE_CONFIG:
            cmd += ["--config", self.s.RCLONE_CONFIG]
        if log:
            os.makedirs(self.s.LOG_DIR, exist_ok=True)
            cmd += ["--log-file", self.s.log_path(), "--log-level", "INFO"]
        env = dict(os.environ)
        if self.s.PASSWORD_COMMAND:
            env["RCLONE_PASSWORD_COMMAND"] = self.s.PASSWORD_COMMAND
        return cmd, env

    def run(self, *args, log=True):
        """Run rclone; uploads and moves also get live progress (see rc_call)."""
        cmd, env = self.command(*args, log=log)
        port = self.s.RC_PORT
        if not (args and args[0] in TRANSFER_COMMANDS and port) or self.rc_port_in_use():
            r = subprocess.run(cmd, env=env, capture_output=True, text=True, stdin=subprocess.DEVNULL)
            return Result(r.returncode, r.stdout, r.stderr, tuple(cmd))

        # A fresh password for this run only. It reaches rclone through its environment (readable only by
        # this user) and the Activity window through a private file that is removed when the run ends.
        self._remove_legacy_token()
        token = secrets.token_urlsafe(32)
        cmd += ["--rc", "--rc-addr", f"{RC_HOST}:{port}"]
        env.update(RCLONE_RC_USER=RC_USER, RCLONE_RC_PASS=token)
        proc = subprocess.Popen(cmd, env=env, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
                                stdin=subprocess.DEVNULL)
        run_file = self.rc_run_file()
        try:
            _write_private(run_file, json.dumps({"pid": proc.pid, "port": port, "token": token}))
            out, err = proc.communicate()
        except BaseException:
            proc.kill()
            proc.wait()
            raise
        finally:
            _remove_run_file(run_file, proc.pid)
        return Result(proc.returncode, out, err, tuple(cmd))

    def run_with_list(self, rels, *args):
        """Run rclone with --files-from-raw set to rels."""
        f = tempfile.NamedTemporaryFile("w", prefix="filejump-", suffix=".list", delete=False, encoding="utf-8")
        f.write("".join(r + "\n" for r in rels))
        f.close()
        try:
            return self.run(*args, "--files-from-raw", f.name)
        finally:
            os.unlink(f.name)

    def transfer_flags(self, transfers=None):
        # --order-by size,mixed,50: half the slots take the biggest files, so they start at the beginning
        # instead of crawling alone at the end (most services cap each connection's speed).
        order = ["--order-by", self.s.ORDER_BY] if getattr(self.s, "ORDER_BY", "") else []
        return ["--transfers", str(transfers or self.s.TRANSFERS), "--checkers", str(self.s.CHECKERS), *order,
                *self.provider.backend_options()]

    def versions_today(self):
        """Today's VERSIONS folder, where replaced and deleted files go (--backup-dir)."""
        return f"{self.s.ARCHIVE_ROOT}/{datetime.now():%F}"

    def _at(self, area, rel):
        return f"{self.location(area)}/{rel}"

    # ---------- transfers ----------

    def upload(self, rels):
        return self.run_with_list(rels, "copy", self.s.HOME, self.s.REMOTE, "--no-traverse",
                                  "--backup-dir", self.versions_today(), *self.transfer_flags(), *_backlog(rels))

    def mirror(self, never_delete):
        versions = self.versions_today()
        xfer = [*self.transfer_flags(), "--stats", "10m"]
        keep_excludes = [x for d in never_delete for x in ("--exclude", f"/{d}/**")]
        r = self.run("sync", self.s.HOME, self.s.REMOTE, "--backup-dir", versions, *self._exclude_flags(),
                     *keep_excludes, *xfer)
        rc, err = r.returncode, r.stderr
        keep = [d for d in never_delete if os.path.isdir(os.path.join(self.s.HOME, d))]
        if keep:
            filters = self._keep_filter_file(keep)
            try:
                r = self.run("copy", self.s.HOME, self.s.REMOTE, "--backup-dir", versions, "--filter-from", filters,
                             *xfer)
                rc, err = r.returncode or rc, err + r.stderr
            finally:
                os.unlink(filters)
        return Result(rc, "", err)

    def _exclude_flags(self):
        """rclone filter flags equivalent to the app's exclude rules."""
        flags = ["--exclude-from", self.s.EXCLUDES_FILE] if os.path.exists(self.s.EXCLUDES_FILE) else []
        for pattern in self.s.builtin_excludes():
            flags += ["--exclude", pattern]
        return flags

    def _keep_filter_file(self, keep):
        """Filter rules for copying only the never-delete folders, honouring the exclude list."""
        rules = [f"- {p}" for p in self.s.exclude_lines()] + [f"+ /{d}/**" for d in keep] + ["- **"]
        f = tempfile.NamedTemporaryFile("w", prefix="filejump-", suffix=".filter", delete=False, encoding="utf-8")
        f.write("\n".join(rules) + "\n")
        f.close()
        return f.name

    def download(self, area, rels, dest_root):
        # Fewer at once than uploads: with many parallel downloads of big files, FileJump's connections
        # stall at a few bytes a second (too slow for rclone's timeout to notice).
        return self.run_with_list(rels, "copy", self.location(area), dest_root, "--no-traverse",
                                  *self.transfer_flags(getattr(self.s, "DOWNLOAD_TRANSFERS", None)))

    def download_one(self, area, rel, local_path):
        return self.run("copyto", self._at(area, rel), local_path)

    def upload_one(self, local_path, area, rel):
        return self.run("copyto", local_path, self._at(area, rel))

    # ---------- inside the cloud ----------

    def move(self, src, dst, rels):
        return self.run_with_list(rels, "move", self.location(src), self.location(dst), "--no-traverse",
                                  *self.transfer_flags())

    def move_one(self, src, src_rel, dst, dst_rel):
        return self.run("moveto", self._at(src, src_rel), self._at(dst, dst_rel))

    def copy_one(self, src, src_rel, dst, dst_rel):
        return self.run("copyto", self._at(src, src_rel), self._at(dst, dst_rel))

    def retire(self, rels):
        return self.run_with_list(rels, "move", self.s.REMOTE, self.versions_today(), "--no-traverse",
                                  *self.transfer_flags())

    def move_many(self, area, pairs):
        return self._many("move", area, pairs)

    def copy_many(self, area, pairs):
        return self._many("copy", area, pairs)

    def _many(self, verb, area, pairs):
        """Group by (old folder, new folder) so a renamed folder is one rclone run, whatever its size."""
        groups, single = {}, []
        for old, new in pairs:
            if os.path.basename(old) == os.path.basename(new):
                groups.setdefault((os.path.dirname(old), os.path.dirname(new)), []).append(os.path.basename(old))
            else:
                single.append((old, new))
        loc, rc, err = self.location(area), 0, ""
        for (old_dir, new_dir), names in groups.items():
            src = f"{loc}/{old_dir}" if old_dir else loc
            dst = f"{loc}/{new_dir}" if new_dir else loc
            r = self.run_with_list(names, verb, src, dst, "--no-traverse", "--backup-dir", self.versions_today(),
                                   *self.transfer_flags())
            rc, err = rc or r.returncode, err + r.stderr
        for old, new in single:
            r = (self.move_one if verb == "move" else self.copy_one)(area, old, area, new)
            rc, err = rc or r.returncode, err + r.stderr
        return Result(rc, "", err)

    def delete(self, area, rels):
        return self.run_with_list(rels, "delete", self.location(area), "--no-traverse")

    def prune(self, area, older_than_days):
        return self.run("delete", self.location(area), "--min-age", f"{older_than_days}d", "--rmdirs")

    # ---------- listing ----------

    def sizes(self, area, rels):
        if not rels:
            return {}
        r = self.run_with_list(rels, "lsf", "-R", "--files-only", "--format", "sp", "--separator", "\t",
                               self.location(area))
        if not r.ok:
            raise RuntimeError(f"Couldn't reach {self.s.CLOUD_NAME}: " + r.error_line())
        sizes = {}
        for line in r.stdout.splitlines():
            size, _, rel = line.partition("\t")
            if size.isdigit():
                sizes[rel] = int(size)
        return sizes

    def iter_sizes(self, area):
        """Streams the listing, so a very large backup doesn't need much memory."""
        cmd, env = self.command("lsf", "-R", "--files-only", "--format", "sp", "--separator", "\t",
                                "--checkers", str(self.s.CHECKERS), self.location(area))
        proc = subprocess.Popen(cmd, env=env, stdout=subprocess.PIPE, stdin=subprocess.DEVNULL)
        try:
            for line in proc.stdout:
                size, sep, path = line.rstrip(b"\n").partition(b"\t")
                if sep and size.isdigit():
                    yield path.decode("utf-8", "replace"), int(size)
        finally:
            proc.stdout.close()
            code = proc.wait()
        if code != 0:
            raise RuntimeError(f"Couldn't list {self.location(area)} (rclone exit {code})")

    def list_dirs(self, area):
        r = self.run("lsf", "--dirs-only", self.location(area))
        if not r.ok:
            raise RuntimeError("Looking up versions failed: " + r.error_line("see the backup log"))
        return [d.rstrip("/") for d in r.stdout.splitlines() if d.strip()]

    # ---------- setup and status ----------

    def version(self):
        try:
            out = subprocess.run([*self._base(), "version"], capture_output=True, text=True,
                                 stdin=subprocess.DEVNULL).stdout
        except OSError:
            return None
        m = re.search(r"rclone v(\d+)\.(\d+)", out)
        return (int(m.group(1)), int(m.group(2))) if m else None

    def split_location(self, location):
        m = re.match(r"^(:?[^:/]*:)(.*)$", location or "")  # "name:path" or ":backend:path"
        return (m.group(1), m.group(2)) if m else ("", location or "")

    def join_location(self, account, folder):
        folder = folder.strip()
        if _REMOTE_ROOT.match(folder):  # a full REMOTE:path typed in wins
            return folder
        account = account.strip()
        if account and not account.endswith(":"):
            account += ":"
        return account + folder.strip("/")

    def setup_problems(self):
        ver = self.version()
        if ver is None:
            return ["rclone isn't installed (or isn't on PATH). Install rclone 1.53 or newer first."]
        if ver < MIN_VERSION:
            return [f"rclone {ver[0]}.{ver[1]} is too old; 1.53 or newer is needed (see rclone.org/install)."]
        conf = self.config_path()
        if not conf or not os.path.exists(conf):
            return ["rclone has no remotes yet. Run `rclone config` to add your cloud storage, then run setup again."]
        return []

    def config_problems(self):
        problems = []
        for key, value in (("remote", self.s.REMOTE), ("cloud_only", self.s.CLOUD_ONLY),
                           ("archive", self.s.ARCHIVE_ROOT)):
            if ":" not in value:
                problems.append(f"{key} = {value!r} must look like REMOTE:folder (an rclone remote and a folder).")
        if not (shutil.which(self.s.RCLONE) or os.access(self.s.RCLONE, os.X_OK)):
            problems.append(f"rclone not found ({self.s.RCLONE}). Install rclone 1.53 or newer.")
        return problems

    def check(self):
        lines = []
        ver = self.version()
        lines.append((ver is not None and ver >= MIN_VERSION, True,
                      f"rclone {'.'.join(map(str, ver)) if ver else 'not found'} (need 1.53 or newer)"))
        if self.s.PASSWORD_COMMAND:
            lines.append((self.password_works(), True, "the rclone config password command works"))
        elif self.needs_password():
            lines.append((False, True, "rclone config is encrypted but no password_command is set (run filejump setup)"))
        if ver and not self.config_problems() and _REMOTE_ROOT.match(self.s.REMOTE):
            root = _REMOTE_ROOT.match(self.s.REMOTE).group(0)
            env = dict(os.environ)
            if self.s.PASSWORD_COMMAND:
                env["RCLONE_PASSWORD_COMMAND"] = self.s.PASSWORD_COMMAND
            try:
                r = subprocess.run([*self._base(), "lsf", "--max-depth", "1", root], env=env, capture_output=True,
                                   text=True, stdin=subprocess.DEVNULL, timeout=120)
                ok, err = r.returncode == 0, (r.stderr.strip().splitlines() or ["unknown error"])[-1]
            except subprocess.TimeoutExpired:
                ok, err = False, "timed out"
            lines.append((ok, True, f"can reach {root}" if ok else f"can't reach {root}: {err}"))
        caps = self.capabilities
        if not caps.modtimes and not caps.hashes:
            lines.append((True, False, f"{self.provider.display_name} keeps no modification times or checksums: "
                                       "files are compared by size"))
        return lines

    def accounts(self, password_command=None):
        """[(remote, type)] from `rclone listremotes --long`. Raises RuntimeError if rclone can't read its config."""
        env = dict(os.environ)
        command = self.s.PASSWORD_COMMAND if password_command is None else password_command
        if command:
            env["RCLONE_PASSWORD_COMMAND"] = command
        try:
            r = subprocess.run([*self._base(), "listremotes", "--long", "--ask-password=false"], env=env,
                               capture_output=True, text=True, stdin=subprocess.DEVNULL, timeout=60)
        except (OSError, subprocess.TimeoutExpired) as e:
            raise RuntimeError(f"Couldn't run rclone: {e}")
        if r.returncode != 0:
            raise RuntimeError((r.stderr.strip().splitlines() or ["rclone couldn't read its config"])[-1])
        out = []
        for line in r.stdout.splitlines():
            name, _, kind = line.strip().partition(" ")
            if name:
                out.append((name, kind.strip()))
        return out

    # ---------- the rclone config password (PasswordProtected) ----------

    def config_path(self):
        try:
            r = subprocess.run([*self._base(), "config", "file"], capture_output=True, text=True,
                               stdin=subprocess.DEVNULL, timeout=30)
        except (OSError, subprocess.TimeoutExpired):
            return ""
        lines = [ln.strip() for ln in r.stdout.splitlines() if ln.strip()]
        return lines[-1] if lines else ""

    def needs_password(self, path=None):
        try:
            with open(path or self.config_path(), "rb") as f:
                return b"RCLONE_ENCRYPT_V" in f.read(4096)
        except OSError:
            return False

    def password_works(self, command=None):
        command = self.s.PASSWORD_COMMAND if command is None else command
        if not command:
            return False
        try:
            r = subprocess.run(command, shell=True, capture_output=True, stdin=subprocess.DEVNULL, timeout=60)
        except subprocess.TimeoutExpired:
            return False
        return r.returncode == 0 and r.stdout.strip() != b""

    def verify_password(self, password):
        """True if password unlocks the rclone config (it's given to rclone in its environment only)."""
        env = {k: v for k, v in os.environ.items() if k != "RCLONE_PASSWORD_COMMAND"}
        env["RCLONE_CONFIG_PASS"] = password
        try:
            r = subprocess.run([*self._base(), "listremotes", "--ask-password=false"], env=env,
                               capture_output=True, stdin=subprocess.DEVNULL, timeout=60)
        except (OSError, subprocess.TimeoutExpired):
            return False
        return r.returncode == 0

    def store_password(self, password):
        """Keep the rclone config password GPG-encrypted so backups can run unattended.

        Uses a dedicated passphrase-less key (created if needed). Returns the password_command to save.
        Raises RuntimeError with a readable message on failure.
        """
        if not password:
            raise RuntimeError("The password is empty.")
        if not shutil.which("gpg"):
            raise RuntimeError("gpg isn't installed (package gnupg or gnupg2).")
        if subprocess.run(["gpg", "--batch", "--list-secret-keys", PASSWORD_KEY], capture_output=True).returncode:
            r = subprocess.run(["gpg", "--batch", "--passphrase", "", "--quick-gen-key",
                                f"FileJump Backup <{PASSWORD_KEY}>", "default", "default", "never"],
                               capture_output=True, text=True)
            if r.returncode != 0:
                raise RuntimeError("Couldn't create the GPG key: " + (r.stderr.strip().splitlines() or ["?"])[-1])
        out = os.path.join(self.s.CONFIG_DIR, "rclone-pass.gpg")
        os.makedirs(self.s.CONFIG_DIR, exist_ok=True)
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

    def account_editor(self, password_command=None):
        rclone = " ".join(shlex.quote(a) for a in [*self._base(), "config"])
        script = f"{rclone}; echo; read -r -p 'Press Enter to close this window. ' _"
        env = dict(os.environ)
        command = self.s.PASSWORD_COMMAND if password_command is None else password_command
        if command:
            env["RCLONE_PASSWORD_COMMAND"] = command
        return ["bash", "-c", script], env

    # ---------- live progress (rclone's remote control) ----------
    #
    # rclone listens on 127.0.0.1:RC_PORT during a transfer. Any local user can open a port on 127.0.0.1,
    # so the password is only ever sent after checking, via /proc, that the listening socket is owned by
    # this user AND held open by the rclone process this run started. No transfer, no file, no request.

    def rc_run_file(self):
        base = os.environ.get("XDG_RUNTIME_DIR") or self.s.STATE_DIR  # XDG_RUNTIME_DIR is private (0700)
        return os.path.join(base, f"filejump-backup-rc-{os.getuid()}.json")

    def _remove_legacy_token(self):
        """Versions before 1.0.0 kept one long-lived password in STATE_DIR/rc-token."""
        try:
            os.remove(os.path.join(self.s.STATE_DIR, "rc-token"))
        except OSError:
            pass

    def rc_port_in_use(self):
        if not self.s.RC_PORT:
            return True
        with socket.socket() as sock:
            sock.settimeout(0.2)
            return sock.connect_ex((RC_HOST, self.s.RC_PORT)) == 0

    def rc_call(self, method, timeout=0.5):
        """Ask the running transfer something (e.g. "core/stats"); None if no transfer of ours is running."""
        if not self.s.RC_PORT:
            return None
        try:
            with open(self.rc_run_file()) as f:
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

    def live_progress(self):
        return rclone_log.stats_from_rc(self.rc_call("core/stats"))

    def log_progress(self, lines):
        return rclone_log.progress(lines)

    def recent(self, lines, limit=40):
        return rclone_log.recent(lines, limit)


def _backlog(rels):
    """rclone orders transfers within its backlog (10,000 by default); make it hold the whole list."""
    return ["--max-backlog", str(min(len(rels), 200_000))] if len(rels) > 10_000 else []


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
