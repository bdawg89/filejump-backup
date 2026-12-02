"""End-to-end test of FileJump Backup against local folders standing in for the cloud remote.

Needs only python3 and rclone; nothing outside a temporary folder is touched. Run: python3 tests/test_e2e.py
With --backend fake it runs everything through tests/fake_backend.py instead of rclone, proving the app
only reaches the cloud through the StorageBackend interface.
"""
import importlib.machinery
import importlib.util
import os
import shutil
import sqlite3
import subprocess
import sys
import tempfile
import time
import types

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
T = tempfile.mkdtemp(prefix="filejump-test-")
for d in ("home/Documents/sub", "home/Pictures", "home/.cache/thing", "remote/laptop", "remote/cloud",
          "remote/archive", "xdg-config"):
    os.makedirs(f"{T}/{d}")
open(f"{T}/excludes.txt", "w").write("/.cache/**\n*.tmp\nnode_modules/**\n")
open(f"{T}/config.ini", "w").write(f"""
[backup]
provider = {"test-local" if "--backend=fake" in sys.argv or sys.argv[-2:] == ["--backend", "fake"] else "rclone"}
source = {T}/home
remote = {T}/remote/laptop
cloud_only = {T}/remote/cloud
archive = {T}/remote/archive
never_delete = Pictures, Documents, NotThere
excludes_file = {T}/excludes.txt
[schedule]
nightly_time = 03:30
nightly_wait_hours = 0.0005
[rclone]
rclone = {shutil.which("rclone")}
config_file = /dev/null
transfers = 4
checkers = 8
[app]
cloud_name = TestCloud
live_progress_port = 0
[paths]
state_dir = {T}/home/.local/state/fjb
log_dir = {T}/home/.local/state/fjb/logs
lock_file = {T}/lock
""")
os.environ["FILEJUMP_BACKUP_CONFIG"] = f"{T}/config.ini"
os.environ["FILEJUMP_RUNNER"] = "inline"  # queued jobs run in this process, never via the real worker
os.environ["XDG_CONFIG_HOME"] = f"{T}/xdg-config"
sys.path.insert(0, f"{REPO}/lib")
import fjbackup as fj  # noqa: E402
FAKE = fj.PROVIDER == "test-local"
if FAKE:
    sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
    import fake_backend  # noqa: E402,F401  (registers the test-local backend)
print(f"(backend: {fj.cloud().name})")

notes = []
fj.notify = lambda summary, body="", urgency=1, icon="": notes.append(summary)


def load(name, path):
    loader = importlib.machinery.SourceFileLoader(name, path)
    mod = importlib.util.module_from_spec(importlib.util.spec_from_loader(name, loader))
    loader.exec_module(mod)
    return mod


cli = load("filejump_cli", f"{REPO}/bin/filejump")
started = []
cli.start_quick_sync = lambda: started.append(1)  # never touch the real systemd from a test
cli.RUNNER = "inline"  # run queued jobs in this process; blocked ones wait until the test unblocks them
import fjqueue  # noqa: E402
quick = load("quick_sync", f"{REPO}/bin/filejump-sync")
nightly = load("nightly", f"{REPO}/bin/filejump-nightly")


class FakeUI:
    answers, choice, msgs = [], None, []
    def info(self, m): self.msgs.append(("info", m))
    def error(self, m): self.msgs.append(("error", m))
    def question(self, m, ok="OK"): return self.answers.pop(0) if self.answers else True
    def choose(self, text, cols, rows, ok): self.msgs.append(("choose", rows)); return self.choice
    def progress(self, t): pass
    def done(self): pass


ui = cli.ui = FakeUI()
H, R, C, A = fj.HOME, fj.REMOTE, fj.CLOUD_ONLY, fj.ARCHIVE_ROOT
fails = 0


def ok(cond, label):
    global fails
    fails += not cond
    print(("PASS " if cond else "FAIL ") + label)


def write(rel, text, root=H):
    os.makedirs(os.path.dirname(f"{root}/{rel}"), exist_ok=True)
    open(f"{root}/{rel}", "w").write(text)


def read(path):
    return open(path).read() if os.path.exists(path) else None


def manifest():
    return dict(sqlite3.connect(fj.MANIFEST).execute("select path, size from files"))


print("== config ==")
ok(fj.CONFIGURED and fj.HOME == f"{T}/home" and fj.NEVER_DELETE == ["Pictures", "Documents", "NotThere"], "config loaded")
ok(FAKE and fj.config_problems() == [] or fj.config_problems() == [f"remote = '{T}/remote/laptop' must look like REMOTE:folder (an rclone remote and a folder).",
                            f"cloud_only = '{T}/remote/cloud' must look like REMOTE:folder (an rclone remote and a folder).",
                            f"archive = '{T}/remote/archive' must look like REMOTE:folder (an rclone remote and a folder)."],
   "config check: rclone flags plain paths (the test uses them on purpose); the test backend accepts them")
fj.config_problems = lambda: []  # local folders stand in for the remote below
ok(fj.Excludes().file_excluded(".local/state/fjb/logs/backup-x.log"), "the app's own state/logs are always excluded")
assert fj.build_manifest() and manifest() == {}

