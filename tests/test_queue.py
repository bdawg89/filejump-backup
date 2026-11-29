"""The job queue and scheduler: claims, order, running side by side, after/not_before, pause, cancel
(including stopping a running job), recovery after a crash, expiry, one-at-most kinds, the status feed.

Uses a temporary state folder and real child processes. Run: python3 tests/test_queue.py
"""
import json
import os
import shutil
import subprocess
import sys
import tempfile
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
os.environ["PYTHONDONTWRITEBYTECODE"] = "1"
sys.path.insert(0, f"{REPO}/lib")
import fjbackup as fj  # noqa: E402
import fjjobs  # noqa: E402
import fjqueue as q  # noqa: E402

# A stand-in job runner: sleeps for extra.sleep seconds, records when it ran, fails if extra.fail.
RUNNER = f"{T}/runner.py"
open(RUNNER, "w").write(f"""
import json, os, sys, time
sys.path.insert(0, {REPO + '/lib'!r})
import fjqueue as q
job = q.get(sys.argv[1])
extra = job.get("extra") or {{}}
start = time.time()
time.sleep(extra.get("sleep", 0))
with open({T + '/ran.log'!r}, "a") as f:
    f.write(json.dumps([job["extra"].get("name"), start, time.time()]) + "\\n")
fail = extra.get("fail")
q.update(job, outcome="failed" if fail else "done", message="it broke" if fail else "")
sys.exit(1 if fail else 0)
""")
fjjobs.register(fjjobs.Kind("test", "Test job", user=True))
fjjobs.register(fjjobs.Kind("once", "One at a time", unique=True))
fjjobs.register(fjjobs.Kind("prune-test", "Prune", claims=lambda job: [["area", "versions"]]))
fjjobs.register(fjjobs.Kind("all", "Everything", claims=lambda job: [["everything"]]))

fails = 0


def ok(cond, label):
    global fails
    fails += not cond
    print(("PASS " if cond else "FAIL ") + label)


def ran():
    try:
        return [json.loads(line) for line in open(f"{T}/ran.log")]
    except OSError:
        return []


def reset():
    shutil.rmtree(f"{fj.STATE_DIR}/queue", ignore_errors=True)
    with __import__("contextlib").suppress(OSError):
        os.remove(f"{T}/ran.log")


finished = []
worker = q.Worker(lambda job: [sys.executable, RUNNER, job["id"]], on_finish=finished.append)


def drain(timeout=20):
    with q.runner():
        worker.recover()
        end = time.time() + timeout
        while q.jobs() and time.time() < end:
            worker.step()
            time.sleep(0.1)


def job(name, paths=(), kind="test", **kw):
    extra = {"name": name, **kw.pop("extra", {})}
    return q.add(kind, [f"{H}/{p}" for p in paths], extra, **kw)


print("== claims ==")
ok(q.Claims([["path", "Pics"]]).conflicts(q.Claims([["path", "Pics/a.jpg"]])), "a folder and a file inside it conflict")
ok(not q.Claims([["path", "Pics"]]).conflicts(q.Claims([["path", "Pictures/a.jpg"]])), "names that only share a prefix don't")
ok(q.Claims([["everything"]]).conflicts(q.Claims([["area", "versions"]])), "everything conflicts with anything")
ok(not q.Claims([["area", "versions"]]).conflicts(q.Claims([["path", "x"]])), "the versions area doesn't block files")
ok(fjjobs.path_claims({"paths": [f"{H}/Trip.cloud"]}) == ["Trip.cloud", "Trip"], "a placeholder also claims what it brings back")

print("== order and running side by side ==")
reset()
job("a1", ["Pics/a.jpg"], extra={"sleep": 1.0})
job("other", ["Docs"], extra={"sleep": 1.0})
job("a2", ["Pics"], extra={"sleep": 0.2})
job("prune", kind="prune-test", extra={"sleep": 1.0})
start, wait = q.plan()
ok([j["extra"]["name"] for j in start] == ["a1", "other", "prune"] and [j["extra"]["name"] for j in wait] == ["a2"],
   "up to 3 at once; the job on the same files waits")
drain()
r = {name: (s, e) for name, s, e in ran()}
ok(r["a2"][0] >= r["a1"][1] - 0.05, "the conflicting job ran after the first finished")
ok(abs(r["a1"][0] - r["other"][0]) < 0.8 and abs(r["a1"][0] - r["prune"][0]) < 0.8, "the others ran side by side")
ok(q.jobs() == [] and {j["state"] for j in q.history()} == {"done"}, "all done, kept in history")

