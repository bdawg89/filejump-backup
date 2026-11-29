"""The cloud-service factory: registration, lookup, errors and the built-in providers.

Needs only python3 (and rclone for one check). Run: python3 tests/test_factory.py
"""
import os
import shutil
import sys
import tempfile

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
T = tempfile.mkdtemp(prefix="filejump-factory-test-")
os.makedirs(f"{T}/home")
open(f"{T}/config.ini", "w").write(f"""
[backup]
source = {T}/home
remote = filejump:Backup_test
archive = filejump:Backup_test_Versions
cloud_only = filejump:Backup_test_OnlineOnly
[rclone]
rclone = {shutil.which("rclone") or "rclone"}
config_file = /dev/null
[paths]
state_dir = {T}/state
log_dir = {T}/state/logs
""")
os.environ["FILEJUMP_BACKUP_CONFIG"] = f"{T}/config.ini"
sys.path.insert(0, f"{REPO}/lib")
import fjbackup as fj  # noqa: E402
import fjcloud  # noqa: E402
from fjcloud import Area, Capabilities, PasswordProtected, Provider, Result, StorageBackend  # noqa: E402

fails = 0


def ok(cond, label):
    global fails
    fails += not cond
    print(("PASS " if cond else "FAIL ") + label)


print("== built-in providers ==")
names = [p.name for p in fjcloud.all_providers()]
ok(names == ["filejump", "rclone"], f"FileJump first, generic rclone last: {names}")
ok(fj.PROVIDER == "rclone", "a config without `provider` means the generic rclone provider")
backend = fj.cloud()
ok(type(backend).__name__ == "RcloneBackend" and backend.provider.name == "rclone", "factory builds the rclone backend")
ok(fj.cloud() is backend, "the backend is built once and reused")
ok(isinstance(backend, StorageBackend) and isinstance(backend, PasswordProtected), "rclone backend implements both interfaces")
filejump = fjcloud.get_provider("filejump")
caps = fjcloud.create_backend(fj, "filejump").capabilities
ok(not caps.modtimes and not caps.hashes and caps.server_side_move and caps.live_progress,
   "FileJump: no modtimes/hashes (size-only), server-side moves, live progress via rclone")
ok(backend.capabilities.modtimes, "generic rclone keeps the defaults")
ok(filejump.matches("webdav") and not filejump.matches("drive"), "FileJump recognises WebDAV remotes")
ok("uploads.filejump.com/dav" in filejump.setup_help, "FileJump setup help has the WebDAV address")
ok(backend.location(Area.VERSIONS) == "filejump:Backup_test_Versions", "areas map to the configured locations")

print("== switching provider ==")
fj.save_config({("backup", "provider"): "filejump"})
ok(fj.PROVIDER == "filejump" and fj.cloud() is not backend and fj.cloud().provider.name == "filejump",
   "saving the config rebuilds the backend for the new provider")

print("== errors ==")
try:
    fjcloud.get_provider("nope")
    ok(False, "unknown provider rejected")
except fjcloud.UnknownName as e:
    ok("filejump" in str(e) and "rclone" in str(e), "unknown provider rejected, listing the available ones")
fj.save_config({("backup", "provider"): "nope"})
ok(any("Unknown cloud service 'nope'" in p for p in fj.config_problems()), "unknown provider shows up as a config problem")


@fjcloud.register_provider
class Orphan(Provider):
    name = "orphan"
    display_name = "Orphan"
    backend = "missing-backend"


try:
    fjcloud.create_backend(fj, "orphan")
    ok(False, "provider without its backend rejected")
except fjcloud.UnknownName as e:
    ok("missing-backend" in str(e), "provider whose backend isn't installed rejected clearly")

print("== adding a service ==")


@fjcloud.register_backend("memory")
class MemoryBackend(StorageBackend):
    """The smallest possible backend: enough to show a new one plugs in without touching the app."""
    def __init__(self, settings, provider):
        super().__init__(settings, provider)
        self.files = {a: {} for a in Area}

    def upload(self, rels):
        for r in rels:
            self.files[Area.BACKUP][r] = os.path.getsize(os.path.join(self.settings.HOME, r))
        return Result(0)

    def sizes(self, area, rels):
        return {r: self.files[area][r] for r in rels if r in self.files[area]}

    def iter_sizes(self, area):
        yield from self.files[area].items()

    def mirror(self, never_delete): return Result(0)
    def download(self, area, rels, dest_root): return Result(0)
    def download_one(self, area, rel, local_path): return Result(0)
    def upload_one(self, local_path, area, rel): return Result(0)
    def move(self, src, dst, rels): return Result(0)
    def move_one(self, src, src_rel, dst, dst_rel): return Result(0)
    def copy_one(self, src, src_rel, dst, dst_rel): return Result(0)
    def delete(self, area, rels): return Result(0)
    def prune(self, area, older_than_days): return Result(0)
    def list_dirs(self, area): return []


@fjcloud.register_provider
class MemoryCloud(Provider):
    name = "memory"
    display_name = "Memory Cloud"
    backend = "memory"
    capability_overrides = {"hashes": False}


fj.save_config({("backup", "provider"): "memory", ("backup", "remote"): "mem:files",
                ("backup", "archive"): "mem:versions", ("backup", "cloud_only"): "mem:online"})
b = fj.cloud()
ok(isinstance(b, MemoryBackend) and not b.capabilities.hashes, "a new provider + backend is picked up from the config")
ok("Memory Cloud" in [p.display_name for p in fjcloud.all_providers()], "and is offered in setup/Settings")
open(f"{T}/home/a.txt", "w").write("hello")
b.upload(["a.txt"])
ok(fj.build_manifest() and b.sizes(Area.BACKUP, ["a.txt", "b.txt"]) == {"a.txt": 5}, "app code works through it")
ok(not isinstance(b, PasswordProtected) and b.accounts() == [] and b.live_progress() is None,
   "optional parts default to 'not supported'")
ok(fj.cloud().split_location("mem:files") == ("mem:", "files"), "default location syntax")
try:
    class Incomplete(StorageBackend):
        pass
    Incomplete(fj, MemoryCloud())
    ok(False, "a backend missing operations can't be created")
except TypeError:
    ok(True, "a backend missing operations can't be created")

shutil.rmtree(T, ignore_errors=True)
print(f"\n{'ALL PASSED' if not fails else f'{fails} FAILED'}")
sys.exit(1 if fails else 0)