print("== 15-minute sync ==")
write("Documents/report.txt", "v1 report")
write("Documents/sub/deep.txt", "deep")
write("Pictures/cat.jpg", "JPEGDATA")
write(".cache/thing/junk", "cache")
write("Documents/scratch.tmp", "tmp")
ok(quick.main() == 0, "quick sync exits 0")
ok(read(f"{R}/Documents/report.txt") == "v1 report" and read(f"{R}/Pictures/cat.jpg") == "JPEGDATA", "new files uploaded")
ok(not os.path.exists(f"{R}/.cache") and not os.path.exists(f"{R}/Documents/scratch.tmp"), "excluded files not uploaded")
ok(manifest().get("Documents/report.txt") == 9, "manifest updated -> badge shows synced")

time.sleep(1.1)
write("Documents/report.txt", "v2 report, longer")
os.makedirs(f"{T}/elsewhere", exist_ok=True)
write("old-photo.jpg", "OLDPHOTO", root=f"{T}/elsewhere")
os.utime(f"{T}/elsewhere/old-photo.jpg", (1e9, 1e9))
subprocess.run(["cp", "-p", f"{T}/elsewhere/old-photo.jpg", f"{H}/Pictures/old-photo.jpg"], check=True)
ok(quick.main() == 0 and read(f"{R}/Documents/report.txt") == "v2 report, longer", "edited file re-uploaded")
today = time.strftime("%Y-%m-%d")
ok(read(f"{A}/{today}/Documents/report.txt") == "v1 report", "previous version kept in archive")
ok(read(f"{R}/Pictures/old-photo.jpg") == "OLDPHOTO", "copied photo with a 2001 mtime still uploaded (ctime)")

fj.write_state("paused-until", str(int(time.time()) + 3600))
write("Documents/while-paused.txt", "p")
quick.main()
ok(not os.path.exists(f"{R}/Documents/while-paused.txt"), "paused: nothing uploaded")
os.remove(fj.PAUSED_FILE)
quick.main()
ok(os.path.exists(f"{R}/Documents/while-paused.txt"), "resumed: catches up")

def running_blocker():
    """Pretend a sync is running and still scanning (it claims everything)."""
    job = fjqueue.add("sync")
    fjqueue.update(job, state="running", pid=os.getpid())
    return job


def clear_queue():
    for job in fjqueue.jobs():
        fjqueue.finish(job, "cancelled")


blocker = running_blocker()
write("Documents/while-locked.txt", "l")
ok(quick.main() == 0 and not os.path.exists(f"{R}/Documents/while-locked.txt"), "a sync waits while another one runs")
ok([(j["kind"], j["state"]) for j in fjqueue.jobs()] == [("sync", "running"), ("sync", "queued")], "...queued behind it")
clear_queue()

print("== the action queue ==")
fjqueue.publish_busy({"Documents/while-locked.txt"})  # a sync is uploading this file right now
ui.msgs.clear(); notes.clear()
ok(cli.main(["backup", f"{H}/Documents/while-locked.txt"]) == 0 and not ui.msgs and not os.path.exists(f"{R}/Documents/while-locked.txt"),
   "an action on a file being uploaded waits in the queue: no error")
ok(len(fjqueue.jobs()) == 1 and notes == ["Waiting to run"], "...and says so, once")
write("Documents/other.txt", "other")
ok(cli.main(["backup", f"{H}/Documents/other.txt"]) == 0 and read(f"{R}/Documents/other.txt") == "other",
   "actions on other files run right away, alongside the upload")
ok(len(fjqueue.jobs()) == 1 and notes.count("Waiting to run") == 1, "the waiting one is still queued (and not announced again)")
ok(cli.main(["backup", f"{H}/Documents"]) == 0 and len(fjqueue.jobs()) == 2,
   "a folder containing a busy file waits too")
fjqueue.clear_busy()  # that sync is done
ok(cli.main(["run-queue"]) == 0 and read(f"{R}/Documents/while-locked.txt") == "l" and fjqueue.jobs() == [],
   "once the sync is done the queue runs, in order")
fjqueue.publish_busy(everything=True)  # the nightly backup
write("Documents/night.txt", "n")
cli.main(["backup", f"{H}/Documents/night.txt"])
job = fjqueue.jobs()[0]
ok(not os.path.exists(f"{R}/Documents/night.txt") and fjqueue.label(job) == "Back up now: night.txt",
   "during the nightly backup everything waits")
ok(cli.main(["queue", "cancel", job["id"]]) == 0 and fjqueue.jobs() == [], "a waiting action can be cancelled")
fjqueue.clear_busy()

print("== quick sync when an upload reports errors ==")
B = fj.cloud()
real_upload = B.upload
def flaky(rels, fail=(), vanish=(), change=()):
    r = real_upload([x for x in rels if x not in fail])
    for v in vanish: os.remove(f"{H}/{v}")
    for c in change: write(c, "changed during upload, much longer now")
    r.returncode = 1
    return r
