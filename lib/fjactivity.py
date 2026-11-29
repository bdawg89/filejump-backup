"""What the backup is doing right now, for the panel icon's Activity window.

The storage backend supplies the numbers: live ones while it's transferring (StorageBackend.live_progress),
otherwise what it last wrote to the backup log (log_progress), plus the recently finished files (recent).
"""
import glob
import time

import fjbackup as fj

TAIL_BYTES = 768 * 1024


# ---------- formatting ----------

def eta_text(sec):
    if sec is None or sec < 0:
        return ""
    sec = int(sec)
    if sec < 60:
        return "less than a minute left"
    if sec < 3600:
        return f"{round(sec / 60)} min left"
    if sec < 86400:
        h, m = divmod(round(sec / 60), 60)
        return f"{h} h {m} min left" if m else f"{h} h left"
    d, h = divmod(round(sec / 3600), 24)
    return f"{d} d {h} h left" if h else f"{d} d left"


def speed_text(bps):
    return f"{fj.human_size(bps)}/s" if bps else ""


# ---------- sources ----------

# ---------- sources ----------

def newest_log():
    logs = sorted(glob.glob(f"{fj.LOG_DIR}/backup-*.log"))
    return logs[-1] if logs else None


def log_tail(path=None):
    path = path or newest_log()
    if not path:
        return []
    try:
        with open(path, "rb") as f:
            f.seek(0, 2)
            end = f.tell()
            f.seek(max(0, end - TAIL_BYTES))
            data = f.read()
    except OSError:
        return []
    lines = data.decode("utf-8", "replace").split("\n")
    return lines[1:] if end > TAIL_BYTES else lines  # the first line is probably cut


def snapshot(run_started=None):
    """(stats or None, recent). Log stats are only used if they were written after run_started."""
    backend = fj.cloud()
    lines = log_tail()
    stats = backend.live_progress()
    if stats is None and run_started is not None:
        stats = backend.log_progress(lines)
        if stats and stats["as_of"] < run_started - 1:
            stats = None
    return stats, backend.recent(lines)
