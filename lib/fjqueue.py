"""The job queue and its scheduler.

Every piece of work is a job file in STATE_DIR/queue (finished ones move to queue/history). The worker
(`filejump worker`, a systemd user service) starts jobs as separate processes (`filejump run-job ID`),
several at once when their claims (see fjjobs) don't conflict, oldest first when they do. A running job
may narrow its claims (a sync claims everything while it scans, then only what it uploads).

Pausing syncing pauses the whole queue: nothing new starts until you resume.
"""
import contextlib
import fcntl
import json
import os
import secrets
import signal
import subprocess
import time

import fjbackup as fj

ACTIVE = ("queued", "running")
MAX_RUNNING = 3
HISTORY_KEEP, HISTORY_DAYS = 50, 7


def _dir():
    return os.path.join(fj.STATE_DIR, "queue")


def _history_dir():
    return os.path.join(_dir(), "history")


def _write_json(path, data):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    tmp = f"{path}.{os.getpid()}.{secrets.token_hex(3)}.tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(data, f)
    os.replace(tmp, path)


def _read_json(path):
    try:
        with open(path, encoding="utf-8") as f:
            return json.load(f)
    except (OSError, ValueError):
        return None


def alive(pid):
    try:
        os.kill(int(pid), 0)
        return True
    except (OSError, ValueError, TypeError):
        return False


# ---------- the store ----------

def add(kind, paths=(), extra=None, *, priority=50, after=(), after_ok=(), not_before=0, expires=None,
        unique=None, group=None):
    """Queue a job and return it. A kind marked unique (e.g. the 15-minute sync) is queued once at most."""
    import fjjobs
    if unique is None:
        unique = fjjobs.get(kind).unique
    if unique:
        for job in jobs():
            if job["kind"] == kind and job["state"] == "queued":
                return job
    now = time.time()
    job = {"id": f"{time.time_ns()}-{os.getpid()}", "kind": kind, "command": kind,
           "paths": [os.path.abspath(p) for p in paths], "extra": extra or {}, "added": now, "state": "queued",
           "priority": priority, "after": list(after), "after_ok": list(after_ok), "not_before": not_before,
           "expires": expires,
           "group": group, "attempts": 0}
    _write_json(os.path.join(_dir(), job["id"] + ".json"), job)
    return job


def get(job_id):
    return _read_json(os.path.join(_dir(), job_id + ".json"))


def finished_job(job_id):
    return _read_json(os.path.join(_history_dir(), job_id + ".json"))


def jobs():
    """Queued and running jobs, oldest first."""
    try:
        names = sorted(n for n in os.listdir(_dir()) if n.endswith(".json"))
    except OSError:
        return []
    out = []
    for name in names:
        job = _read_json(os.path.join(_dir(), name))
        if job and "id" in job:
            job.setdefault("kind", job.get("command"))
            job.setdefault("state", "queued")
            out.append(job)
    return out


def update(job, **fields):
    """Change fields of an active job (re-reading it first, so other writers' changes aren't lost)."""
    path = os.path.join(_dir(), job["id"] + ".json")
    current = _read_json(path)
    if current is None:
        return None
    current.update(fields)
    _write_json(path, current)
    job.update(current)
    return current


def finish(job, state, message=""):
    """Move a job to the history as done, failed or cancelled."""
    path = os.path.join(_dir(), job["id"] + ".json")
    current = _read_json(path) or dict(job)
    current.update(state=state, message=message or current.get("message", ""), finished=time.time())
    _write_json(os.path.join(_history_dir(), job["id"] + ".json"), current)
    with contextlib.suppress(OSError):
        os.remove(path)
    _prune_history()
    return current


def _prune_history():
    try:
        names = sorted(n for n in os.listdir(_history_dir()) if n.endswith(".json"))
    except OSError:
        return
    cutoff = time.time() - HISTORY_DAYS * 86400
    for i, name in enumerate(names):
        path = os.path.join(_history_dir(), name)
        old = i < len(names) - HISTORY_KEEP
        with contextlib.suppress(OSError):
            if old or os.path.getmtime(path) < cutoff:
                os.remove(path)