time.sleep(1.1)
write("Documents/gone.txt", "temp"); write("Documents/churn.txt", "c1"); write("Documents/fine.txt", "fine")
B.upload = lambda rels: flaky(rels, fail=("Documents/gone.txt", "Documents/churn.txt"),
                              vanish=("Documents/gone.txt",), change=("Documents/churn.txt",))
before = fj.read_time("quick-last-failure")
ok(quick.main() == 0 and fj.read_time("quick-last-failure") == before, "vanished / changed-mid-upload files are not a failure")
ok(manifest().get("Documents/fine.txt") == 4 and "Documents/churn.txt" not in manifest(), "manifest only records confirmed uploads")
B.upload = real_upload
ok(quick.main() == 0 and read(f"{R}/Documents/churn.txt") == "changed during upload, much longer now", "next run picks up the changed file")
time.sleep(1.1)
write("Documents/stuck.txt", "server rejected me")
B.upload = lambda rels: flaky(rels, fail=("Documents/stuck.txt",))
failures_before = fj.read_time("quick-last-failure")
ok(quick.main() == 0 and fj.read_time("quick-last-failure") == failures_before, "an untouched file that failed...")
retry = [j for j in fjqueue.jobs() if j["kind"] == "retry"]
ok(len(retry) == 1 and fjqueue.label(retry[0]) == "Retry failed uploads: stuck.txt"
   and 250 < retry[0]["not_before"] - time.time() <= 300, "...gets a retry job in 5 minutes")
fjqueue.update(retry[0], not_before=0)  # (5 minutes later)
cli.main(["run-queue"])
retry = [j for j in fjqueue.jobs() if j["kind"] == "retry"]
ok(len(retry) == 1 and (retry[0]["extra"]["attempt"], round((retry[0]["not_before"] - time.time()) / 60)) == (2, 15),
   "still failing: the next try waits 15 minutes")
B.upload = real_upload
fjqueue.update(retry[0], not_before=0)
cli.main(["run-queue"])
ok(read(f"{R}/Documents/stuck.txt") == "server rejected me" and not fjqueue.jobs()
   and manifest().get("Documents/stuck.txt") == 18, "the retry uploads it once it works")
B.upload = lambda rels: flaky(rels, fail=("Documents/stuck2.txt",))
write("Documents/stuck2.txt", "never works")
fjqueue.add("retry", [f"{H}/Documents/stuck2.txt"], {"attempt": 5})
notes.clear()
cli.main(["run-queue"])
ok(fj.read_time("quick-last-failure") > failures_before and notes == ["Some files couldn't be backed up"]
   and not fjqueue.jobs(), "out of retries: reported as a failure")
B.upload = real_upload
quick.main()

print("== back up now ==")
ok(cli.main(["backup", f"{H}/Documents/while-locked.txt"]) == 0 and os.path.exists(f"{R}/Documents/while-locked.txt"), "back up now uploads the file")

print("== free up space ==")
write("Documents/sub/never-synced.txt", "not yet uploaded")
SUB_FILES = [f"{H}/Documents/sub/deep.txt", f"{H}/Documents/sub/never-synced.txt"]  # files, not the folder:
ui.answers = [False]                                                                    # (a folder becomes one
cli.main(["free", *SUB_FILES])                                                          # shortcut; tested later)
ok(os.path.exists(f"{H}/Documents/sub/deep.txt"), "cancel at the confirm dialog leaves everything")
ok(cli.main(["free", *SUB_FILES]) == 0, "free files")
for name, text in (("deep.txt", "deep"), ("never-synced.txt", "not yet uploaded")):
    ok(not os.path.exists(f"{H}/Documents/sub/{name}") and fj.is_placeholder(f"{H}/Documents/sub/{name}.cloud"),
       f"{name}: local copy replaced by placeholder")
    ok(read(f"{C}/Documents/sub/{name}") == text and not os.path.exists(f"{R}/Documents/sub/{name}"),
       f"{name}: moved to Cloud_Only (out of the synced area)")
ok("Documents/sub/deep.txt" not in manifest(), "manifest row removed")
ok(cli.main(["free", *(f + ".cloud" for f in SUB_FILES)]) == 0 and any("nothing here to free" in m[1] for m in ui.msgs),
   "freeing placeholders again is a no-op")

print("== nightly backup ==")
write("notes/todo.txt", "todo")
write("Documents/proj/node_modules/lib.js", "js")
write("Documents/remove-me.txt", "keep me in the backup")
write("Pictures/remove-me.jpg", "keep me too")
ok(nightly.main() == 0 and read(f"{R}/notes/todo.txt") == "todo", "nightly uploads new files")
ok(read(f"{C}/Documents/sub/deep.txt") == "deep", "online-only copy untouched by the nightly backup")
ok(not os.path.exists(f"{R}/Documents/proj/node_modules"), "excludes apply inside never-delete folders too")
ok(not os.path.exists(f"{R}/.local/state/fjb"), "the app's own state/logs aren't uploaded")
ok(fj.read_time("last-success") > 0 and "Nightly backup finished" in notes, "success recorded and notified")
ok(manifest().get("notes/todo.txt") == 4 and "Documents/sub/deep.txt" not in manifest(), "badge list rebuilt from the remote")
for f in ("notes/todo.txt", "Documents/remove-me.txt", "Pictures/remove-me.jpg"):
    os.remove(f"{H}/{f}")
