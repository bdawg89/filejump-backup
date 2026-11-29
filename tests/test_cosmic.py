"""COSMIC Files right-click actions: added next to the user's own, refreshed in place, removed cleanly.

Uses a temporary config folder. Run: python3 tests/test_cosmic.py
"""
import os
import shutil
import sys
import tempfile

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
T = tempfile.mkdtemp(prefix="filejump-cosmic-test-")
os.environ["XDG_CONFIG_HOME"] = T
os.environ["FILEJUMP_BACKUP_CONFIG"] = f"{T}/none.ini"
sys.path.insert(0, f"{REPO}/lib")
import fjbackup as fj  # noqa: E402
import fjcosmic  # noqa: E402

fails = 0


def ok(cond, label):
    global fails
    fails += not cond
    print(("PASS " if cond else "FAIL ") + label)


def text():
    return open(fjcosmic.config_path()).read()


def names():
    return [e.split('name: "', 1)[1].split('"', 1)[0] for e in fjcosmic.split_entries(text())]


ours = [a[0] for a in fjcosmic.ACTIONS]

print("== parsing ==")
tricky = '''// my actions
[
    (
        name: "Open with Code (uses [brackets], (parens) and \\"quotes\\")",
        confirm: false,
        selection: Any,
        steps: ["code %F"],   // trailing comment, with a ) in it
    ),
    /* block comment, ] */
    (name: "Remove", confirm: true, selection: Any, steps: ["rm -rf %F"])
]
'''
items = fjcosmic.split_entries(tricky)
ok(len(items) == 2 and items[1].endswith('(name: "Remove", confirm: true, selection: Any, steps: ["rm -rf %F"])')
   and "/* block comment, ] */" in items[1], "brackets inside strings and comments don't confuse it (comments are kept)")
for bad in ("(name: \"x\")", "[ (name: \"x\")", "[] trailing"):
    try:
        fjcosmic.split_entries(bad)
        ok(False, f"rejects {bad!r}")
    except ValueError:
        ok(True, f"rejects {bad!r}")

print("== install / refresh / remove ==")
ok(fjcosmic.install() == 0 and names() == ours, "no config yet: just ours")
ok(f'"{fj.BINDIR}/filejump backup %F"' in text() and "history %f" in text() and "selection: Files" in text(),
   "commands point at this filejump; history works one file at a time, on files only")
os.makedirs(os.path.dirname(fjcosmic.config_path()), exist_ok=True)
open(fjcosmic.config_path(), "w").write(tricky)
ok(fjcosmic.install() == 2 and names()[:2] == ["Open with Code (uses [brackets], (parens) and \\", "Remove"]
   and names()[2:] == ours, "the user's own actions are kept, ours added after them")
fjcosmic.install()
ok(names().count("Back up now") == 1, "installing again doesn't duplicate")
fj.BINDIR = "/opt/new place/bin"
fjcosmic.install()
ok(names().count("Back up now") == 1 and '\\"/opt/new place/bin/filejump\\" backup %F' in text(),
   "moving the install replaces the old entries; a path with spaces is quoted")
ok(fjcosmic.remove() and names()[:2][1] == "Remove" and len(names()) == 2, "remove takes out only ours")
ok(not fjcosmic.remove(), "removing again: nothing to do")
open(fjcosmic.config_path(), "w").write("[\n" + ",\n".join(fjcosmic.our_entries()) + "\n]\n")
ok(fjcosmic.remove() and not os.path.exists(fjcosmic.config_path()), "only ours: the file goes away")
open(fjcosmic.config_path(), "w").write("not ron at all")
try:
    fjcosmic.install()
    ok(False, "an unreadable file is left alone")
except ValueError:
    ok(open(fjcosmic.config_path()).read() == "not ron at all", "an unreadable file is left alone")

print("== panel applet ==")
try:
    fjcosmic.add_applet()
    ok(False, "no panel layout yet: says so")
except ValueError as e:
    ok("no panel layout" in str(e), "no panel layout yet: says so")
layout = """Some(([
    "com.system76.CosmicPanelWorkspacesButton",
    "com.system76.CosmicPanelAppButton",
], [
    "com.system76.CosmicAppletInputSources",
    "com.system76.CosmicAppletStatusArea",
    "com.system76.CosmicAppletPower",
]))"""
os.makedirs(os.path.dirname(fjcosmic.panel_layout_path()), exist_ok=True)
open(fjcosmic.panel_layout_path(), "w").write(layout)
ok(fjcosmic.add_applet() and fjcosmic._read_wings()[1] == ["com.system76.CosmicAppletInputSources", fjcosmic.APPLET_ID,
   "com.system76.CosmicAppletStatusArea", "com.system76.CosmicAppletPower"], "added on the right, before the tray")
ok(not fjcosmic.add_applet() and fjcosmic._read_wings()[1].count(fjcosmic.APPLET_ID) == 1, "adding again: no duplicate")
ok(fjcosmic._read_wings()[0] == ["com.system76.CosmicPanelWorkspacesButton", "com.system76.CosmicPanelAppButton"],
   "left side untouched")
ok(fjcosmic.remove_applet() and open(fjcosmic.panel_layout_path()).read().replace(" ", "").replace("\n", "")
   == layout.replace(" ", "").replace("\n", ""), "removing restores the layout")
open(fjcosmic.panel_layout_path(), "w").write("None")
try:
    fjcosmic.add_applet()
    ok(False, "an unexpected layout is left alone")
except ValueError:
    ok(open(fjcosmic.panel_layout_path()).read() == "None", "an unexpected layout is left alone")

shutil.rmtree(T, ignore_errors=True)
print(f"\n{'ALL PASSED' if not fails else f'{fails} FAILED'}")
sys.exit(1 if fails else 0)
