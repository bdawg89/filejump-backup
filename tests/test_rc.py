"""Live progress must never hand its password to anything but the rclone process a run started.

Needs python3 and rclone; uses temporary folders and a free local port. Run: python3 tests/test_rc.py
"""
import json
import os
import shutil
import socket
import subprocess
import sys
import tempfile
import threading
import time

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
T = tempfile.mkdtemp(prefix="filejump-rc-test-")
os.makedirs(f"{T}/src")
os.makedirs(f"{T}/run", mode=0o700)
with open(f"{T}/src/big.bin", "wb") as f:
    f.write(os.urandom(48 * 1024 * 1024))
with socket.socket() as s:
    s.bind(("127.0.0.1", 0))
    PORT = s.getsockname()[1]
open(f"{T}/config.ini", "w").write(f"""
[backup]
source = {T}/src
remote = {T}/dst
archive = {T}/archive
cloud_only = {T}/cloud
[rclone]
rclone = {shutil.which("rclone")}
config_file = /dev/null
[app]
live_progress_port = {PORT}
[paths]
state_dir = {T}/state
log_dir = {T}/state/logs
""")
os.environ.update(FILEJUMP_BACKUP_CONFIG=f"{T}/config.ini", XDG_RUNTIME_DIR=f"{T}/run")
sys.path.insert(0, f"{REPO}/lib")
import fjbackup as fj  # noqa: E402
from fjcloud.rclone_backend import _write_private  # noqa: E402

B = fj.cloud()  # the rclone backend

fails = 0


def ok(cond, label):
    global fails
    fails += not cond
    print(("PASS " if cond else "FAIL ") + label)


class Impostor:
    """Another 'user' sitting on the port, recording anything sent to it."""

    def __init__(self):
        self.received = []
        self.sock = socket.socket()
        self.sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        self.sock.bind(("127.0.0.1", PORT))
        self.sock.listen()
        self.sock.settimeout(0.2)
        self.stop = False
        self.thread = threading.Thread(target=self._serve, daemon=True)
        self.thread.start()

    def _serve(self):
        while not self.stop:
            try:
                conn, _ = self.sock.accept()
            except OSError:
                continue
            conn.settimeout(1)
            try:
                self.received.append(conn.recv(4096))
            except OSError:
                pass
            conn.close()

    def close(self):
        self.stop = True
        self.thread.join()
        self.sock.close()


def run_in_background(*args):
    box = {}
    t = threading.Thread(target=lambda: box.update(r=B.run(*args)))
    t.start()
    return t, box


def wait_for(cond, seconds=10):
    end = time.time() + seconds
    while time.time() < end:
        if cond():
            return True
        time.sleep(0.1)
    return False


print("== nothing running ==")
imp = Impostor()
ok(B.rc_call("core/stats") is None and not any(imp.received), "no transfer: nothing sent, even with a listener")

print("== a run file naming a process that doesn't own the port ==")
sleeper = subprocess.Popen(["sleep", "30"])
_write_private(B.rc_run_file(), json.dumps({"pid": sleeper.pid, "port": PORT, "token": "SECRET"}))
ok(B.rc_call("core/stats") is None and not any(imp.received), "listener not held by that rclone: password not sent")
sleeper.kill()
sleeper.wait()
os.remove(B.rc_run_file())

print("== someone else already holds the port ==")
r = B.run("copy", f"{T}/src", f"{T}/dst-busy")
ok(r.returncode == 0 and "--rc" not in r.args and not os.path.exists(B.rc_run_file()),
   "transfer runs without live progress, no password created")
# (checking whether the port is free opens and closes a connection, sending nothing)
ok(not any(imp.received), f"impostor never received any data ({len(imp.received)} empty connection checks)")
imp.close()

print("== a real transfer ==")
os.makedirs(fj.STATE_DIR, exist_ok=True)
open(os.path.join(fj.STATE_DIR, "rc-token"), "w").write("old static password\n")
tokens = []
for attempt in (1, 2):
    t, box = run_in_background("copy", f"{T}/src", f"{T}/dst{attempt}", "--bwlimit", "8M")
    stats = None
    if wait_for(lambda: os.path.exists(B.rc_run_file())):
        mode = os.stat(B.rc_run_file()).st_mode & 0o777
        tokens.append(json.load(open(B.rc_run_file()))["token"])
        wait_for(lambda: B.rc_call("core/stats") is not None)
        stats = B.rc_call("core/stats")
    t.join()
    if attempt == 1:
        ok(mode == 0o600, "run file readable only by you")
        ok(isinstance(stats, dict) and "transferring" in stats, "live stats from our own rclone")
        ok(tokens and tokens[0] not in " ".join(box["r"].args), "password not on rclone's command line")
        ok(not os.path.exists(os.path.join(fj.STATE_DIR, "rc-token")), "old long-lived password file removed")
    ok(box["r"].returncode == 0, f"run {attempt} succeeded")
    ok(not os.path.exists(B.rc_run_file()) and B.rc_call("core/stats") is None, f"run {attempt}: file gone after")
ok(len(tokens) == 2 and tokens[0] != tokens[1], "each run gets a new password")

shutil.rmtree(T, ignore_errors=True)
print(f"\n{'ALL PASSED' if not fails else f'{fails} FAILED'}")
sys.exit(1 if fails else 0)