ok(nightly.main() == 0 and not os.path.exists(f"{R}/notes/todo.txt"), "deleted file removed from the backup")
ok(read(f"{A}/{time.strftime('%Y-%m-%d')}/notes/todo.txt") == "todo", "...but kept in the archive")
ok(read(f"{R}/Documents/remove-me.txt") and read(f"{R}/Pictures/remove-me.jpg"), "never-delete folders keep deleted files")
fj.write_state("paused-until", str(int(time.time()) + 600))
before = fj.read_time("last-start")
ok(nightly.main() == 0 and fj.read_time("last-start") == before, "paused: the nightly backup waits")
os.remove(fj.PAUSED_FILE)
time.sleep(1.1)  # (last-start is kept to the second)
ok(nightly.main() == 0 and fj.read_time("last-start") > before and len(fjqueue.history(50)) and not fjqueue.jobs(),
   "resumed: it runs (not added twice)")
ok([j["kind"] for j in fjqueue.history(5)][::-1] == ["mirror", "rebuild-manifest", "refresh-folders", "prune-versions",
                                                      "tidy-logs"], "nightly steps run in order")
before = fj.read_time("last-start")
blocker = running_blocker()  # a sync is running
ok(nightly.main() == 0 and fj.read_time("last-start") == before, "nightly_wait_hours set: it waits behind a running sync")
time.sleep(2)  # ...longer than nightly_wait_hours (1.8 s here)
fjqueue.finish(blocker, "done")
cli.main(["run-queue"])
states = {j["kind"]: j["state"] for j in reversed(fjqueue.history(5))}  # newest wins
ok(fj.read_time("last-start") == before and states["mirror"] == "cancelled" and states["prune-versions"] == "cancelled",
   "...and gives up after that long (old versions aren't pruned)")
fj.NIGHTLY_WAIT_HOURS = 0  # 0: as long as it takes
blocker = running_blocker()
nightly.main()
time.sleep(2)
fjqueue.finish(blocker, "done")
cli.main(["run-queue"])
ok(fj.read_time("last-start") > before, "nightly_wait_hours = 0: waits for the running sync, then backs up instead of skipping")
fj.NIGHTLY_WAIT_HOURS = 0.0005
good_manifest = manifest()
real_remote, fj.REMOTE = fj.REMOTE, "nosuchremote:x"
ok(nightly.main() != 0 and fj.read_time("last-failure") > 0 and "Backup FAILED" in notes, "failure recorded and notified")
ok(manifest() == good_manifest, "badge list kept when the remote can't be listed")
fj.REMOTE = real_remote

print("== download (always keep on this device) ==")
got = cli.cmd_download([f"{H}/Documents/sub/deep.txt.cloud"])
ok(got == [f"{H}/Documents/sub/deep.txt"] and read(got[0]) == "deep", "placeholder download restores the file")
ok(not os.path.exists(f"{H}/Documents/sub/deep.txt.cloud"), "placeholder removed")
ok(read(f"{R}/Documents/sub/deep.txt") == "deep" and not os.path.exists(f"{C}/Documents/sub/deep.txt"), "moved back into the backup server-side")
ok(not os.path.exists(f"{R}/Documents/sub/deep.txt.cloud"), "backed-up placeholder copy tidied")
ok(manifest().get("Documents/sub/deep.txt") == 4, "manifest says synced again")
os.rename(f"{H}/Documents/sub/never-synced.txt.cloud", f"{H}/Documents/moved.txt.cloud")
got = cli.cmd_download([f"{H}/Documents"])
ok(got == [f"{H}/Documents/moved.txt"] and read(got[0]) == "not yet uploaded", "renamed/moved placeholder downloads to its new place")
ok(read(f"{R}/Documents/moved.txt") == "not yet uploaded" and not os.listdir(f"{C}/Documents/sub"), "and lands under the new name in the backup")
write("Documents/clash.txt", "short")
cli.cmd_free([f"{H}/Documents/clash.txt"])
write("Documents/clash.txt", "a different local file")
ui.msgs.clear()
ok(cli.cmd_download([f"{H}/Documents/clash.txt.cloud"]) == [] and read(f"{H}/Documents/clash.txt") == "a different local file"
   and ui.msgs[-1][0] == "error", "won't overwrite a local file with the same name")

