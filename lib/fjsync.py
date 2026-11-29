"""The automatic jobs: the 15-minute sync and the nightly steps, run by the queue (see fjqueue, fjjobs).

sync              every 15 minutes: moves, deletions (to version history) and uploads of what changed
mirror            nightly: makes the backup match this computer exactly (the full check)
rebuild-manifest  nightly, after mirror: lists the backup again, for the badges
refresh-folders   folder badges (also runs while syncing is paused)
prune-versions    nightly, after a successful mirror: drops versions older than keep_versions_days
tidy-logs         nightly, after a successful mirror: drops old backup logs
"""
import os
import sqlite3
import sys
import time
from datetime import datetime

import fjbackup as fj
import fjfolders
import fjmoves
import fjqueue
from fjcloud import Area

MARGIN = 120        # seconds of overlap so files written during the previous run aren't missed
RETRY_AFTER = (5 * 60, 15 * 60, 60 * 60, 60 * 60, 60 * 60)  # waits before each retry of a failed upload
RETIRE_MAX = 500    # more deletions than this in one go wait for the nightly check


# ---------- the 15-minute sync ----------

def verify(files, started):
    """After rclone reports errors, see what really failed.

    Files that vanished or changed during the run (browser and app state churns constantly) are not
    failures: the next run starts from `started` and picks up whatever they are now.
    Returns ({rel: size} that did upload, whether any untouched file failed).
    """
    remote = fj.cloud().sizes(Area.BACKUP, list(files))
    uploaded, missed = {}, False
    for rel, size in files.items():
        if remote.get(rel) == size:
            uploaded[rel] = size
            continue
        try:
            st = os.lstat(os.path.join(fj.HOME, rel))
        except OSError:
            continue  # deleted locally before it could be uploaded
        if max(st.st_mtime, st.st_ctime) < started:
            missed = True
    return uploaded, missed


def scan():
    """(started, {changed rel: size}, moves, folder tally, set of every local rel)."""
    started = time.time()
    since = fj.read_time("quick-since") or fj.read_time("last-start") or started - 86400
    files, big, local = {}, [], set()
    folders = fjfolders.Tally()
    for rel, st in fj.scan_source():
        local.add(rel)
        if folders.usable:
            folders.add(rel, st.st_size)
        # ctime too: copies that keep an old mtime (camera imports, cp -p, unzip) still count.
        if max(st.st_mtime, st.st_ctime) >= since - MARGIN:
            files[rel] = st.st_size
        if st.st_size >= fjmoves.MIN_SIZE:
            big.append((rel, st.st_size))
    moves = fjmoves.find_moves(big) if fj.DETECT_MOVES else []
    return started, files, moves, folders, local


def find_deleted(local, moved_from):
    """(rels to retire now, rels held for the nightly check) of backed-up files gone from this computer.

    Held: more than RETIRE_MAX at once, or everything under a top-level folder that has disappeared
    (an unmounted drive, a folder being moved) — the nightly check removes them if they don't come back.
    """
    if not os.path.exists(fj.MANIFEST):
        return [], []
    try:
        db = sqlite3.connect(f"file:{fj.MANIFEST}?mode=ro", uri=True)
        try:
            gone = [p for (p,) in db.execute("SELECT path FROM files") if p not in local and p not in moved_from]
        finally:
            db.close()
    except sqlite3.Error:
        return [], []
    keep = tuple(d + "/" for d in fj.NEVER_DELETE)
    excludes = fj.Excludes()
    gone = [p for p in gone if not p.startswith(keep) and not excludes.file_excluded(p)
            and not os.path.lexists(os.path.join(fj.HOME, p))]  # (present but unreadable isn't deleted)
    if len(gone) > RETIRE_MAX:
        return [], gone
    now, held = [], []
    for p in gone:
        top = p.split("/", 1)[0]
        (held if "/" in p and not os.path.exists(os.path.join(fj.HOME, top)) else now).append(p)
    return now, held


