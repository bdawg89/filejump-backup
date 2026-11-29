#!/usr/bin/env bash
# Remove FileJump Backup for the current user. Your backup in the cloud is never touched.
set -euo pipefail

usage() {
  cat <<'EOF'
Usage: ./uninstall.sh [--purge] [--prefix DIR]

  --purge        also delete the config, the exclude list, the stored rclone password, logs and state
  --prefix DIR   where it was installed (default ~/.local)

Nothing is deleted from your cloud storage either way.
EOF
}

PREFIX="$HOME/.local"; PURGE=0
while [ $# -gt 0 ]; do
  case "$1" in
    --purge) PURGE=1 ;;
    --prefix) PREFIX="${2:?--prefix needs a folder}"; shift ;;
    --prefix=*) PREFIX="${1#*=}" ;;
    -h|--help) usage; exit 0 ;;
    *) echo "Unknown option: $1" >&2; usage >&2; exit 2 ;;
  esac
  shift
done

BINDIR="$PREFIX/bin"
DATADIR="$PREFIX/share/filejump-backup"
LIST="$DATADIR/installed-files"
CONFIG_HOME="${XDG_CONFIG_HOME:-$HOME/.config}"
UNIT_DIR="$CONFIG_HOME/systemd/user"
[ -f "$LIST" ] || { echo "FileJump Backup doesn't seem to be installed in $PREFIX (no $LIST)." >&2; exit 1; }

# Ask the installed code where the config, state and logs are before removing it.
PATHS=()
if [ "$PURGE" = 1 ] && [ -x "$BINDIR/filejump" ]; then
  mapfile -t PATHS < <(python3 - "$PREFIX/lib/filejump-backup" <<'EOF'
import sys
sys.path.insert(0, sys.argv[1])
import fjbackup as fj
# Only the app's own folders: an exclude list or password file kept elsewhere (e.g. next to
# rclone.conf) is yours, so it stays.
for p in (fj.CONFIG_DIR, fj.STATE_DIR, fj.LOG_DIR):
    print(p)
EOF
  )
fi

[ -x "$BINDIR/filejump" ] && "$BINDIR/filejump" cosmic-files remove 2>/dev/null | sed 's/^/  /' || true
# Take the applet out of the COSMIC panel layout (the panel then stops it).
[ -f "$PREFIX/lib/filejump-backup/fjcosmic.py" ] && python3 - "$PREFIX/lib/filejump-backup" <<'EOF' || true
import sys
sys.path.insert(0, sys.argv[1])
import fjcosmic
if fjcosmic.remove_applet():
    print("  Removed the applet from the COSMIC panel.")
EOF
echo "Turning off the timers…"
systemctl --user disable --now filejump-nightly.timer filejump-sync.timer filejump-worker.service >/dev/null 2>&1 || true
rm -f "$UNIT_DIR"/filejump-{nightly,sync}.{service,timer} "$UNIT_DIR/filejump-worker.service"
systemctl --user daemon-reload >/dev/null 2>&1 || true

echo "Stopping the panel icon…"
pkill -f "$BINDIR/[f]ilejump-tray" >/dev/null 2>&1 || true

echo "Removing files…"
while read -r f; do rm -f "$f"; done < "$LIST"
rm -f "$LIST"
rm -rf "$PREFIX/lib/filejump-backup"
rmdir "$DATADIR" 2>/dev/null || echo "  kept $DATADIR (it has other files, e.g. a backup of an older install)"
command -v update-mime-database >/dev/null && update-mime-database "$PREFIX/share/mime" >/dev/null 2>&1 || true
command -v gtk-update-icon-cache >/dev/null && gtk-update-icon-cache -q -t -f "$PREFIX/share/icons/hicolor" >/dev/null 2>&1 || true
command -v update-desktop-database >/dev/null && update-desktop-database "$PREFIX/share/applications" >/dev/null 2>&1 || true

if [ "$PURGE" = 1 ]; then
  echo "Deleting config, state and logs…"
  for p in "${PATHS[@]}"; do
    case "$p" in
      ""|/|"$HOME"|"$HOME/") ;;  # never
      *) rm -rf -- "$p" ;;
    esac
  done
  echo "  The GPG key used for the stored password (filejump-backup@localhost) was left in your keyring."
  echo "  Remove it with: gpg --delete-secret-and-public-key filejump-backup@localhost"
else
  echo "Kept your config (~/.config/filejump-backup), logs and state. Use --purge to delete them too."
fi
echo "Done. Restart Nautilus (nautilus -q) to drop the badges. Your cloud backup was not changed."