print("== version history ==")
os.makedirs(f"{A}/2026-01-05/Documents")
write("2026-01-05/Documents/report.txt", "ancient report", root=A)
ui.choice = None
cli.cmd_history([f"{H}/Documents/report.txt"])
rows = ui.msgs[-1][1]
ok([r[0] for r in rows] == [today, "2026-01-05"], "lists versions newest first")
ok(read(f"{H}/Documents/report.txt") == "v2 report, longer", "cancel changes nothing")
ui.choice = "2026-01-05"
cli.cmd_history([f"{H}/Documents/report.txt"])
ok(read(f"{H}/Documents/report.txt") == "ancient report", "restore replaces the local file")
ok(read(f"{R}/Documents/report.txt") == "ancient report", "backup updated to the restored version")
saved = [d for d in os.listdir(A) if d.startswith(today) and read(f"{A}/{d}/Documents/report.txt") == "v2 report, longer"]
ok(len(saved) == 1 and read(f"{A}/{today}/Documents/report.txt") == "v1 report", f"current version saved as {saved}, without overwriting today's v1")
ok(not os.path.exists(f"{H}/Documents/report.txt.filejump-restore"), "no temp file left")
ui.msgs.clear()
cli.cmd_history([f"{H}/Documents/sub/deep.txt"])
ok(ui.msgs[-1][0] == "info" and "No older versions" in ui.msgs[-1][1], "file with no versions says so")

print("== pause / resume ==")
cli.start_quick_sync = lambda: notes.append("started")  # (pause/resume checks this)
cli.cmd_pause(["2"])
ok(fj.paused_until() and abs(fj.paused_until() - time.time() - 7200) < 5, "pause 2h writes resume time")
cli.cmd_resume([])
ok(fj.paused_until() is None and "started" in notes, "resume clears pause and starts a sync")

print("== moved and renamed files ==")
B = fj.cloud()
uploaded = []
real_upload = B.upload
B.upload = lambda rels: (uploaded.extend(rels), real_upload(rels))[1]
BIG = 1_200_000
time.sleep(1.1)
os.makedirs(f"{H}/Videos/trip")
for name in ("a.mov", "b.mov"):
    open(f"{H}/Videos/trip/{name}", "wb").write(os.urandom(BIG))
write("Videos/trip/small.txt", "small")
write("Pictures/big.jpg", "x" * BIG)
ok(nightly.main() == 0 and manifest().get("Videos/trip/a.mov") == BIG, "big files backed up")
time.sleep(1.1)
os.rename(f"{H}/Videos/trip", f"{H}/Videos/holiday")  # renaming a folder keeps its files' ctime
uploaded.clear()
ok(quick.main() == 0 and os.path.exists(f"{R}/Videos/holiday/a.mov") and os.path.exists(f"{R}/Videos/holiday/b.mov")
   and not os.path.exists(f"{R}/Videos/trip/a.mov"), "renamed folder: big files moved in the cloud within one sync")
ok(not {"Videos/holiday/a.mov", "Videos/holiday/b.mov"} & set(uploaded), f"...without uploading them again (uploaded: {uploaded})")
m = manifest()
ok(m.get("Videos/holiday/a.mov") == BIG and "Videos/trip/a.mov" not in m, "manifest follows the move")
os.rename(f"{H}/Pictures/big.jpg", f"{H}/Videos/big.jpg")
uploaded.clear()
ok(quick.main() == 0 and read(f"{R}/Videos/big.jpg") == "x" * BIG and read(f"{R}/Pictures/big.jpg") == "x" * BIG
   and "Videos/big.jpg" not in uploaded, "moved out of a never-delete folder: copied in the cloud, original kept")
time.sleep(1.1)
os.makedirs(f"{H}/one"); os.makedirs(f"{H}/two")
os.rename(f"{H}/Videos/holiday/b.mov", f"{H}/one/b.mov")
open(f"{H}/two/b.mov", "wb").write(os.urandom(BIG))  # same name and size, different file
uploaded.clear()
ok(quick.main() == 0 and {"one/b.mov", "two/b.mov"} <= set(uploaded), "ambiguous match (two candidates): uploaded, not moved")
ok(not os.path.exists(f"{R}/Videos/holiday/b.mov") and os.path.exists(f"{A}/{time.strftime('%Y-%m-%d')}/Videos/holiday/b.mov"),
   "...and the old one, deleted here, went to version history (not moved onto either)")
time.sleep(1.1)
os.rename(f"{H}/Videos/holiday/small.txt", f"{H}/Videos/small-moved.txt")
uploaded.clear()
ok(quick.main() == 0 and "Videos/small-moved.txt" in uploaded, "small files are simply uploaded")
os.rename(f"{H}/Videos/holiday", f"{H}/Videos/holiday-2026")
uploaded.clear()
ok(nightly.main() == 0 and os.path.exists(f"{R}/Videos/holiday-2026/a.mov") and not os.path.exists(f"{R}/Videos/holiday/a.mov"),
   "nightly backup moves renamed folders too")
ok(not os.path.exists(f"{A}/{time.strftime('%Y-%m-%d')}/Videos/holiday/a.mov"),
   "...rather than re-uploading (a re-upload would have archived the old path)")
B.upload = real_upload

print("== folder badges ==")
import fjfolders  # noqa: E402
def folder(rel):
    db = sqlite3.connect(fjfolders.path())
    row = db.execute("select state from folders where path = ?", (rel,)).fetchone()
    db.close()
    return row[0] if row else None