def tell_held(held):
    """One notification per new set of held deletions (not every 15 minutes)."""
    sig = f"{len(held)}:{hash(tuple(sorted(held))) & 0xffffffff:x}" if held else ""
    try:
        old = open(os.path.join(fj.STATE_DIR, "held-deletions")).read().strip()
    except OSError:
        old = ""
    if sig != old:
        fj.write_state("held-deletions", sig)
        if held:
            tops = sorted({p.split("/", 1)[0] for p in held})
            fj.notify("Not removing deleted files yet",
                      f"{len(held)} backed-up files ({', '.join(tops[:3])}{'…' if len(tops) > 3 else ''}) look deleted. "
                      "They'll be moved to version history at the nightly check, unless they come back.", urgency=1)


def sync_job(job):
    started, files, moves, folders, local = scan()
    moved_from = {old for old, _, _ in moves}
    deleted, held = find_deleted(local, moved_from)
    # Done scanning: from now on hold only what this run touches, so other jobs can run alongside.
    touched = set(files) | moved_from | {new for _, new, _ in moves} | set(deleted)
    fjqueue.set_claims(job, [["path", rel] for rel in sorted(touched)])
    tell_held(held)

    backend = fj.cloud()
    for rel in fjmoves.apply_moves(backend, moves):
        files.pop(rel, None)  # moved in the cloud: nothing to upload
    if deleted:
        r = backend.retire(deleted)
        try:
            still = backend.sizes(Area.BACKUP, deleted) if not r.ok else {}
        except RuntimeError:
            still = {rel: 0 for rel in deleted}
        fj.manifest_update(delete=[rel for rel in deleted if rel not in still])
        print(f"Moved {len(deleted) - len(still)} deleted file(s) to version history.", file=sys.stderr)
    if files:
        wanted = dict(files)
        r = backend.upload(list(files))
        if r.returncode != 0:
            try:
                files, missed = verify(files, started)
            except RuntimeError:  # remote unreachable, so nothing can be confirmed
                files, missed = {}, True
            if missed:  # try those again shortly, rather than waiting for the next full scan
                queue_retry({rel: size for rel, size in wanted.items() if rel not in files}, attempt=1)
        fj.manifest_update(upsert=files.items())
    folders.save()
    fj.write_state("quick-since", datetime.fromtimestamp(started).astimezone().isoformat(timespec="seconds"))
    fj.write_state("quick-last-success", fj.now_iso())
    return 0


def queue_retry(files, attempt):
    """A retry job for uploads that failed, after a growing wait."""
    files = {rel: size for rel, size in files.items() if os.path.exists(os.path.join(fj.HOME, rel))}
    if files:
        fjqueue.add("retry", [os.path.join(fj.HOME, rel) for rel in sorted(files)], {"attempt": attempt},
                    not_before=time.time() + RETRY_AFTER[min(attempt, len(RETRY_AFTER)) - 1])


def retry_job(job):
    attempt = (job.get("extra") or {}).get("attempt", 1)
    files = {}
    for path in job["paths"]:
        rel = fj.rel_of(path)
        try:
            files[rel] = os.lstat(path).st_size
        except OSError:
            pass  # gone since: nothing to retry
    if not files:
        return 0
    started = time.time()
    r = fj.cloud().upload(list(files))
    try:
        done, missed = verify(files, started) if r.returncode != 0 else (files, False)
    except RuntimeError:
        done, missed = {}, True
    fj.manifest_update(upsert=done.items())
    left = {rel: size for rel, size in files.items() if rel not in done}
    if missed and left:
        if attempt < len(RETRY_AFTER):
            queue_retry(left, attempt + 1)
            return 0
        fj.write_state("quick-last-failure", fj.now_iso())  # out of retries: show it as a failure
        fj.notify("Some files couldn't be backed up", f"{len(left)} file(s) still failed after "
                  f"{attempt} tries; the nightly check tries again. See the backup log.", urgency=2,
                  icon="filejump-tray-error")
        return 1
    return 0


