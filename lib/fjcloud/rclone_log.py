"""Reading rclone's output: its remote-control stats and the progress/result lines in its log.

Stats shape (shared by every backend, see fjactivity): {live, as_of, bytes, total, speed, eta, files_done,
files_total, errors, checking, items: [{name, pct, size, done, speed, eta}]}.
"""
import re
import time
from datetime import datetime

_STAMP = re.compile(r"^(\d{4}/\d\d/\d\d \d\d:\d\d:\d\d) (INFO|ERROR|NOTICE|DEBUG) *:")
_BYTES_LINE = re.compile(r"^Transferred:\s+(.+?) / (.+?), (\d+)%, (.+?), ETA (.+)$")
_FILES_LINE = re.compile(r"^Transferred:\s+(\d+) / (\d+), \d+%$")
_ITEM = re.compile(r"^ \* +(.+?): +(\d+)% /([^,]+), ([^,]+), (.+)$")
_ITEM_OTHER = re.compile(r"^ \* +(.+?): +(.+)$")
_DONE = re.compile(r"^(\d{4}/\d\d/\d\d \d\d:\d\d:\d\d) (INFO|ERROR) +: (.+?): "
                   r"((?:Multi-thread )?Copied \((?:new|replaced existing|server-side copy)\)|Failed to copy: .*)$")
_UNITS = {"": 1, "k": 1024, "m": 1024 ** 2, "g": 1024 ** 3, "t": 1024 ** 4, "p": 1024 ** 5}


def parse_size(text):
    """rclone's "70.084 GiB", "3.401Gi", "312.419Ki/s", "0/s" -> bytes."""
    m = re.match(r"\s*([\d.]+)\s*([KMGTP]?)i?B?(?:/s)?\s*$", text, re.I)
    return float(m.group(1)) * _UNITS[m.group(2).lower()] if m else None


def parse_eta(text):
    """rclone's "1h31m10s" / "58m28s" / "-" -> seconds."""
    parts = re.findall(r"([\d.]+)(ms|[dhms])", text)
    if not parts:
        return None
    return sum(float(n) * {"d": 86400, "h": 3600, "m": 60, "s": 1, "ms": 0.001}[u] for n, u in parts)


def stats_from_rc(s):
    """rclone's core/stats reply -> the app's progress stats."""
    if not isinstance(s, dict):
        return None
    items = []
    for t in s.get("transferring") or []:
        items.append({"name": t.get("name", ""), "pct": t.get("percentage") or 0, "size": t.get("size"),
                      "done": t.get("bytes"), "speed": t.get("speedAvg") or t.get("speed") or 0,
                      "eta": t.get("eta")})
    return {"live": True, "as_of": time.time(), "bytes": s.get("bytes") or 0, "total": s.get("totalBytes") or 0,
            "speed": s.get("speed") or 0, "eta": s.get("eta"), "files_done": s.get("transfers") or 0,
            "files_total": s.get("totalTransfers") or 0, "errors": s.get("errors") or 0,
            "checking": len(s.get("checking") or []), "items": items}


def progress(lines):
    """The last progress block rclone wrote to the log, in the same shape as stats_from_rc()."""
    start = None
    for i in range(len(lines) - 1, 0, -1):
        if _BYTES_LINE.match(lines[i]) and _STAMP.match(lines[i - 1]):
            start = i
            break
    if start is None:
        return None
    as_of = datetime.strptime(_STAMP.match(lines[start - 1]).group(1), "%Y/%m/%d %H:%M:%S").timestamp()
    m = _BYTES_LINE.match(lines[start])
    stats = {"live": False, "as_of": as_of, "bytes": parse_size(m.group(1)) or 0, "total": parse_size(m.group(2)) or 0,
             "speed": parse_size(m.group(4)) or 0, "eta": parse_eta(m.group(5)), "files_done": 0, "files_total": 0,
             "errors": 0, "checking": 0, "items": []}
    section = None
    for line in lines[start + 1:]:
        if _STAMP.match(line):
            break
        if line.startswith("Errors:"):
            stats["errors"] = int(re.search(r"\d+", line).group())
        elif _FILES_LINE.match(line):
            fm = _FILES_LINE.match(line)
            stats["files_done"], stats["files_total"] = int(fm.group(1)), int(fm.group(2))
        elif line.startswith("Transferring:"):
            section = "transferring"
        elif line.startswith("Checking:"):
            section = "checking"
        elif line.startswith(" * ") and section == "checking":
            stats["checking"] += 1
        elif line.startswith(" * ") and section == "transferring":
            im = _ITEM.match(line)
            if im:
                size = parse_size(im.group(3))
                stats["items"].append({"name": im.group(1), "pct": int(im.group(2)), "size": size,
                                       "done": size * int(im.group(2)) / 100 if size else None,
                                       "speed": parse_size(im.group(4)) or 0, "eta": parse_eta(im.group(5))})
            elif _ITEM_OTHER.match(line):
                stats["items"].append({"name": _ITEM_OTHER.match(line).group(1), "pct": 0, "size": None,
                                       "done": None, "speed": 0, "eta": None})
    return stats


def error_reason(msg):
    if "no such file or directory" in msg:
        return "Deleted before it could be uploaded"
    if "ContentLength=" in msg or "source file is being updated" in msg or "changed size" in msg:
        return "Changed while uploading, will try again"
    return "Couldn't upload: " + msg.removeprefix("Failed to copy: ")[:90]


def recent(lines, limit=40):
    """Newest-first [{name, when, error}] of files rclone finished (or gave up on), from the log."""
    seen, out = set(), []
    for line in reversed(lines):
        m = _DONE.match(line)
        if not m or m.group(3) in seen:
            continue
        seen.add(m.group(3))
        failed = m.group(2) == "ERROR"
        out.append({"name": m.group(3),
                    "when": datetime.strptime(m.group(1), "%Y/%m/%d %H:%M:%S").timestamp(),
                    "error": error_reason(m.group(4)) if failed else None})
        if len(out) >= limit:
            break
    return out