write("Album/2025/a.jpg", "a"); write("Album/2025/b.jpg", "bb"); write("Album/notes.txt", "n")
ok(quick.main() == 0 and folder("Album") == folder("Album/2025") == fjfolders.SYNCED, "15-minute sync records folders as backed up")
ok(folder(".cache") is None and folder(".cache/thing") is None, "excluded folders aren't listed")
write("Album/2025/c.jpg", "new")
ok(fjfolders.refresh() and folder("Album/2025") == folder("Album") == fjfolders.PENDING and folder("Documents") == fjfolders.SYNCED,
   "a new file marks its folders (only) as waiting")
ok(quick.main() == 0 and folder("Album/2025") == folder("Album") == fjfolders.SYNCED, "uploaded: backed up again")
started.clear()
cli.start_quick_sync = lambda: started.append(1)
ui.answers = [True]
cli.main(["free", *(f"{H}/Album/2025/{n}" for n in ("a.jpg", "b.jpg", "c.jpg"))])
ok(any(j["kind"] == "refresh-folders" for j in fjqueue.history(5)), "a right-click action refreshes the folder badges")
ok(fjfolders.refresh() and folder("Album/2025") == fjfolders.CLOUD and folder("Album") == fjfolders.SYNCED,
   "folder of freed files shows as online-only; its parent (with notes.txt still here) as backed up")
ui.answers = [True]
cli.main(["free", f"{H}/Album/2025"])  # already all online-only: becomes one shortcut
ok(fjfolders.refresh() and folder("Album/2025") is None and fj.is_folder_placeholder(f"{H}/Album/2025.cloud")
   and folder("Album") == fjfolders.SYNCED, "freeing that folder turns it into a shortcut (no folder badge needed)")
fj.write_state("paused-until", str(int(time.time()) + 600))
write("Album/later.txt", "while paused")
ok(quick.main() == 0 and folder("Album") == fjfolders.PENDING and not os.path.exists(f"{R}/Album/later.txt"),
   "paused: nothing uploads, but folder badges still update")
os.remove(fj.PAUSED_FILE)
ok(nightly.main() == 0 and folder("Album") == fjfolders.SYNCED, "nightly backup refreshes folder badges too")

print("== freeing a whole folder: one shortcut ==")
B = fj.cloud()
write("Trip/day1/a.jpg", "AAAA"); write("Trip/day1/b.jpg", "BB"); write("Trip/notes.txt", "notes")
os.makedirs(f"{H}/Trip/empty/inner")
quick.main()
cli.cmd_free([f"{H}/Trip/day1/b.jpg"])  # freed earlier on its own...
os.rename(f"{H}/Trip/day1/b.jpg.cloud", f"{H}/Trip/b-renamed.jpg.cloud")  # ...and its placeholder moved
ui.answers = [True]
cli.main(["free", f"{H}/Trip"])
ok(not os.path.exists(f"{H}/Trip") and fj.is_folder_placeholder(f"{H}/Trip.cloud"), "freed folder replaced by one shortcut, Trip.cloud")
info = fj.read_folder_placeholder(f"{H}/Trip.cloud")
ok(sorted(i for _, _, i in info["files"]) == ["b-renamed.jpg", "day1/a.jpg", "notes.txt"] and "empty/inner" in info["dirs"],
   "shortcut lists every file (incl. the one freed earlier, under its new name) and empty folders")
ok(read(f"{C}/Trip/day1/a.jpg") == "AAAA" and read(f"{C}/Trip/day1/b.jpg") == "BB" and not os.path.exists(f"{R}/Trip/day1/a.jpg"),
   "files are in online-only storage, out of the backup")
ok(quick.main() == 0 and os.path.exists(f"{R}/Trip.cloud"), "the shortcut itself gets backed up")

opened = []
real_subprocess = cli.subprocess
cli.subprocess = types.SimpleNamespace(Popen=lambda argv, **kw: opened.append(argv), run=real_subprocess.run,
                                       DEVNULL=real_subprocess.DEVNULL, PIPE=real_subprocess.PIPE)
cli.cmd_open([f"{H}/Trip.cloud"])
cli.subprocess = real_subprocess
ok(read(f"{H}/Trip/day1/a.jpg") == "AAAA" and read(f"{H}/Trip/b-renamed.jpg") == "BB" and read(f"{H}/Trip/notes.txt") == "notes",
   "double-click: whole folder downloaded, renamed file to its new place")
ok(os.path.isdir(f"{H}/Trip/empty/inner") and not os.path.exists(f"{H}/Trip.cloud"), "empty folders recreated, shortcut gone")
ok(opened == [["xdg-open", f"{H}/Trip"]], f"the folder (not each file) is opened: {opened}")
ok(read(f"{R}/Trip/day1/a.jpg") == "AAAA" and read(f"{R}/Trip/b-renamed.jpg") == "BB" and not os.path.exists(f"{C}/Trip/day1/a.jpg"),
   "cloud copies moved back into the backup")
ok(not os.path.exists(f"{R}/Trip.cloud"), "the backed-up copy of the shortcut is tidied")

write("Trip/day1/node_modules/x.js", "js")  # excluded: never backed up, so it can't go online-only
ui.answers = [True]; ui.msgs.clear()
cli.main(["free", f"{H}/Trip"])
ok(os.path.isdir(f"{H}/Trip") and fj.is_placeholder(f"{H}/Trip/day1/a.jpg.cloud") and read(f"{H}/Trip/day1/node_modules/x.js") == "js",
   "a folder holding excluded files stays a folder, with a placeholder per freed file")
