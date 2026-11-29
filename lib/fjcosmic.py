"""Right-click actions for COSMIC Files.

COSMIC Files has no extension API for badges yet (see pop-os/cosmic-files#1935), but since 1.0 it runs
user-defined "context actions" from ~/.config/cosmic/com.system76.CosmicFiles/v1/context_actions, a RON
list of (name, confirm, selection, steps). This adds ours to that list, keeping any actions of your own.
Steps are run like a .desktop Exec line (no shell): %F is all selected items, %f runs once per item.
"""
import os
import re

import fjbackup as fj

# (label, which selections it's offered for, filejump command, %F = all selected / %f = one at a time)
ACTIONS = [
    ("Back up now", "Any", "backup", "%F"),
    ("Free up space", "Any", "free", "%F"),
    ("Always keep on this device", "Any", "download", "%F"),
    ("Version history…", "Files", "history", "%f"),
    ("Don't back up", "Any", "exclude", "%F"),
    ("Back up again", "Any", "include", "%F"),
]
# Recognises our entries whatever folder filejump was installed in.
_OURS = re.compile(r'/filejump\\?"? (?:backup|free|download|history|exclude|include) %[fF]')


def config_path():
    base = os.environ.get("XDG_CONFIG_HOME") or os.path.expanduser("~/.config")
    return os.path.join(base, "cosmic", "com.system76.CosmicFiles", "v1", "context_actions")


def available():
    """COSMIC Files is installed (context actions arrived in its 2026 releases)."""
    import shutil
    return shutil.which("cosmic-files") is not None


def _ron_string(text):
    return '"' + text.replace("\\", "\\\\").replace('"', '\\"') + '"'


def _exec_arg(text):
    """Quote an argument the way .desktop Exec lines do, if it needs it."""
    if re.fullmatch(r"[\w@%+=:,./-]+", text):
        return text
    return '"' + re.sub(r'(["`$\\])', r"\\\1", text) + '"'


def our_entries():
    cli = _exec_arg(os.path.join(fj.BINDIR, "filejump"))
    return [f"""(
        name: {_ron_string(label)},
        confirm: false,
        selection: {selection},
        steps: [{_ron_string(f"{cli} {command} {arg}")}],
    )""" for label, selection, command, arg in ACTIONS]


def split_entries(text):
    """The top-level items of a RON list, as their original text. Raises ValueError if it isn't one."""
    if not text.strip():
        return []
    i, n = 0, len(text)
    items, depth, start, in_list = [], 0, None, False

    def skip_string(j):
        j += 1
        while j < n:
            if text[j] == "\\":
                j += 2
                continue
            if text[j] == '"':
                return j + 1
            j += 1
        raise ValueError("unterminated string")

    while i < n:
        c = text[i]
        if text.startswith("//", i):
            nl = text.find("\n", i)
            i = n if nl < 0 else nl + 1
            continue
        if text.startswith("/*", i):
            end = text.find("*/", i + 2)
            if end < 0:
                raise ValueError("unterminated comment")
            i = end + 2
            continue
        if c == '"':
            i = skip_string(i)
            continue
        if not in_list:
            if c == "[":
                in_list, depth, start = True, 1, i + 1
            elif not c.isspace():
                raise ValueError("not a list")
            i += 1
            continue
        if c in "([{":
            depth += 1
        elif c in ")]}":
            depth -= 1
            if depth == 0:  # the list's closing bracket
                last = text[start:i].strip()
                if last:
                    items.append(last)
                if text[i + 1:].strip():
                    raise ValueError("text after the list")
                return items
        elif c == "," and depth == 1:
            item = text[start:i].strip()
            if item:
                items.append(item)
            start = i + 1
        i += 1
    raise ValueError("unterminated list")


def _write(entries):
    path = config_path()
    os.makedirs(os.path.dirname(path), exist_ok=True)
    tmp = f"{path}.{os.getpid()}.tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        f.write("[\n" + "".join(f"    {e},\n" for e in entries) + "]\n")
    os.replace(tmp, path)


def _read():
    try:
        with open(config_path(), encoding="utf-8") as f:
            return f.read()
    except FileNotFoundError:
        return ""


def install():
    """Add (or refresh) our actions, keeping everyone else's. Returns how many of yours were kept."""
    others = [e for e in split_entries(_read()) if not _OURS.search(e)]
    _write(others + our_entries())
    return len(others)


def remove():
    """Take our actions out again. Returns True if there was anything to remove."""
    text = _read()
    if not text:
        return False
    entries = split_entries(text)
    others = [e for e in entries if not _OURS.search(e)]
    if len(others) == len(entries):
        return False
    if others:
        _write(others)
    else:
        os.remove(config_path())
    return True


# ---------- the panel applet ----------

APPLET_ID = "dev.filejump.BackupApplet"
_WINGS = re.compile(r"^\s*Some\(\(\[(?P<left>.*?)\],\s*\[(?P<right>.*?)\]\)\)\s*$", re.S)


def panel_layout_path():
    base = os.environ.get("XDG_CONFIG_HOME") or os.path.expanduser("~/.config")
    return os.path.join(base, "cosmic", "com.system76.CosmicPanel.Panel", "v1", "plugins_wings")


def _read_wings():
    """(left, right) applet ids of the top panel's two sides. Raises ValueError if it isn't that shape."""
    try:
        with open(panel_layout_path(), encoding="utf-8") as f:
            text = f.read()
    except FileNotFoundError:
        raise ValueError("no panel layout yet (open Settings > Desktop > Panel once)")
    m = _WINGS.match(text)
    if not m:
        raise ValueError("the panel layout isn't in the expected format")
    ids = lambda part: re.findall(r'"((?:[^"\\]|\\.)*)"', part)  # noqa: E731
    return ids(m.group("left")), ids(m.group("right"))


def _write_wings(left, right):
    side = lambda items: "".join(f'    "{i}",\n' for i in items)  # noqa: E731
    path = panel_layout_path()
    tmp = f"{path}.{os.getpid()}.tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        f.write(f"Some(([\n{side(left)}], [\n{side(right)}]))")
    os.replace(tmp, path)


def add_applet():
    """Put the applet on the right of the top panel, before the tray. Returns False if it was already there."""
    left, right = _read_wings()
    if APPLET_ID in left or APPLET_ID in right:
        return False
    tray = "com.system76.CosmicAppletStatusArea"
    at = right.index(tray) if tray in right else 0
    _write_wings(left, right[:at] + [APPLET_ID] + right[at:])
    return True


def remove_applet():
    try:
        left, right = _read_wings()
    except ValueError:
        return False
    if APPLET_ID not in left and APPLET_ID not in right:
        return False
    _write_wings([i for i in left if i != APPLET_ID], [i for i in right if i != APPLET_ID])
    return True