def history(limit=20):
    """Finished jobs, newest first."""
    try:
        names = sorted((n for n in os.listdir(_history_dir()) if n.endswith(".json")), reverse=True)
    except OSError:
        return []
    out = []
    for name in names[:limit]:
        job = _read_json(os.path.join(_history_dir(), name))
        if job:
            out.append(job)
    return out


def cancel(job_id):
    """Cancel a job: a waiting one is dropped, a running one is stopped (its whole process group).
    Returns "cancelled", "stopping" or None (not found)."""
    job = get(job_id)
    if not job:
        return None
    if job.get("state") == "running" and job.get("pid") and alive(job["pid"]):
        update(job, cancel_requested=True)
        with contextlib.suppress(OSError):
            os.killpg(int(job["pid"]), signal.SIGTERM)
        return "stopping"
    finish(job, "cancelled", "Cancelled")
    return "cancelled"


def running_jobs():
    return [j for j in jobs() if j["state"] == "running"]


def running_job():
    run = running_jobs()
    return run[0] if run else None


def label(job):
    import fjjobs
    return fjjobs.label(job)


# ---------- claims ----------

def claims_of(job):
    if job.get("claims") is not None:
        return job["claims"]
    import fjjobs
    return fjjobs.get(job["kind"]).claims(job)


def set_claims(job, claims):
    """A running job narrows what it holds (e.g. a sync after scanning)."""
    update(job, claims=claims)


class Claims:
    """A set of claims, for checking overlap quickly."""

    def __init__(self, claims=()):
        self.everything, self.areas, self.paths = False, set(), set()
        self.add(claims)

    def add(self, claims):
        for c in claims:
            if c[0] == "everything":
                self.everything = True
            elif c[0] == "area":
                self.areas.add(c[1])
            elif c[0] == "path":
                self.paths.add(c[1])
        return self

    def __bool__(self):
        return self.everything or bool(self.areas) or bool(self.paths)

    def conflicts(self, other):
        if not self or not other:
            return False
        if self.everything or other.everything:
            return True
        return bool(self.areas & other.areas) or overlaps(self.paths, other.paths)


def overlaps(rels_a, rels_b):
    """Whether any path in one is the same as, inside, or contains a path in the other."""
    if not rels_a or not rels_b:
        return False
    a, b = set(rels_a), set(rels_b)
    if len(a) > len(b):
        a, b = b, a
    for x in a:
        if x in b:
            return True
        parent = os.path.dirname(x)
        while parent:  # x is inside something in b
            if parent in b:
                return True
            parent = os.path.dirname(parent)
    prefixes = tuple(x + "/" for x in a)
    return any(y.startswith(prefixes) for y in b)  # something in b is inside x


def job_rels(job):
    import fjjobs
    return fjjobs.path_claims(job)


# Until the syncs become queue jobs, they announce what they're working on here (see filejump-sync).
@contextlib.contextmanager
def job_lock(wait=True):
    os.makedirs(_dir(), exist_ok=True)
    fd = os.open(os.path.join(_dir(), ".job.lock"), os.O_WRONLY | os.O_CREAT, 0o600)
    try:
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | (0 if wait else fcntl.LOCK_NB))
            got = True
        except BlockingIOError:
            got = False
        yield got
    finally:
        os.close(fd)


def publish_busy(rels=None, everything=False):
    _write_json(os.path.join(fj.STATE_DIR, "busy.json"),
                {"pid": os.getpid(), "everything": everything, "paths": sorted(rels or [])})


def clear_busy():
    data = _read_json(os.path.join(fj.STATE_DIR, "busy.json"))
    if data and data.get("pid") == os.getpid():
        with contextlib.suppress(OSError):
            os.remove(os.path.join(fj.STATE_DIR, "busy.json"))


