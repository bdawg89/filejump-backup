"""What the backup is doing, in words: shared by the panel icon, the Activity window and the COSMIC applet
(through `filejump watch`, which prints it as JSON)."""
import os
import subprocess
import time
from datetime import datetime

import fjactivity as act
import fjbackup as fj
import fjqueue

SERVICES = tuple(f"{u}.service" for kind in ("nightly", "sync") for u in fj.unit_names(kind))
_screens = {"at": 0, "heights": {}}


def screen_heights():
    """{output name: height in logical pixels}, from cosmic-randr (refreshed once a minute; {} elsewhere)."""
    import re
    if time.time() - _screens["at"] < 60:
        return _screens["heights"]
    _screens["at"] = time.time()
    try:
        out = subprocess.run(["cosmic-randr", "list"], capture_output=True, text=True, timeout=5).stdout
    except (OSError, subprocess.TimeoutExpired):
        return _screens["heights"]
    heights, name, scale, rotated = {}, None, 1.0, False
    for line in re.sub(r"\x1b\[[0-9;]*m", "", out).splitlines():
        if line and not line.startswith(" "):
            name, scale, rotated = line.split()[0], 1.0, False
        elif "Scale:" in line:
            m = re.search(r"([\d.]+)%", line)
            scale = float(m.group(1)) / 100 if m else 1.0
        elif "Transform:" in line:
            rotated = "90" in line or "270" in line
        elif "(current)" in line and name:
            m = re.search(r"(\d+)x(\d+)", line)
            if m:
                w, h = int(m.group(1)), int(m.group(2))
                heights[name] = round((w if rotated else h) / (scale or 1))
    _screens["heights"] = heights
    return heights


def when(t):
    if not t:
        return "never"
    d, today = datetime.fromtimestamp(t), datetime.now().date()
    if d.date() == today:
        return f"today at {d:%H:%M}"
    if (today - d.date()).days == 1:
        return f"yesterday at {d:%H:%M}"
    return f"{d:%a %d %b} at {d:%H:%M}"


def running_since():
    """Wall-clock start of the sync or nightly job running now (or a backup service from before the queue)."""
    jobs = [j for j in fjqueue.running_jobs() if j["kind"] in ("sync", "mirror", "rebuild-manifest")]
    if jobs:
        return min(j.get("started") or time.time() for j in jobs)
    out = subprocess.run(["systemctl", "--user", "show", "-p", "ActiveState,InactiveExitTimestampMonotonic",
                          *SERVICES], capture_output=True, text=True).stdout
    starts = []
    for block in out.strip().split("\n\n"):
        props = dict(line.partition("=")[::2] for line in block.splitlines())
        if props.get("ActiveState") in ("active", "activating", "reloading"):
            mono = int(props.get("InactiveExitTimestampMonotonic") or 0) / 1e6
            starts.append(time.time() - (time.monotonic() - mono) if mono else time.time())
    return min(starts) if starts else None


def progress_text(stats):
    """'70.1 GB of 82.6 GB · 830 KB/s · 5 h left'."""
    parts = []
    if stats["total"]:
        parts.append(f"{fj.human_size(stats['bytes'])} of {fj.human_size(stats['total'])}")
    parts += [act.speed_text(stats["speed"]), act.eta_text(stats["eta"])]
    return " · ".join(p for p in parts if p)


class Status:
    """One reading of everything the icon, menu and window show."""

    def __init__(self):
        self.paused = fj.paused_until()
        self.started = running_since()
        self.stats, self.recent = act.snapshot(self.started)
        self.queued, self.running_job = fjqueue.jobs(), fjqueue.running_job()
        self.syncing = self.started is not None or (self.stats is not None and self.stats["live"])
        self.ok = max(fj.read_time("last-success"), fj.read_time("quick-last-success"))
        self.bad = max(fj.read_time("last-failure"), fj.read_time("quick-last-failure"))

    @property
    def icon_and_text(self):
        if self.paused:
            return "filejump-tray-paused", f"Paused until {when(self.paused)}"
        if self.syncing:
            return "filejump-tray-syncing", self.activity_line
        if self.bad > self.ok:
            return "filejump-tray-error", f"Couldn't sync ({when(self.bad)})"
        return "filejump-tray-ok", "Your files are backed up"

    @property
    def last_line(self):
        """'Last synced today at 02:20', or while a sync runs: 'Syncing since 22:58 · last file at 23:24'."""
        if self.syncing:
            line = (f"Syncing since {datetime.fromtimestamp(self.started):%H:%M}" if self.started
                    else "Syncing now")
            done = [r["when"] for r in self.recent if not r["error"]]
            if done:
                t = datetime.fromtimestamp(max(done))
                line += f" · last file at {t:%H:%M}" if t.date() == datetime.now().date() else f" · last file {when(max(done))}"
            return line
        return f"Last synced {when(self.ok)}"

    @property
    def activity_line(self):
        s = self.stats
        if not s:
            return "Looking for changes…"
        n = len(s["items"])
        if n:
            head = f"Uploading {n} file{'s' if n != 1 else ''}"
        elif s["checking"]:
            head = "Checking files…"
        else:
            head = "Syncing…"
        if s["total"]:
            head += f" · {min(100, round(100 * s['bytes'] / s['total']))}%"
        eta = act.eta_text(s["eta"])
        return f"{head} · {eta}" if eta else head


