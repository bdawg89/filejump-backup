"""The action queue: right-click actions (back up now, free up space, download, restore) wait their turn
instead of failing while a backup runs.

- Each action is a job file in STATE_DIR/queue, run oldest first, one at a time (JOB_LOCK).
- A sync publishes the files it's working on (busy.json) while holding JOB_LOCK, so no job is running
  at that moment. A job then runs straight away unless it touches one of those files; if it does, it
  (and any later job on the same files) waits until that sync is done. The nightly backup works on
  everything, so jobs wait for it.
- Whatever process adds the first job runs the queue (it has the desktop session, for dialogs);
  later ones just add to it. The panel icon starts a runner for anything left over, e.g. after a log-out.
"""
import contextlib
import fcntl
import json
import os
import secrets
import time

import fjbackup as fj

LABELS = {"backup": "Back up now", "free": "Free up space", "download": "Download", "open": "Download and open",
          "restore": "Restore a version"}


def _dir():
    return os.path.join(fj.STATE_DIR, "queue")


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


def _alive(pid):
    try:
        os.kill(int(pid), 0)
        return True
    except (OSError, ValueError, TypeError):
        return False


# ---------- jobs ----------

def add(command, paths, extra=None):
    """Queue an action. paths are absolute; extra is anything else the action needs (JSON-able)."""
    job = {"id": f"{time.time_ns()}-{os.getpid()}", "command": command, "paths": [os.path.abspath(p) for p in paths],
           "extra": extra or {}, "added": time.time()}
    _write_json(os.path.join(_dir(), job["id"] + ".json"), job)
    return job


def jobs():
    """Queued jobs, oldest first (the running one included)."""
    try:
        names = sorted(n for n in os.listdir(_dir()) if n.endswith(".json"))
    except OSError:
        return []
    out = []
    for name in names:
        job = _read_json(os.path.join(_dir(), name))
        if job and "id" in job:
            out.append(job)
    return out


def cancel(job_id):
    """Take a waiting job out of the queue. False if it's running (or gone)."""
    running = running_job()
    if running and running.get("id") == job_id:
        return False
    with contextlib.suppress(OSError):
        os.remove(os.path.join(_dir(), job_id + ".json"))
        return True
    return False


def _mark(job, **fields):
    path = os.path.join(_dir(), job["id"] + ".json")
    if os.path.exists(path):
        job.update(fields)
        _write_json(path, job)


def finish(job):
    with contextlib.suppress(OSError):
        os.remove(os.path.join(_dir(), job["id"] + ".json"))


def label(job):
    names = [os.path.basename(p.rstrip("/")) or p for p in job.get("paths", [])]
    what = names[0] if names else ""
    if len(names) > 1:
        what += f" and {len(names) - 1} more"
    return f"{LABELS.get(job.get('command'), job.get('command'))}: {what}"


# ---------- who's doing what ----------

@contextlib.contextmanager
def job_lock(wait=True):
    """Held while one job runs, and by a sync while it scans and publishes what it's busy with.
    Yields False instead of waiting when wait is False and someone else has it."""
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


def set_running(job):
    _write_json(os.path.join(_dir(), ".running.json"), {"pid": os.getpid(), "job": job} if job else {})


def running_job():
    data = _read_json(os.path.join(_dir(), ".running.json")) or {}
    return data.get("job") if data.get("job") and _alive(data.get("pid")) else None


def publish_busy(rels=None, everything=False):
    """A sync says what it's about to work on (call while holding job_lock)."""
    _write_json(os.path.join(fj.STATE_DIR, "busy.json"),
                {"pid": os.getpid(), "everything": everything, "paths": sorted(rels or [])})


def clear_busy():
    data = _read_json(os.path.join(fj.STATE_DIR, "busy.json"))
    if data and data.get("pid") == os.getpid():
        with contextlib.suppress(OSError):
            os.remove(os.path.join(fj.STATE_DIR, "busy.json"))


def busy():
    """(everything, set of rels) a running sync is working on; nothing if it has finished or died."""
    data = _read_json(os.path.join(fj.STATE_DIR, "busy.json"))
    if not data or not _alive(data.get("pid")):
        return False, set()
    return bool(data.get("everything")), set(data.get("paths") or [])


def overlaps(rels_a, rels_b):
    """Whether any path in one is the same as, inside, or contains a path in the other."""
    if not rels_a or not rels_b:
        return False
    b = set(rels_b)
    for a in rels_a:
        if a in b:
            return True
        parent = os.path.dirname(a)
        while parent:  # a is inside something in b
            if parent in b:
                return True
            parent = os.path.dirname(parent)
    prefixes = tuple(a + "/" for a in rels_a)
    return any(x.startswith(prefixes) for x in b)  # something in b is inside a


def job_rels(job):
    out = []
    for p in job.get("paths", []):
        rel = fj.rel_of(p)
        if rel:
            out.append(rel)
            if rel.endswith(fj.PLACEHOLDER_SUFFIX):  # a placeholder stands for the file or folder it brings back
                out.append(rel[:-len(fj.PLACEHOLDER_SUFFIX)])
    return out


def runnable(queued):
    """The jobs that may run now, in order: not blocked by the sync, nor by an earlier waiting job."""
    everything, sync_paths = busy()
    blocked = set(sync_paths)
    out = []
    for job in queued:
        rels = job_rels(job)
        if everything or overlaps(rels, blocked):
            blocked |= set(rels)  # later jobs on the same files keep their order
            continue
        out.append(job)
    return out


# ---------- the runner ----------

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


def run(execute, wait=True, poll=5, on_wait=None):
    """Run queued jobs until the queue is empty. execute(job) does one job.

    With wait, keeps going until blocked jobs can run (checking every `poll` seconds); without, returns
    when only blocked jobs are left. on_wait(job) is called once for each job that has to wait.
    Returns the number of jobs run, or None if another process is already running the queue.
    """
    with runner() as mine:
        if not mine:
            return None
        done = 0
        while True:
            queued = jobs()
            if not queued:
                return done
            ready = runnable(queued)
            for job in queued:
                if job not in ready and not job.get("told"):
                    _mark(job, told=True)  # saved in the job, so you're told once, whichever process runs it
                    if on_wait:
                        on_wait(job)
            ready = runnable(jobs())
            if not ready:
                if not wait:
                    return done
                time.sleep(poll)
                continue
            job = ready[0]
            with job_lock():
                if job not in runnable(jobs()):  # a sync started meanwhile, or it was cancelled
                    continue
                set_running(job)
                try:
                    execute(job)
                finally:
                    set_running(None)
                    finish(job)
                    done += 1