def busy():
    data = _read_json(os.path.join(fj.STATE_DIR, "busy.json"))
    if not data or not alive(data.get("pid")):
        return False, set()
    return bool(data.get("everything")), set(data.get("paths") or [])


def _external_claims():
    everything, paths = busy()
    return Claims([["everything"]] if everything else [["path", p] for p in paths])


# ---------- scheduling ----------

def waiting_reason(job, now=None):
    """Why a queued job hasn't started: paused, later (scheduled), after (an earlier step), or busy."""
    import fjjobs
    now = now or time.time()
    if fj.paused_until() and not fjjobs.get(job["kind"]).while_paused:
        return "paused"
    if job.get("not_before", 0) > now:
        return "later"
    active = {j["id"] for j in jobs()}
    if any(d in active for d in job.get("after", []) + job.get("after_ok", [])):
        return "after"
    return "busy"


WAITING_TEXT = {"paused": "Waiting: syncing is paused", "later": "Scheduled",
                "after": "Waiting for the step before it", "busy": "Waiting: those files are in use by another job"}


def state_text(job, now=None):
    return "Running now" if job.get("state") == "running" else WAITING_TEXT[waiting_reason(job, now)]


def plan(now=None, slots=MAX_RUNNING):
    """(jobs to start now, jobs waiting). Oldest first; a job waits if the queue is paused, it isn't due,
    a job it comes after isn't finished, or it conflicts with a running job or an earlier waiting one."""
    now = now or time.time()
    import fjjobs
    queued_jobs = jobs()
    running = [j for j in queued_jobs if j["state"] == "running"]
    waiting = [j for j in queued_jobs if j["state"] == "queued"]
    paused = fj.paused_until()
    active_ids = {j["id"] for j in queued_jobs}
    held = Claims()
    for job in running:
        held.add(claims_of(job))
    external = _external_claims()
    # What earlier waiting jobs hold, so later ones on the same things keep their order. Your actions may
    # overtake a waiting automatic job (it hasn't looked at anything yet), never the other way round.
    blocked_by_user, blocked_by_auto = Claims(), Claims()
    start, wait = [], []
    free = slots - len(running)
    dropped = False
    for job in sorted(waiting, key=lambda j: (-(j.get("priority") or 50), j["id"])):
        claims = Claims(claims_of(job))
        if job.get("expires") and job["expires"] < now:
            finish(job, "cancelled", "Skipped: it couldn't start in time")
            dropped = True
            continue
        failed_dep = next((d for d in job.get("after_ok", []) if d not in active_ids
                           and (finished_job(d) or {}).get("state") != "done"), None)
        if failed_dep:  # it only follows a step that succeeded
            finish(job, "cancelled", "Skipped: an earlier step didn't succeed")
            dropped = True
            continue
        due = job.get("not_before", 0) <= now
        deps_done = not any(d in active_ids for d in job.get("after", []) + job.get("after_ok", []))
        kind = fjjobs.get(job["kind"])
        held_by_pause = paused and not kind.while_paused
        behind = claims.conflicts(blocked_by_user) or (not kind.user and claims.conflicts(blocked_by_auto))
        if held_by_pause or not due or not deps_done or free <= 0 or claims.conflicts(held) \
                or claims.conflicts(external) or behind:
            (blocked_by_user if kind.user else blocked_by_auto).add(claims_of(job))
            wait.append(job)
            continue
        start.append(job)
        held.add(claims_of(job))
        free -= 1
    if dropped:  # jobs that came after a skipped one can now go (or be skipped too)
        return plan(now, slots)
    return start, wait


def runnable(queued=None):
    """The jobs that may start now (compatibility helper)."""
    return plan()[0]


# ---------- running jobs ----------

