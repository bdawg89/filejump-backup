"""The action queue's rules: which jobs may run while a sync works, order, one runner, stale state.

Uses a temporary state folder. Run: python3 tests/test_queue.py
"""
import os
import shutil
import subprocess
import sys
import tempfile
import threading
import time

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
T = tempfile.mkdtemp(prefix="filejump-queue-test-")
H = f"{T}/home"
os.makedirs(H)
open(f"{T}/config.ini", "w").write(f"""
[backup]
source = {H}
[paths]
state_dir = {T}/state
log_dir = {T}/state/logs
""")
os.environ["FILEJUMP_BACKUP_CONFIG"] = f"{T}/config.ini"
sys.path.insert(0, f"{REPO}/lib")
import fjqueue as q  # noqa: E402

fails = 0


def ok(cond, label):
    global fails
    fails += not cond
    print(("PASS " if cond else "FAIL ") + label)


def names(jobs):
    return [os.path.basename(j["paths"][0]) for j in jobs]


print("== overlap ==")
ok(q.overlaps(["Pics"], {"Pics/a.jpg"}) and q.overlaps(["Pics/a.jpg"], {"Pics"}) and q.overlaps(["x"], {"x"}),
   "same path, inside, or containing")
ok(not q.overlaps(["Pics"], {"Pictures/a.jpg"}) and not q.overlaps([], {"a"}), "not a prefix match on names")
ok(q.job_rels({"paths": [f"{H}/Trip.cloud"]}) == ["Trip.cloud", "Trip"], "a placeholder also stands for what it brings back")

print("== which jobs may run ==")
a = q.add("backup", [f"{H}/Pics/a.jpg"])
b = q.add("free", [f"{H}/Docs"])
c = q.add("download", [f"{H}/Pics/a.jpg.cloud"])
ok(names(q.runnable(q.jobs())) == ["a.jpg", "Docs", "a.jpg.cloud"], "no sync: everything, oldest first")
q.publish_busy({"Pics/a.jpg"})
ok(names(q.runnable(q.jobs())) == ["Docs"], "sync on Pics/a.jpg: only the Docs job; both a.jpg jobs wait, in order")
q.publish_busy(everything=True)
ok(q.runnable(q.jobs()) == [], "nightly backup: everything waits")
q.clear_busy()
ok(len(q.runnable(q.jobs())) == 3, "sync done: all can run")
dead = subprocess.Popen(["true"]); dead.wait()
q._write_json(os.path.join(q.fj.STATE_DIR, "busy.json"), {"pid": dead.pid, "everything": True, "paths": []})
ok(q.busy() == (False, set()), "a sync that died doesn't block the queue")

print("== running the queue ==")
ran = []
ok(q.run(lambda j: ran.append(names([j])[0]), wait=False) == 3 and ran == ["a.jpg", "Docs", "a.jpg.cloud"] and q.jobs() == [],
   "runs every job in order and empties the queue")
q.add("backup", [f"{H}/x"])
ok(q.cancel(q.jobs()[0]["id"]) and q.jobs() == [], "cancel a waiting job")
q.publish_busy({"x"})
q.add("backup", [f"{H}/x"])
told = []
ok(q.run(lambda j: None, wait=False, on_wait=told.append) == 0 and len(told) == 1, "a blocked job: told once")
q.run(lambda j: None, wait=False, on_wait=told.append)
ok(len(told) == 1, "...and not again by the next runner")


def unblock():
    time.sleep(1.5)
    q.clear_busy()


threading.Thread(target=unblock).start()
t0 = time.time()
ok(q.run(lambda j: None, wait=True, poll=0.5) == 1 and time.time() - t0 >= 1.4, "waiting runner starts it once the sync is done")

print("== one runner at a time ==")
q.add("backup", [f"{H}/y"])
inner = []


def slow(job):
    inner.append(q.run(lambda j: None, wait=False))  # a second process trying to run the queue meanwhile
    ok(q.running_job()["id"] == job["id"], "the running job is visible (for the Activity window)")
    ok(not q.cancel(job["id"]), "a running job can't be cancelled")


q.run(slow, wait=False)
ok(inner == [None] and q.runner_alive() is False, "a second runner backs off; nobody runs it afterwards")

print("== the applet's status feed ==")
import json  # noqa: E402
import fjstatus  # noqa: E402
w = q.add("free", [f"{H}/Wedding"])
q.publish_busy({"Wedding/a.jpg"})
q.run(lambda j: None, wait=False)  # marks it as waiting (told)
data = json.loads(json.dumps(fjstatus.to_json(fjstatus.Status())))
ok({"icon", "status", "last", "paused", "syncing", "progress", "uploading", "queue", "recent", "log"} <= set(data),
   "status feed has everything the applet shows")
ok(data["queue"] == [{"id": w["id"], "label": "Free up space: Wedding", "running": False,
                      "state": "Waiting: those files are being backed up right now"}], "queued action in the feed")
q.clear_busy()
q.cancel(w["id"])
proc = subprocess.Popen([sys.executable, f"{REPO}/bin/filejump", "watch", "0.2"], stdout=subprocess.PIPE, text=True,
                        env={**os.environ, "PYTHONDONTWRITEBYTECODE": "1"})
lines = [proc.stdout.readline() for _ in range(2)]
proc.kill()
ok(all(json.loads(l)["icon"].startswith("filejump-tray-") for l in lines), "`filejump watch` prints a JSON line each time")

shutil.rmtree(T, ignore_errors=True)
print(f"\n{'ALL PASSED' if not fails else f'{fails} FAILED'}")
sys.exit(1 if fails else 0)
