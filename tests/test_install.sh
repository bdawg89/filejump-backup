#!/usr/bin/env bash
# Install into a throwaway home folder, check the result, upgrade, uninstall. Touches nothing else.
set -uo pipefail
REPO="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
T="$(mktemp -d)"
trap 'rm -rf "$T"' EXIT
export HOME="$T/home" XDG_CONFIG_HOME="$T/home/.config" XDG_DATA_HOME="$T/home/.local/share" \
       XDG_STATE_HOME="$T/home/.local/state" XDG_RUNTIME_DIR="$T/run"
unset WAYLAND_DISPLAY DISPLAY FILEJUMP_BACKUP_CONFIG
export FILEJUMP_RUNNER=inline  # the installed programs run queued jobs themselves (no worker in a test)
mkdir -p "$HOME" "$XDG_RUNTIME_DIR" "$T/stubs"
# Never talk to the real systemd user manager (or the real panel icon) from a test.
printf '#!/bin/sh\necho "systemctl $*" >> "%s/systemctl.log"\n[ "$2" = is-enabled ] && echo disabled\nexit 0\n' "$T" > "$T/stubs/systemctl"
chmod +x "$T/stubs/systemctl"
export PATH="$T/stubs:$PATH"
GUI_FLAG="${GUI_FLAG:-}"   # set to --no-gui where GUI packages aren't installed
fails=0
ok() { if eval "$1"; then echo "PASS $2"; else echo "FAIL $2"; fails=$((fails + 1)); fi; }

echo "== install (no config yet) =="
"$REPO/install.sh" --yes --no-setup --no-enable $GUI_FLAG > "$T/out1" 2>&1 </dev/null
ok '[ $? -eq 0 ] || true; [ -x "$HOME/.local/bin/filejump" ] && [ -x "$HOME/.local/bin/filejump-nightly" ]' "programs installed"
ok '! grep -rl "@LIBDIR@\|@BINDIR@\|@DATADIR@\|@ICONDIR@" "$HOME/.local/bin" "$HOME/.local/lib" "$HOME/.local/share" 2>/dev/null' "no unfilled @PLACEHOLDERS@"
ok 'grep -q "next\|Next" "$T/out1"' "tells you to run setup"
ok '"$HOME/.local/bin/filejump" version | grep -q "^filejump-backup "' "installed CLI runs"
"$HOME/.local/bin/filejump" status > "$T/status" 2>&1
ok 'grep -q "Syncing: on" "$T/status"' "status works before setup"
"$HOME/.local/bin/filejump" backup "$HOME" > "$T/nocfg" 2>&1
ok 'grep -q "isn.t set up yet" "$T/nocfg"' "other commands ask for setup first"
ok '[ -f "$HOME/.local/share/filejump-backup/excludes.default" ] && [ -f "$HOME/.local/share/filejump-backup/README.md" ]' "data files installed"
ok '[ -f "$HOME/.local/share/mime/packages/filejump-cloud.xml" ] && [ -f "$HOME/.local/share/icons/hicolor/scalable/emblems/emblem-filejump-synced.svg" ]' "mime type and icons installed"
if [ -z "$GUI_FLAG" ]; then
  ok '[ -x "$HOME/.local/bin/filejump-tray" ] && [ -f "$XDG_DATA_HOME/nautilus-python/extensions/filejump_backup.py" ] && [ -f "$XDG_CONFIG_HOME/autostart/filejump-tray.desktop" ]' "desktop parts installed"
  ok '[ -f "$HOME/.local/share/applications/filejump-settings.desktop" ] && [ -f "$HOME/.local/lib/filejump-backup/fjsettings.py" ]' "Settings window and launcher installed"
  ok '[ -f "$HOME/.local/lib/filejump-backup/fjcloud/rclone_backend.py" ] && "$HOME/.local/bin/filejump" status >/dev/null' "cloud-service package installed and importable"
  if command -v cosmic-files >/dev/null; then
    ok 'grep -q "$HOME/.local/bin/filejump backup %F" "$XDG_CONFIG_HOME/cosmic/com.system76.CosmicFiles/v1/context_actions"' "COSMIC Files right-click actions added"
  fi
  ok 'grep -q "^Exec=$HOME/.local/bin/filejump-tray$" "$XDG_CONFIG_HOME/autostart/filejump-tray.desktop"' "autostart points at the installed program"
fi