# ---------- the nightly steps ----------

def mirror_job(job):
    backend = fj.cloud()
    fj.write_state("last-start", fj.now_iso())
    # Moved or renamed files: move them in the cloud first, so the sync below doesn't upload them again.
    fjmoves.move_instead_of_upload(
        backend, [(rel, st.st_size) for rel, st in fj.scan_source() if st.st_size >= fjmoves.MIN_SIZE])
    r = backend.mirror(fj.NEVER_DELETE)
    if r.stderr.strip():
        print(r.stderr.strip(), file=sys.stderr)
    if r.returncode == 0:
        fj.write_state("last-success", fj.now_iso())
        fj.write_state("held-deletions", "")
        fj.notify("Nightly backup finished", urgency=0)
    else:
        fj.write_state("last-failure-rc", str(r.returncode))
        fj.write_state("last-failure", fj.now_iso())
        fj.notify("Backup FAILED", f"exit {r.returncode}. See {fj.log_path()}", urgency=2, icon="filejump-tray-error")
    return r.returncode


def rebuild_manifest_job(job):
    # What's actually in the cloud, for the badges; the old list is kept if this fails.
    if not fj.build_manifest():
        print("Couldn't list the backup; the badges keep the previous list.", file=sys.stderr)
        return 1
    return 0


def refresh_folders_job(job):
    fjfolders.refresh()
    return 0


def prune_versions_job(job):
    pruned = fj.cloud().prune(Area.VERSIONS, fj.KEEP_VERSIONS_DAYS)
    if pruned.stderr.strip():
        print(pruned.stderr.strip(), file=sys.stderr)
    return 0  # (as before: a failed prune isn't a failed backup; it's retried next night)


def tidy_logs_job(job):
    cutoff = time.time() - fj.KEEP_LOGS_DAYS * 86400
    for name in os.listdir(fj.LOG_DIR) if os.path.isdir(fj.LOG_DIR) else []:
        path = os.path.join(fj.LOG_DIR, name)
        if name.startswith("backup-") and name.endswith(".log") and os.path.getmtime(path) < cutoff:
            os.remove(path)
    return 0


HANDLERS = {"sync": sync_job, "retry": retry_job, "mirror": mirror_job, "rebuild-manifest": rebuild_manifest_job,
            "refresh-folders": refresh_folders_job, "prune-versions": prune_versions_job,
            "tidy-logs": tidy_logs_job}


def run(job):
    """(outcome, message, value) for an automatic job."""
    try:
        rc = HANDLERS[job["kind"]](job)
    except RuntimeError as e:
        return "failed", str(e), 1
    return ("done" if rc == 0 else "failed"), ("" if rc == 0 else f"exit {rc}"), rc


# ---------- adding them ----------

def queue_sync():
    """The 15-minute sync (at most one queued). While paused, the folder badges still get refreshed."""
    if fj.paused_until():
        fjqueue.add("refresh-folders")
    return fjqueue.add("sync")


def queue_nightly():
    """The nightly group: mirror, then rebuild the badge list and folder badges; after a successful mirror,
    prune old versions and tidy logs. Not added twice."""
    for job in fjqueue.jobs():
        if job["kind"] == "mirror":
            return job
    expires = time.time() + fj.NIGHTLY_WAIT_HOURS * 3600 if fj.NIGHTLY_WAIT_HOURS > 0 else None
    group = f"nightly-{time.time_ns()}"
    mirror = fjqueue.add("mirror", expires=expires, group=group)
    rebuild = fjqueue.add("rebuild-manifest", after=[mirror["id"]], group=group)
    fjqueue.add("refresh-folders", after=[rebuild["id"]], group=group, unique=False)
    fjqueue.add("prune-versions", after_ok=[mirror["id"]], group=group)
    fjqueue.add("tidy-logs", after_ok=[mirror["id"]], group=group)
    return mirror
