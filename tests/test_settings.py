"""Settings window logic, the exclude/include commands and password storage, in a throwaway setup.

Uses a temporary config, GPG keyring and systemd stub; needs a display for the window part (skipped
without one). Run: python3 tests/test_settings.py
"""
import importlib.machinery
import importlib.util
import os
import shutil
import subprocess
import sys
import tempfile
import time

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
T = tempfile.mkdtemp(prefix="filejump-settings-test-")
for d in ("home/Pictures", "home/Projects/app/node_modules", "home/Videos", "gnupg", "stubs", "xdg"):
    os.makedirs(f"{T}/{d}")
os.chmod(f"{T}/gnupg", 0o700)
open(f"{T}/home/Videos/big.iso", "w").write("x")
open(f"{T}/home/notes[1].txt", "w").write("x")
open(f"{T}/stubs/systemctl", "w").write(f'#!/bin/sh\necho "$*" >> {T}/systemctl.log\nexit 0\n')
os.chmod(f"{T}/stubs/systemctl", 0o755)
open(f"{T}/excludes.txt", "w").write("# my list\n/.cache/**\n")
open(f"{T}/config.ini", "w").write(f"""
[backup]
source = {T}/home
remote = mycloud:Backup_test
archive = mycloud:Backup_test_Versions
cloud_only = mycloud:Backup_test_OnlineOnly
excludes_file = {T}/excludes.txt
[rclone]
rclone = {shutil.which("rclone")}
config_file = /dev/null
[paths]
state_dir = {T}/state
log_dir = {T}/state/logs
""")
os.environ.update(FILEJUMP_BACKUP_CONFIG=f"{T}/config.ini", GNUPGHOME=f"{T}/gnupg", XDG_CONFIG_HOME=f"{T}/xdg",
                  PATH=f"{T}/stubs:" + os.environ["PATH"], PYTHONDONTWRITEBYTECODE="1")
sys.path.insert(0, f"{REPO}/lib")
import fjbackup as fj  # noqa: E402

fj.notify = lambda *a, **k: None
fails = 0


def ok(cond, label):
    global fails
    fails += not cond
    print(("PASS " if cond else "FAIL ") + label)


def load(name, path):
    loader = importlib.machinery.SourceFileLoader(name, path)
    mod = importlib.util.module_from_spec(importlib.util.spec_from_loader(name, loader))
    loader.exec_module(mod)
    return mod


print("== exclude / include commands ==")
cli = load("filejump_cli", f"{REPO}/bin/filejump")
cli.start_quick_sync = lambda: None  # never touch the real systemd from a test
msgs = []
cli.ui.info = cli.ui.error = msgs.append
H = f"{T}/home"
cli.cmd_exclude([f"{H}/Videos", f"{H}/notes[1].txt"])
lines = fj.read_exclude_file()
ok("/Videos/**" in lines and "/notes\\[1\\].txt" in lines and lines[0] == "# my list", "exclude adds exact patterns, keeps comments")
ex = fj.Excludes()
ok(ex.file_excluded("Videos/big.iso") and ex.file_excluded("notes[1].txt") and not ex.file_excluded("notes1.txt"),
   "special characters in names are matched literally")
cli.cmd_exclude([f"{H}/Videos/big.iso"])
ok(msgs and "already excluded" in msgs[-1], "excluding something already covered says so")
cli.cmd_include([f"{H}/Videos"])
ok("/Videos/**" not in fj.read_exclude_file(), "include removes the pattern")
msgs.clear()
cli.cmd_include([f"{H}/.cache"])
os.makedirs(f"{H}/.cache/x", exist_ok=True)
cli.cmd_include([f"{H}/.cache/x"])
ok(any("/.cache/**" in m for m in msgs), "include explains when a broader rule excludes it")

print("== password storage (throwaway GPG keyring) ==")
B = fj.cloud()
ok(B.verify_password("anything"), "unencrypted rclone config: any password unlocks it")
command = B.store_password("s3cret pass")
r = subprocess.run(command, shell=True, capture_output=True, text=True)
ok(r.returncode == 0 and r.stdout == "s3cret pass", "stored password decrypts back")
ok(oct(os.stat(f"{fj.CONFIG_DIR}/rclone-pass.gpg").st_mode & 0o777) == "0o600", "password file is private")
ok(B.password_works(command) and not B.password_works("false"), "password command check")
try:
    B.store_password("")
    ok(False, "empty password refused")