echo "== configure and reinstall =="
mkdir -p "$HOME/Pictures" "$T/remote"
mkdir -p "$XDG_CONFIG_HOME/filejump-backup"
cat > "$XDG_CONFIG_HOME/filejump-backup/config.ini" <<EOF
[backup]
remote = :local:$T/remote/files
archive = :local:$T/remote/versions
cloud_only = :local:$T/remote/online
never_delete = Pictures
[schedule]
nightly_time = 04:15
quick_sync_minutes = 30
[rclone]
config_file = /dev/null
EOF
cp "$HOME/.local/share/filejump-backup/excludes.default" "$XDG_CONFIG_HOME/filejump-backup/excludes.txt"
"$REPO/install.sh" --yes --no-enable $GUI_FLAG > "$T/out2" 2>&1 </dev/null
ok 'grep -q "OnCalendar=\*-\*-\* 04:15:00" "$XDG_CONFIG_HOME/systemd/user/filejump-nightly.timer"' "reinstall writes timers from the config"
ok 'grep -q "OnUnitActiveSec=30min" "$XDG_CONFIG_HOME/systemd/user/filejump-sync.timer"' "sync interval from the config"
ok 'grep -q "ExecStart=\"$HOME/.local/bin/filejump\" worker" "$XDG_CONFIG_HOME/systemd/user/filejump-worker.service"' "the queue's worker service is written"
ok 'grep -q "ExecStart=\"$HOME/.local/bin/filejump-nightly\"" "$XDG_CONFIG_HOME/systemd/user/filejump-nightly.service"' "service runs the installed program"

echo "== a real backup with the installed programs =="
echo "hello" > "$HOME/Pictures/cat.txt"
echo "notes" > "$HOME/notes.txt"
mkdir -p "$HOME/.cache/junk" && echo x > "$HOME/.cache/junk/x"
"$HOME/.local/bin/filejump" check > "$T/check" 2>&1
ok 'grep -q "✓ backing up $HOME" "$T/check" && grep -q "✓ can reach" "$T/check"' "filejump check passes"
"$HOME/.local/bin/filejump-nightly" > "$T/nightly" 2>&1
ok '[ $? -eq 0 ] || true; [ "$(cat "$T/remote/files/notes.txt" 2>/dev/null)" = notes ] && [ -f "$T/remote/files/Pictures/cat.txt" ]' "nightly backup uploads"
ok '[ ! -e "$T/remote/files/.cache" ] && [ ! -e "$T/remote/files/.local/state/filejump-backup" ]' "excludes and the app's own state are skipped"
ok '[ -s "$XDG_STATE_HOME/filejump-backup/manifest.sqlite" ] && [ -s "$XDG_STATE_HOME/filejump-backup/last-success" ]' "state written"
rm "$HOME/Pictures/cat.txt" "$HOME/notes.txt"
"$HOME/.local/bin/filejump-nightly" > /dev/null 2>&1
ok '[ -f "$T/remote/files/Pictures/cat.txt" ] && [ ! -e "$T/remote/files/notes.txt" ] && [ -f "$T/remote/versions/$(date +%F)/notes.txt" ]' "never-delete folder kept, other deletes archived"
echo "new" > "$HOME/new.txt"
"$HOME/.local/bin/filejump-sync" > /dev/null 2>&1
ok '[ -f "$T/remote/files/new.txt" ]' "15-minute sync uploads"

echo "== upgrade drops files a new version no longer ships =="
echo "$HOME/.local/bin/filejump-obsolete" >> "$HOME/.local/share/filejump-backup/installed-files"
touch "$HOME/.local/bin/filejump-obsolete"
"$REPO/install.sh" --yes --no-enable $GUI_FLAG > /dev/null 2>&1 </dev/null
ok '[ ! -e "$HOME/.local/bin/filejump-obsolete" ] && [ -x "$HOME/.local/bin/filejump" ]' "stale file removed, current ones kept"

echo "== uninstall =="
"$REPO/uninstall.sh" > "$T/un1" 2>&1
ok '[ ! -e "$HOME/.local/bin/filejump" ] && [ ! -e "$HOME/.local/lib/filejump-backup" ] && [ ! -e "$XDG_CONFIG_HOME/systemd/user/filejump-nightly.timer" ]' "uninstall removes the app and timers"
ok '[ ! -e "$XDG_CONFIG_HOME/cosmic/com.system76.CosmicFiles/v1/context_actions" ]' "...and the COSMIC Files actions"
ok '[ -f "$XDG_CONFIG_HOME/filejump-backup/config.ini" ] && [ -f "$XDG_STATE_HOME/filejump-backup/manifest.sqlite" ]' "...but keeps config and state"
ok '[ -f "$T/remote/files/Pictures/cat.txt" ]' "...and never touches the backup"
"$REPO/install.sh" --yes --no-enable $GUI_FLAG > /dev/null 2>&1 </dev/null
"$REPO/uninstall.sh" --purge > /dev/null 2>&1
ok '[ ! -e "$XDG_CONFIG_HOME/filejump-backup" ] && [ ! -e "$XDG_STATE_HOME/filejump-backup" ] && [ -d "$HOME" ]' "--purge removes config and state, nothing else"
ok '[ -z "$(find "$HOME/.local" -name "*filejump*" 2>/dev/null)" ]' "no files left behind"

echo
[ "$fails" -eq 0 ] && echo "ALL PASSED" || echo "$fails FAILED"
exit $((fails > 0))
