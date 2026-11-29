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
