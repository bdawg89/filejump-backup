"""The Nautilus extension's badges and menu, driven without Nautilus (a stand-in replaces its API).

Needs python3 with PyGObject. Run: python3 tests/test_nautilus.py
"""
import importlib.util
import os
import shutil
import sqlite3
import sys
import tempfile
import types

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
T = tempfile.mkdtemp(prefix="filejump-nautilus-test-")
H = f"{T}/home"
for d in ("Photos/2025", "Docs", "Freed", ".cache/x", "Empty"):
    os.makedirs(f"{H}/{d}")
open(f"{T}/excludes.txt", "w").write("/.cache/**\n")
open(f"{T}/config.ini", "w").write(f"""
[backup]
source = {H}
remote = x:files
archive = x:versions
cloud_only = x:online
excludes_file = {T}/excludes.txt
[paths]
state_dir = {T}/state
log_dir = {T}/state/logs
""")
os.environ["FILEJUMP_BACKUP_CONFIG"] = f"{T}/config.ini"
sys.path.insert(0, f"{REPO}/lib")

import gi  # noqa: E402
gi.require_version("GLib", "2.0")
from gi.repository import GLib  # noqa: E402
import gi.repository  # noqa: E402

# ---- a stand-in for the Nautilus API the extension uses ----
nautilus = types.ModuleType("gi.repository.Nautilus")
nautilus.InfoProvider = type("InfoProvider", (), {})
nautilus.MenuProvider = type("MenuProvider", (), {})


class MenuItem:
    def __init__(self, name, label):
        self.name, self.label, self.handlers = name, label, []

    def connect(self, signal, handler):
        self.handlers.append(handler)


nautilus.MenuItem = MenuItem
sys.modules["gi.repository.Nautilus"] = nautilus
gi.repository.Nautilus = nautilus


class FakeFile:
    """What Nautilus passes for one file or folder."""
    def __init__(self, path):
        self.path, self.emblems, self.invalidated = path, [], 0

    def get_uri_scheme(self):
        return "file"

    def is_directory(self):
        return os.path.isdir(self.path)

    def get_location(self):
        return types.SimpleNamespace(get_path=lambda: self.path)

    def add_emblem(self, name):
        self.emblems.append(name)

    def invalidate_extension_info(self):
        self.invalidated += 1


import fjbackup as fj  # noqa: E402
import fjfolders  # noqa: E402

fails = 0


def ok(cond, label):
    global fails
    fails += not cond
    print(("PASS " if cond else "FAIL ") + label)


def write(rel, text):
    os.makedirs(os.path.dirname(f"{H}/{rel}"), exist_ok=True)
    open(f"{H}/{rel}", "w").write(text)


def badge(ext, rel):
    f = FakeFile(os.path.join(H, rel))
    ext.update_file_info(f)
    return {"emblem-filejump-synced": "synced", "emblem-filejump-pending": "pending",
            "emblem-filejump-cloud": "cloud"}.get(f.emblems[0] if f.emblems else None), f


def pump():
    ctx = GLib.MainContext.default()
    while ctx.pending():
        ctx.iteration(False)


write("Photos/2025/a.jpg", "aaaa")
write("Photos/2025/b.jpg", "bb")
write("Docs/new.txt", "not uploaded yet")
write(".cache/x/junk", "j")
fj.write_placeholder(f"{H}/Freed/movie.mkv.cloud", "Freed/movie.mkv", 123)
os.makedirs(fj.STATE_DIR, exist_ok=True)
db = sqlite3.connect(fj.MANIFEST)
db.execute("CREATE TABLE files (path TEXT PRIMARY KEY, size INTEGER NOT NULL) WITHOUT ROWID")
db.executemany("INSERT INTO files VALUES (?, ?)", [("Photos/2025/a.jpg", 4), ("Photos/2025/b.jpg", 2)])
db.commit()
db.close()

spec = importlib.util.spec_from_file_location("filejump_backup", f"{REPO}/nautilus/filejump_backup.py")
mod = importlib.util.module_from_spec(spec)  # the extension, from the checkout
spec.loader.exec_module(mod)
ext = mod.FileJumpBackup()

print("== files ==")
ok(badge(ext, "Photos/2025/a.jpg")[0] == "synced", "backed-up file: synced")
ok(badge(ext, "Docs/new.txt")[0] == "pending", "new file: waiting to upload")
ok(badge(ext, "Freed/movie.mkv.cloud")[0] == "cloud", "placeholder: online-only")
ok(badge(ext, ".cache/x/junk")[0] is None, "excluded file: no badge")
fj.write_folder_placeholder(f"{H}/Trip.cloud", "Trip", [("Trip/a.jpg", 5, "a.jpg")], [])
ok(badge(ext, "Trip.cloud")[0] == "cloud", "online-only folder shortcut: online-only")

print("== folders ==")
ext2 = mod.FileJumpBackup()  # fresh: nothing seen live yet
ok(badge(ext2, "Photos")[0] is None, "no folder status written yet: no folder badge")
ok(fjfolders.refresh(), "folder status written")
ok(badge(ext2, "Photos")[0] == "synced" and badge(ext2, "Photos/2025")[0] == "synced", "backed-up folders: synced")
ok(badge(ext2, "Docs")[0] == "pending", "folder with a file waiting: waiting")
ok(badge(ext2, "Freed")[0] == "cloud", "folder with only online-only files: online-only")
ok(badge(ext2, ".cache")[0] is None and badge(ext2, ".cache/x")[0] is None, "excluded folders: no badge")
ok(badge(ext2, "Empty")[0] is None, "folder with nothing to back up: no badge")

print("== a new file shows its folders as waiting straight away ==")
_, photos = badge(ext2, "Photos")
write("Photos/2025/c.jpg", "new photo")
ok(badge(ext2, "Photos/2025/c.jpg")[0] == "pending", "the new file is waiting")
pump()
ok(photos.invalidated >= 1, "Nautilus is told to redraw the Photos folder")
ok(badge(ext2, "Photos")[0] == "pending" and badge(ext2, "Photos/2025")[0] == "pending", "...which now shows waiting")
ok(badge(ext2, "Freed")[0] == "cloud", "other folders unaffected")
db = sqlite3.connect(fj.MANIFEST)
db.execute("INSERT INTO files VALUES ('Photos/2025/c.jpg', 9)")
db.commit()
db.close()
fjfolders.refresh()
ext2._refresh_if_manifest_changed()
ok(badge(ext2, "Photos")[0] == "synced", "after the next sync's folder status: synced again")

print("== right-click menu ==")
names = lambda files: [i.label for i in ext2.get_file_items([FakeFile(os.path.join(H, f)) for f in files])]  # noqa: E731
ok(names(["Photos"]) == ["Always keep on this device", "Free up space", "Back up now", "Don't back up"], "folder menu")
ok("Version history…" in names(["Photos/2025/a.jpg"]), "single file has version history")
ok(names(["Trip.cloud"]) == ["Always keep on this device"], "folder shortcut offers only Always keep on this device")
ok(names([".cache"]) == ["Always keep on this device", "Free up space", "Back up now", "Back up again"],
   "excluded folder offers Back up again")

shutil.rmtree(T, ignore_errors=True)
print(f"\n{'ALL PASSED' if not fails else f'{fails} FAILED'}")
sys.exit(1 if fails else 0)