def short_folder(folder, limit=38):
    """A folder path short enough for one line: the last folders, with … for the rest."""
    if not folder:
        return "Home"
    if len(folder) <= limit:
        return folder
    parts = folder.split("/")
    out = parts[-1]
    for part in reversed(parts[:-1]):
        if len(part) + len(out) + 3 > limit:
            break
        out = f"{part}/{out}"
    return "…/" + (out if len(out) <= limit else "…" + out[-(limit - 1):])


def finished_jobs(limit=5):
    """Recently finished jobs worth showing: yours, and automatic ones that failed."""
    import fjjobs
    out = []
    for job in fjqueue.history(30):
        if not fjjobs.get(job.get("kind", "")).user and job.get("state") != "failed":
            continue
        t = job.get("finished") or 0
        word = {"done": "Done", "failed": "Failed", "cancelled": "Cancelled"}.get(job.get("state"), job.get("state"))
        detail = f"{word} {when(t)}" + (f": {job['message']}" if job.get("message") and job["state"] != "done" else "")
        out.append({"label": fjqueue.label(job), "detail": detail, "failed": job.get("state") == "failed"})
        if len(out) >= limit:
            break
    return out


def to_json(st, recent_limit=5):
    """Everything the applet's popup shows, ready to print."""
    icon, status = st.icon_and_text
    s = st.stats if st.syncing else None
    progress = None
    if st.syncing:
        notes = []
        if s and s["errors"]:
            notes.append(f"{s['errors']} file{'s' if s['errors'] != 1 else ''} couldn't be uploaded yet; "
                         "they're retried at the end, and the next sync picks up the rest.")
        if s and not s["live"]:
            notes.append(f"From the backup log, last updated {datetime.fromtimestamp(s['as_of']):%H:%M}.")
        files = f"{s['files_done']:,} of {s['files_total']:,} files" if s and s["files_total"] else ""
        progress = {"fraction": min(1.0, s["bytes"] / s["total"]) if s and s["total"] else None,
                    "detail": " · ".join(p for p in ((progress_text(s) if s else "Scanning your files for changes…"),
                                                     files) if p),
                    "note": " ".join(notes)}
    uploading = []
    for item in (s["items"] if s else []):
        folder, _, name = item["name"].rpartition("/")
        detail = [f"{item['pct']}%" + (f" of {fj.human_size(item['size'])}" if item["size"] else ""),
                  act.speed_text(item["speed"]), act.eta_text(item["eta"])]
        uploading.append({"name": name, "folder": short_folder(folder), "fraction": min(1.0, item["pct"] / 100),
                          "detail": " · ".join(p for p in detail if p)})
    queue = [{"id": j["id"], "label": fjqueue.label(j), "running": j["state"] == "running",
              "state": fjqueue.state_text(j)} for j in st.queued]
    recent = []
    for r in st.recent[:recent_limit]:
        folder, _, name = r["name"].rpartition("/")
        recent.append({"name": name, "folder": short_folder(folder), "path": os.path.join(fj.HOME, r["name"]),
                       "detail": r["error"] or f"Synced {when(r['when'])}", "error": bool(r["error"])})
    return {"icon": icon, "status": status, "last": st.last_line, "paused": bool(st.paused),
            "syncing": st.syncing, "progress": progress, "uploading": uploading, "queue": queue, "recent": recent,
            "log": act.newest_log() or "", "home": fj.HOME, "app": fj.APP_NAME, "screens": screen_heights(),
            "finished": finished_jobs()}