ok(any("stays a folder" in m[1] for m in ui.msgs if m[0] == "info"), "...and says why")
os.remove(f"{H}/Trip/day1/node_modules/x.js"); os.rmdir(f"{H}/Trip/day1/node_modules")
ui.answers = [True]
cli.main(["free", f"{H}/Trip"])
ok(fj.is_folder_placeholder(f"{H}/Trip.cloud") and not os.path.exists(f"{H}/Trip"), "freeing it again once everything is online-only makes the shortcut")

real_download = B.download
B.download = lambda area, rels, dest: real_download(area, [r for r in rels if not r.endswith("a.jpg")], dest)
ui.msgs.clear()
cli.cmd_download([f"{H}/Trip.cloud"])
B.download = real_download
ok(read(f"{H}/Trip/notes.txt") == "notes" and fj.is_placeholder(f"{H}/Trip/day1/a.jpg.cloud") and not os.path.exists(f"{H}/Trip.cloud"),
   "partly failed download: folder comes back, the missing file stays a placeholder inside it")
ok(ui.msgs and ui.msgs[-1][0] == "error", "...and the failure is reported")
cli.cmd_download([f"{H}/Trip/day1/a.jpg.cloud"])
ok(read(f"{H}/Trip/day1/a.jpg") == "AAAA", "the missing file downloads later as usual")

ui.answers = [True]
cli.main(["free", f"{H}/Trip"])
os.makedirs(f"{H}/Trip")  # a new folder with the same name
ui.msgs.clear()
ok(cli.cmd_download([f"{H}/Trip.cloud"]) == [] and fj.is_folder_placeholder(f"{H}/Trip.cloud") and ui.msgs[-1][0] == "error",
   "won't download over an existing folder of the same name")

os.rmdir(f"{H}/Trip")
class Stopped(Exception):
    pass
def stopped_download(area, rels, dest):  # like Stop on the job: some files here, one half-written, then killed
    real_download(area, [r for r in rels if r.endswith("notes.txt")], dest)
    write("Trip/day1/a.jpg", "AA")
    raise Stopped
B.download = stopped_download
try:
    cli.cmd_download([f"{H}/Trip.cloud"])
except Stopped:
    pass
B.download = real_download
ok(fj.downloading_folders() == ["Trip"] and "/Trip/**" in fj.builtin_excludes(), "a stopped folder download is remembered")
ok(quick.main() == 0 and not os.path.exists(f"{R}/Trip/notes.txt") and not os.path.exists(f"{R}/Trip/day1/a.jpg"),
   "...and its half-downloaded files aren't backed up")
ok(fj.Excludes().file_excluded("Trip/day1/a.jpg"), "...nor by the nightly check (same exclude rules)")
ui.msgs.clear()
cli.cmd_download([f"{H}/Trip.cloud"])
ok(read(f"{H}/Trip/day1/a.jpg") == "AAAA" and read(f"{H}/Trip/notes.txt") == "notes" and not os.path.exists(f"{H}/Trip.cloud"),
   "downloading it again carries on into the existing folder (the half-written file is fetched again)")
ok(fj.downloading_folders() == [] and read(f"{R}/Trip/day1/a.jpg") == "AAAA", "...then it's backed up as normal")

print("== free space before downloading ==")
ui.answers = [True]
cli.main(["free", f"{H}/Trip"])
real_usage = cli.shutil.disk_usage
cli.shutil.disk_usage = lambda p: types.SimpleNamespace(total=10**12, used=0, free=cli.SPARE_SPACE + 5)  # 5 bytes to spare
ui.msgs.clear()
ok(cli.cmd_download([f"{H}/Trip.cloud"]) == [] and fj.is_folder_placeholder(f"{H}/Trip.cloud") and not os.path.exists(f"{H}/Trip"),
   "a download that won't fit isn't started")
ok(ui.msgs and ui.msgs[-1][0] == "error" and "Not enough space to download Trip" in ui.msgs[-1][1]
   and "needs 11 bytes" in ui.msgs[-1][1], f"...and says how much it needs: {ui.msgs[-1:]}")
ok(fjqueue.jobs() == [], "...without queueing it")
cli.shutil.disk_usage = lambda p: types.SimpleNamespace(total=10**12, used=0, free=cli.SPARE_SPACE + 11)
cli.cmd_download([f"{H}/Trip.cloud"])
ok(read(f"{H}/Trip/day1/a.jpg") == "AAAA" and not os.path.exists(f"{H}/Trip.cloud"), "one that just fits downloads")
cli.shutil.disk_usage = real_usage