except RuntimeError:
    ok(True, "empty password refused")

print("== settings window ==")
import gi  # noqa: E402
gi.require_version("Gtk", "3.0")
from gi.repository import GLib, Gtk  # noqa: E402

if not Gtk.init_check(None)[0]:
    print("SKIP no display")
else:
    import fjsettings  # noqa: E402
    ok(fjsettings.describe_pattern("/Videos/Raw/**") == "The folder Videos/Raw", "describe: anchored folder")
    ok(fjsettings.describe_pattern("node_modules/**") == "Every folder named node_modules", "describe: any folder")
    ok(fjsettings.describe_pattern("*.iso") == "Every file ending in .iso", "describe: extension")
    ok(B.join_location("box:", "a/b") == "box:a/b" and B.join_location("box", "other:x") == "other:x"
       and B.split_location(":local:/x/y") == (":local:", "/x/y"), "account + folder joining")

    def pump(seconds=3.0):
        end = time.time() + seconds
        while time.time() < end:
            GLib.MainContext.default().iteration(False)
            time.sleep(0.02)

    def window():
        w = fjsettings.SettingsWindow()
        w._message = lambda *a, **k: msgs.append(a[0] if a else "")
        w._confirm = lambda *a, **k: True
        pump(1)
        return w

    w = window()
    ok(w.dest.get_text() == "Backup_test" and w.remote.get_child().get_text() == "mycloud:", "loads remote + folder")
    ok(w.provider.get_active_id() == "rclone" and "rclone config" in w.provider_help.get_text(),
       "cloud service chooser shows the configured service and its setup help")
    w.provider.set_active_id("filejump")
    ok(w.cloud_name.get_text() == "FileJump" and "uploads.filejump.com" in w.provider_help.get_text()
       and w.backend.provider.name == "filejump", "choosing FileJump switches backend, help and name")
    w.provider.set_active_id("rclone")
    w._append_exclude("*.iso")
    w.ex_test.set_text("Videos/big.iso")
    ok("*.iso" in w.ex_result.get_text(), "path checker uses unsaved rules")
    w.never_delete.append("Pictures")
    w.hour.set_value(4)
    w.minute.set_value(5)
    w.quick.set_value(30)
    w.dest.set_text("Backup_new")
    w._save(None)
    pump(4)
    fj.load_config()
    ok(fj.NIGHTLY_TIME == "04:05" and fj.QUICK_SYNC_MINUTES == 30 and fj.NEVER_DELETE == ["Pictures"],
       "save writes schedule and never-delete folders")
    ok(fj.REMOTE == "mycloud:Backup_new" and fj.ARCHIVE_ROOT == "mycloud:Backup_test_Versions", "save writes folders")
    ok("*.iso" in fj.read_exclude_file() and "# my list" in fj.read_exclude_file(), "save writes exclusions")
    timer = open(f"{T}/xdg/systemd/user/filejump-nightly.timer").read()
    ok("OnCalendar=*-*-* 04:05:00" in timer, "save updates the systemd timer")

    w = window()
    before = open(f"{T}/config.ini").read()
    w.remote.get_child().set_text("")
    w.dest.set_text("no_remote_here")
    msgs.clear()
    w._save(None)
    pump(1)
    ok(open(f"{T}/config.ini").read() == before and msgs, "invalid settings refused, config untouched")
    w.destroy()

    w = window()
    w.pw1.set_text("new pass")
    w.pw2.set_text("different")
    msgs.clear()
    w._store_password(None)
    ok(msgs and "match" in msgs[-1], "mismatched passwords refused")
    w.pw2.set_text("new pass")
    w._store_password(None)
    pump(15)
    fj.load_config()
    r = subprocess.run(fj.PASSWORD_COMMAND, shell=True, capture_output=True, text=True)
    ok(r.stdout == "new pass" and w.pw1.get_text() == "" and w.pw2.get_text() == "",
       "store password: saved, works, fields cleared")
    w.destroy()

shutil.rmtree(T, ignore_errors=True)
print(f"\n{'ALL PASSED' if not fails else f'{fails} FAILED'}")
sys.exit(1 if fails else 0)