class Worker:
    """Starts jobs as child processes and collects their results. command(job) gives the argv."""

    def __init__(self, command, max_running=MAX_RUNNING, on_wait=None, on_finish=None):
        self.command, self.max_running = command, max_running
        self.on_wait, self.on_finish = on_wait, on_finish
        self.procs = {}

    def recover(self):
        """After a restart: running jobs whose process is gone go back in the queue."""
        for job in running_jobs():
            if not alive(job.get("pid")):
                update(job, state="queued", pid=None, attempts=(job.get("attempts") or 0) + 1)

    def step(self, now=None):
        now = now or time.time()
        for job in running_jobs():  # collect finished ones (our children, or left from before a restart)
            proc = self.procs.get(job["id"])
            done = proc.poll() is not None if proc else not alive(job.get("pid"))
            if not done:
                continue
            self.procs.pop(job["id"], None)
            job = get(job["id"]) or job
            if job.get("cancel_requested"):
                result = finish(job, "cancelled", "Cancelled")
            elif job.get("outcome") in ("done", "failed"):
                result = finish(job, job["outcome"], job.get("message", ""))
            else:
                result = finish(job, "failed", "It stopped unexpectedly.")
            if self.on_finish:
                self.on_finish(result)
        start, wait = plan(now, self.max_running)
        for job in start:
            update(job, state="running", started=now, pid=None, outcome=None)
            proc = subprocess.Popen(self.command(job), start_new_session=True, stdin=subprocess.DEVNULL)
            update(job, pid=proc.pid)
            self.procs[job["id"]] = proc
        for job in wait:
            if self.on_wait and not job.get("told"):
                update(job, told=True)
                self.on_wait(job, waiting_reason(job, now))
        return bool(start)

    def idle(self):
        return not jobs()

    def run(self, forever=True, poll=1.0):
        """Run the queue; with forever=False, return once it's empty (or only has jobs that can't start)."""
        with runner() as mine:
            if not mine:
                return False
            self.recover()
            while True:
                started = self.step()
                if not forever and not self.procs and not started and not plan()[0]:
                    return True
                time.sleep(poll)


def run_inline(execute, on_wait=None, on_finish=None):
    """Run queued jobs one at a time in this process (tests, and where there's no background service).
    execute(job) returns (outcome, message, value). Returns {job id: value} for the jobs it ran."""
    results = {}
    with runner() as mine:
        if not mine:
            return results
        while True:
            start, wait = plan(slots=1)
            for job in wait:
                if on_wait and not job.get("told"):
                    update(job, told=True)
                    on_wait(job, waiting_reason(job))
            if not start:
                return results
            job = start[0]
            update(job, state="running", started=time.time(), pid=os.getpid())
            try:
                outcome, message, value = execute(job)
            except Exception as e:  # a bug in a job mustn't stop the queue
                outcome, message, value = "failed", str(e), None
            result = finish(job, outcome, message)
            results[job["id"]] = value
            if on_finish:
                on_finish(result)


# ---------- the background worker ----------

def use_service():
    """Whether the background worker (filejump-worker.service) runs the queue, rather than this process."""
    if os.environ.get("FILEJUMP_RUNNER") == "inline":
        return False
    return os.path.exists(os.path.join(os.path.dirname(fj.CONFIG_DIR), "systemd", "user", "filejump-worker.service"))


def start_worker():
    """Make sure the background worker is running. False if systemd can't start it."""
    return subprocess.run(["systemctl", "--user", "start", "--no-block", "filejump-worker.service"],
                          capture_output=True).returncode == 0


# ---------- the one runner ----------

def _runner_lock_path():
    return os.path.join(_dir(), ".runner.lock")


@contextlib.contextmanager
def runner():
    """Yields True in the one process that runs the queue (others: False)."""
    os.makedirs(_dir(), exist_ok=True)
    fd = os.open(_runner_lock_path(), os.O_WRONLY | os.O_CREAT, 0o600)
    try:
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            yield True
        except BlockingIOError:
            yield False
    finally:
        os.close(fd)


def runner_alive():
    try:
        fd = os.open(_runner_lock_path(), os.O_WRONLY | os.O_CREAT, 0o600)
    except OSError:
        return False
    try:
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        fcntl.flock(fd, fcntl.LOCK_UN)
        return False
    except BlockingIOError:
        return True
    finally:
        os.close(fd)