print("== drives mounted inside home ==")
write("CloudDrive/huge.bin", "cloud"); write("CloudDrive/sub/x.txt", "x"); write("DataDisk/keep.txt", "data")
write("My Share/doc.txt", "share")
open(f"{T}/mountinfo", "w").write(
    f"22 1 8:2 / / rw,relatime shared:1 - ext4 /dev/sda2 rw\n"
    f"40 22 0:50 / {H}/CloudDrive rw,nosuid,nodev - fuse.rclone filejump: rw,user_id=1000\n"
    f"41 40 0:51 / {H}/CloudDrive/sub rw - fuse.sshfs host: rw\n"
    f"42 22 8:17 / {H}/DataDisk rw - ext4 /dev/sdb1 rw\n"
    f"43 22 0:52 / {H}/My\\040Share rw - cifs //nas/share rw\n")
fj.MOUNTINFO = f"{T}/mountinfo"
ok(fj.other_mounts() == [("CloudDrive", "fuse.rclone"), ("My Share", "cifs")],
   f"network and FUSE mounts in home are found (not disk partitions, nested ones once): {fj.other_mounts()}")
scanned = {rel for rel, _ in fj.scan_source()}
ok("DataDisk/keep.txt" in scanned and not any(r.startswith(("CloudDrive/", "My Share/")) for r in scanned),
   "the scan skips them but keeps a disk partition mounted in home")
ok(quick.main() == 0 and not os.path.exists(f"{R}/CloudDrive") and not os.path.exists(f"{R}/My Share")
   and read(f"{R}/DataDisk/keep.txt") == "data", "the 15-minute sync doesn't back them up")
ok(nightly.main() == 0 and not os.path.exists(f"{R}/CloudDrive") and not os.path.exists(f"{R}/My Share"),
   "nor does the nightly check")
fj.MOUNTINFO = f"{T}/no-such-mountinfo"
shutil.rmtree(f"{H}/CloudDrive"); shutil.rmtree(f"{H}/My Share")
ok(fj.other_mounts() == [], "no mount list: nothing extra skipped")

print("== deletions within 15 minutes ==")
today = time.strftime("%Y-%m-%d")
write("Gone/one.txt", "one"); write("Gone/keep.txt", "keep"); write("Pictures/never.jpg", "never")
write("Album2/a.txt", "a"); write("Album2/b.txt", "b")
quick.main()
ok(all(os.path.exists(f"{R}/{p}") for p in ("Gone/one.txt", "Pictures/never.jpg", "Album2/a.txt")), "set up")
os.remove(f"{H}/Gone/one.txt"); os.remove(f"{H}/Pictures/never.jpg")
ok(quick.main() == 0 and not os.path.exists(f"{R}/Gone/one.txt") and read(f"{A}/{today}/Gone/one.txt") == "one",
   "a deleted file leaves the backup within one sync, into today's version history")
ok("Gone/one.txt" not in manifest() and read(f"{R}/Gone/keep.txt") == "keep", "manifest updated; other files untouched")
ok(read(f"{R}/Pictures/never.jpg") == "never", "never-delete folders keep deleted files")
open(fj.EXCLUDES_FILE, "a").write("/Gone/keep.txt\n")
ok(quick.main() == 0 and read(f"{R}/Gone/keep.txt") == "keep", "excluded files aren't treated as deleted (the nightly check handles them)")
notes.clear()
os.rename(f"{H}/Album2", f"{T}/Album2-away")  # e.g. on a drive that's unplugged
ok(quick.main() == 0 and read(f"{R}/Album2/a.txt") == "a" and read(f"{R}/Album2/b.txt") == "b",
   "a whole folder that vanished is held for the night...")
ok(notes == ["Not removing deleted files yet"], "...with one notification")
quick.main()
ok(notes == ["Not removing deleted files yet"], "...not repeated every 15 minutes")
os.rename(f"{T}/Album2-away", f"{H}/Album2")
ok(quick.main() == 0 and read(f"{R}/Album2/a.txt") == "a", "when it comes back, nothing was lost")

print("== systemd timers ==")
cli.cmd_install_units(["--no-enable"])
unit_dir = f"{T}/xdg-config/systemd/user"
timer = read(f"{unit_dir}/filejump-nightly.timer") or ""
ok("OnCalendar=*-*-* 03:30:00" in timer and "Persistent=true" in timer, "nightly timer uses nightly_time")
ok(os.path.join(fj.BINDIR, "filejump-nightly") in read(f"{unit_dir}/filejump-nightly.service"), "service runs the installed script")
ok("OnUnitActiveSec=15min" in read(f"{unit_dir}/filejump-sync.timer"), "sync timer every quick_sync_minutes")
fj.QUICK_SYNC_MINUTES = 0
cli.cmd_install_units(["--no-enable"])
ok(not os.path.exists(f"{unit_dir}/filejump-sync.timer"), "quick_sync_minutes = 0 removes the sync timer")

if FAKE:
    used = {c[0] for c in fake_backend.LocalFolderBackend.calls}
    ok({"upload", "mirror", "move", "move_one", "download", "download_one", "upload_one", "copy_one", "delete",
        "prune", "sizes", "iter_sizes", "list_dirs"} <= used, f"every backend operation was used ({len(used)})")

print(f"\n{'ALL PASSED' if not fails else f'{fails} FAILED'}; notifications sent: {notes}")
shutil.rmtree(T, ignore_errors=True)
sys.exit(1 if fails else 0)
