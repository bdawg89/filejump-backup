"""What every storage backend implements, and the small data types they share.

The app only ever talks to a StorageBackend, never to rclone (or any other tool) directly. Paths are
relative: to the backed-up folder on this computer, or to one of the three Areas in the cloud.
"""
import abc
import enum
from dataclasses import dataclass


class Area(enum.Enum):
    """The three places in the cloud. The value is the settings attribute holding each one's location."""
    BACKUP = "REMOTE"          # config: [backup] remote
    VERSIONS = "ARCHIVE_ROOT"  # config: [backup] archive (one folder per day)
    ONLINE_ONLY = "CLOUD_ONLY"  # config: [backup] cloud_only


@dataclass
class Result:
    returncode: int
    stdout: str = ""
    stderr: str = ""
    args: tuple = ()  # what was run, for debugging

    @property
    def ok(self):
        return self.returncode == 0

    def error_line(self, default="unknown error"):
        return (self.stderr.strip().splitlines() or [default])[-1]


@dataclass(frozen=True)
class Capabilities:
    server_side_move: bool = True   # moves inside the cloud don't re-upload
    modtimes: bool = True           # keeps modification times, so same-size edits are noticed
    hashes: bool = True             # has checksums
    live_progress: bool = False     # can report per-file progress while transferring
    resumable_uploads: bool = False


class StorageBackend(abc.ABC):
    """Moves files between this computer and one cloud service. Built by fjcloud.create_backend().

    `settings` is the loaded configuration (the fjbackup module: HOME, REMOTE, TRANSFERS, ...), read at
    call time so changes to it take effect immediately. `provider` describes the service (see providers.py).
    Methods that transfer return a Result; methods that list raise RuntimeError when the cloud can't be reached.
    """
    name = ""  # set by @register_backend
    default_capabilities = Capabilities()

    def __init__(self, settings, provider):
        self.settings = settings
        self.provider = provider

    @property
    def capabilities(self):
        return self.provider.capabilities(self.default_capabilities)

    def location(self, area):
        return getattr(self.settings, area.value)

    # ---------- transfers ----------

    @abc.abstractmethod
    def upload(self, rels):
        """Upload these files (relative to the source folder) into BACKUP. Copies they replace are kept in
        today's VERSIONS folder."""

    @abc.abstractmethod
    def mirror(self, never_delete):
        """Make BACKUP match the source folder (the nightly backup), honouring the exclude list. Replaced and
        deleted files go to today's VERSIONS folder; deletions inside the never_delete folders are not copied."""

    @abc.abstractmethod
    def download(self, area, rels, dest_root):
        """Download these files from area into the same relative paths under dest_root."""

    @abc.abstractmethod
    def download_one(self, area, rel, local_path):
        """Download one file to local_path."""

    @abc.abstractmethod
    def upload_one(self, local_path, area, rel):
        """Upload one local file to rel in area."""

    # ---------- inside the cloud ----------

    @abc.abstractmethod
    def move(self, src, dst, rels):
        """Move these files from one area to the other, keeping their relative paths."""

    @abc.abstractmethod
    def move_one(self, src, src_rel, dst, dst_rel):
        """Move one file between areas, possibly renaming it."""

    @abc.abstractmethod
    def copy_one(self, src, src_rel, dst, dst_rel):
        """Copy one file between areas."""

    def move_many(self, area, pairs):
        """Move files within area: pairs of (old_rel, new_rel). Anything moved over is kept as a version."""
        results = [self.move_one(area, old, area, new) for old, new in pairs]
        return Result(0 if all(r.ok for r in results) else 1, "", "".join(r.stderr for r in results))

    def retire(self, rels):
        """Move these copies out of BACKUP into today's VERSIONS folder (files deleted on this computer)."""
        from datetime import datetime
        day = f"{datetime.now():%F}"
        results = [self.move_one(Area.BACKUP, rel, Area.VERSIONS, f"{day}/{rel}") for rel in rels]
        return Result(0 if all(r.ok for r in results) else 1, "", "".join(r.stderr for r in results))

    def copy_many(self, area, pairs):
        """Copy files within area: pairs of (old_rel, new_rel)."""
        results = [self.copy_one(area, old, area, new) for old, new in pairs]
        return Result(0 if all(r.ok for r in results) else 1, "", "".join(r.stderr for r in results))

    @abc.abstractmethod
    def delete(self, area, rels):
        """Delete these files from area."""

    @abc.abstractmethod
    def prune(self, area, older_than_days):
        """Delete files older than this from area, and the folders that leaves empty."""

    # ---------- listing ----------

    @abc.abstractmethod
    def sizes(self, area, rels):
        """{rel: size} for those of rels that exist in area."""

    @abc.abstractmethod
    def iter_sizes(self, area):
        """Yield (rel, size) for every file in area. Raises RuntimeError at the end if the listing failed."""

    @abc.abstractmethod
    def list_dirs(self, area):
        """Names of the folders at the top of area (for VERSIONS: one per day)."""

    # ---------- setup and status (optional) ----------

    def config_problems(self):
        """Problems with the settings that would stop this backend working (readable sentences)."""
        return []

    def setup_problems(self):
        """What must be fixed before setup can continue (tool missing, no accounts yet, ...)."""
        return []

    def split_location(self, location):
        """("account", "folder") of a location setting. Default syntax: "account:folder"."""
        account, sep, folder = (location or "").partition(":")
        return (account + ":", folder) if sep else ("", location or "")

    def join_location(self, account, folder):
        """Inverse of split_location. A folder that is already a full location is kept as it is."""
        folder = folder.strip()
        if ":" in folder:
            return folder
        account = account.strip()
        if account and not account.endswith(":"):
            account += ":"
        return account + folder.strip("/")

    def check(self):
        """[(ok, critical, message)] for `filejump check`: tools present, credentials work, cloud reachable."""
        return []

    def accounts(self, password_command=None):
        """[(name, kind)] of accounts/remotes the user can pick from in setup and Settings."""
        return []

    def live_progress(self):
        """Stats while a transfer is running (see fjactivity for the shape), else None."""
        return None

    def log_progress(self, lines):
        """Progress parsed from this backend's log lines, for transfers without live progress."""
        return None

    def recent(self, lines, limit=40):
        """Newest-first [{name, when, error}] of finished transfers, parsed from log lines."""
        return []


class PasswordProtected(abc.ABC):
    """For backends whose account details are locked with a password that unattended backups must read."""

    @abc.abstractmethod
    def needs_password(self):
        """True if a password is needed to use the account details."""

    @abc.abstractmethod
    def password_works(self, command=None):
        """True if the (given or saved) password command prints a password."""

    @abc.abstractmethod
    def verify_password(self, password):
        """True if this password unlocks the account details."""

    @abc.abstractmethod
    def store_password(self, password):
        """Keep the password safely for unattended backups; returns the password_command to save."""

    def account_editor(self, password_command=None):
        """(argv, env) of an interactive tool for editing the account in a terminal, or None."""
        return None