print("== your actions overtake a waiting automatic job ==")
reset()
blocker = job("running", ["Pics/a.jpg"], extra={"sleep": 1.0})
everything = job("auto-all", kind="all")  # e.g. a sync that hasn't started yet (claims everything)
mine = job("mine", ["Docs/x.txt"])
later_auto = job("auto-later", kind="prune-test")
start, wait = q.plan()
ok([j["extra"]["name"] for j in start] == ["running", "mine"], "an action on other files starts before the waiting sync")
ok([j["extra"]["name"] for j in wait] == ["auto-all", "auto-later"], "...but automatic jobs keep their order behind it")
drain()

print("== after, not_before, expiry, one at most ==")
reset()
first = job("first", extra={"sleep": 0.3})
job("second", after=[first["id"]])
job("later", not_before=time.time() + 1.2)
job("expired", expires=time.time() - 1)
a, b = job("once1", kind="once"), job("once2", kind="once")
ok(a["id"] == b["id"], "a one-at-most kind isn't queued twice")
drain()
names = [n for n, _, _ in ran()]
ok(names.index("second") > names.index("first"), "a job after another waits for it")
ok("later" in names and next(s for n, s, _ in ran() if n == "later") >= first["added"] + 1.1, "not_before is respected")
ok("expired" not in names and any(j["extra"].get("name") == "expired" and j["state"] == "cancelled" for j in q.history()),
   "an expired job is skipped")

print("== pause ==")
reset()
fj.write_state("paused-until", str(int(time.time()) + 600))
told = []
pw = q.Worker(lambda j: [sys.executable, RUNNER, j["id"]], on_wait=lambda j, why: told.append(why))
job("while-paused")
with q.runner():
    pw.step()
ok(q.jobs()[0]["state"] == "queued" and told == ["paused"], "paused: nothing starts, and it says why")
os.remove(fj.PAUSED_FILE)
drain()
ok([n for n, _, _ in ran()] == ["while-paused"], "resumed: it runs")

print("== cancel ==")
reset()
waiting = job("never", ["x"], not_before=time.time() + 60)
ok(q.cancel(waiting["id"]) == "cancelled" and q.jobs() == [], "cancel a waiting job")
long_job = job("long", extra={"sleep": 30})
with q.runner():
    worker.step()
    time.sleep(0.5)
    ok(q.cancel(long_job["id"]) == "stopping", "stop a running job")
    t0 = time.time()
    while q.jobs() and time.time() - t0 < 5:
        worker.step()
        time.sleep(0.1)
ok(q.jobs() == [] and q.history()[0]["state"] == "cancelled" and "long" not in [n for n, _, _ in ran()],
   "...its process is killed and it's marked cancelled")

print("== failures and crashes ==")
reset()
finished.clear()
job("broken", extra={"fail": True})
drain()
ok(finished and finished[-1]["state"] == "failed" and finished[-1]["message"] == "it broke", "a failing job is reported")
crashed = job("crashed")
dead = subprocess.Popen(["true"]); dead.wait()
q.update(crashed, state="running", pid=dead.pid)
drain()
ok("crashed" in [n for n, _, _ in ran()] and q.history()[0]["attempts"] == 1, "a job whose process died is run again")

print("== one runner ==")
with q.runner() as mine:
    ok(mine and q.runner_alive(), "the runner holds the lock")
    with q.runner() as second:
        ok(not second, "a second runner backs off")
ok(not q.runner_alive(), "lock released")

print("== the status feed ==")
reset()
import fjstatus  # noqa: E402
w = job("feed", ["Wedding"], not_before=time.time() + 60)
data = json.loads(json.dumps(fjstatus.to_json(fjstatus.Status())))
ok({"icon", "status", "last", "paused", "syncing", "progress", "uploading", "queue", "recent", "log"} <= set(data),
   "status feed has everything the applet shows")
ok(data["queue"] == [{"id": w["id"], "label": "Test job: Wedding", "running": False, "state": "Scheduled"}],
   "queued job in the feed, with why it's waiting")
q.cancel(w["id"])
proc = subprocess.Popen([sys.executable, f"{REPO}/bin/filejump", "watch", "0.2"], stdout=subprocess.PIPE, text=True)
lines = [proc.stdout.readline() for _ in range(2)]
proc.kill()
ok(all(json.loads(l)["icon"].startswith("filejump-tray-") for l in lines), "`filejump watch` prints a JSON line each time")

shutil.rmtree(T, ignore_errors=True)
print(f"\n{'ALL PASSED' if not fails else f'{fails} FAILED'}")
sys.exit(1 if fails else 0)
