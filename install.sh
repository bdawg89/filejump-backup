#!/usr/bin/env bash
# Install FileJump Backup for the current user (no root needed, except to install missing packages).
set -euo pipefail

usage() {
  cat <<'EOF'
Usage: ./install.sh [options]

  --install-deps   install missing packages with your package manager (asks for sudo)
  --no-gui         command line and timers only: no panel icon, Nautilus badges or dialogs
  --cosmic-applet  also build and use the COSMIC panel applet (needs Rust; see README)
  --no-setup       don't run `filejump setup` afterwards
  --no-enable      install the timers but don't turn them on
  --prefix DIR     where to install (default ~/.local)
  -y, --yes        don't ask before replacing an older install
  -h, --help       this help

Supported: Debian 12+, Ubuntu 22.04+ (and Pop!_OS, Mint), Fedora 39+, Arch. Others work if the
dependencies listed in README.md are installed.
EOF
}

PREFIX="$HOME/.local"; GUI=1; SETUP=1; ENABLE=1; DEPS=0; YES=0; APPLET=0
while [ $# -gt 0 ]; do
  case "$1" in
    --install-deps) DEPS=1 ;;
    --no-gui) GUI=0 ;;
    --cosmic-applet) APPLET=1 ;;
    --no-setup) SETUP=0 ;;
    --no-enable) ENABLE=0 ;;
    --prefix) PREFIX="${2:?--prefix needs a folder}"; shift ;;
    --prefix=*) PREFIX="${1#*=}" ;;
    -y|--yes) YES=1 ;;
    -h|--help) usage; exit 0 ;;
    *) echo "Unknown option: $1" >&2; usage >&2; exit 2 ;;
  esac
  shift
done

SRC="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
PREFIX="$(mkdir -p "$PREFIX" && cd "$PREFIX" && pwd)"
BINDIR="$PREFIX/bin"
LIBDIR="$PREFIX/lib/filejump-backup"
SHAREDIR="$PREFIX/share"
DATADIR="$SHAREDIR/filejump-backup"
ICONDIR="$SHAREDIR/icons"
CONFIG_HOME="${XDG_CONFIG_HOME:-$HOME/.config}"
DATA_HOME="${XDG_DATA_HOME:-$HOME/.local/share}"
EXTDIR="$DATA_HOME/nautilus-python/extensions"
MANIFEST_LIST="$DATADIR/installed-files"

say()  { printf '%s\n' "$*"; }
step() { printf '\n== %s\n' "$*"; }
warn() { printf 'warning: %s\n' "$*" >&2; }
die()  { printf 'error: %s\n' "$*" >&2; exit 1; }
ask_yes() {  # ask_yes QUESTION -> 0 for yes (default yes)
  [ "$YES" = 1 ] && return 0
  [ -t 0 ] || return 0
  local a; read -r -p "$1 [Y/n] " a; [[ ! "$a" =~ ^[Nn] ]]
}

# ---------- dependencies ----------

FAMILY=other
if [ -r /etc/os-release ]; then
  . /etc/os-release
  case " ${ID:-} ${ID_LIKE:-} " in
    *" debian "*|*" ubuntu "*) FAMILY=debian ;;
    *" fedora "*|*" rhel "*) FAMILY=fedora ;;
    *" arch "*) FAMILY=arch ;;
  esac
fi

case "$FAMILY" in
  debian) CORE_PKGS="rclone python3 gnupg"
          GUI_PKGS="python3-gi gir1.2-gtk-3.0 gir1.2-ayatanaappindicator3-0.1 python3-nautilus zenity xdg-utils shared-mime-info desktop-file-utils"
          PKG_INSTALL="apt-get install -y" ;;
  fedora) CORE_PKGS="rclone python3 gnupg2"
          GUI_PKGS="python3-gobject gtk3 libayatana-appindicator-gtk3 nautilus-python zenity xdg-utils shared-mime-info desktop-file-utils"
          PKG_INSTALL="dnf install -y" ;;
  arch)   CORE_PKGS="rclone python gnupg"
          GUI_PKGS="python-gobject gtk3 libayatana-appindicator python-nautilus zenity xdg-utils shared-mime-info desktop-file-utils"
          PKG_INSTALL="pacman -S --needed --noconfirm" ;;
  *)      CORE_PKGS="rclone python3 gnupg"
          GUI_PKGS="PyGObject GTK3 libayatana-appindicator(GTK3) nautilus-python zenity xdg-utils shared-mime-info"
          PKG_INSTALL="" ;;
esac

py_ok() { python3 - "$@" >/dev/null 2>&1; }
missing_core() {
  local m=()
  if ! command -v python3 >/dev/null || ! py_ok <<<'import sys, sqlite3; assert sys.version_info >= (3, 9)'; then
    m+=("python3 (3.9 or newer, with sqlite3)")
  fi
  if ! command -v rclone >/dev/null; then
    m+=("rclone")
  else
    local ver; ver="$(rclone version 2>/dev/null | awk 'NR==1 {print $2}')"
    [[ "$ver" =~ ^v(1\.(5[3-9]|[6-9][0-9])|[2-9]\.) ]] || m+=("rclone 1.53 or newer (you have ${ver:-an unknown version})")
  fi
  command -v gpg >/dev/null || m+=("gpg (only needed if your rclone config is encrypted)")
  [ ${#m[@]} -eq 0 ] || printf '%s\n' "${m[@]}"
}
missing_gui() {
  local m=()
  py_ok <<<'import gi; gi.require_version("Gtk", "3.0"); from gi.repository import Gtk' || m+=("PyGObject + GTK 3")
  py_ok <<<'
import gi
try:
    gi.require_version("AyatanaAppIndicator3", "0.1")
except ValueError:
    gi.require_version("AppIndicator3", "0.1")' || m+=("libayatana-appindicator for GTK 3 (panel icon)")
  compgen -G '/usr/lib*/nautilus/extensions-*/libnautilus-python.so' >/dev/null \
    || compgen -G '/usr/lib*/*/nautilus/extensions-*/libnautilus-python.so' >/dev/null \
    || m+=("nautilus-python (Nautilus badges and right-click menu)")
  command -v zenity >/dev/null || m+=("zenity (dialogs)")
  command -v xdg-open >/dev/null || m+=("xdg-utils")
  command -v update-mime-database >/dev/null || m+=("shared-mime-info")
  [ ${#m[@]} -eq 0 ] || printf '%s\n' "${m[@]}"
}

install_pkgs() {
  [ -n "$PKG_INSTALL" ] || die "Don't know your package manager; install these yourself: $*"
  local sudo=(); [ "$(id -u)" -eq 0 ] || sudo=(sudo)
  [ "$FAMILY" = debian ] && "${sudo[@]}" apt-get update -qq
  # shellcheck disable=SC2086
  "${sudo[@]}" $PKG_INSTALL "$@"
}

step "Checking dependencies"
mapfile -t MC < <(missing_core)
MG=(); [ "$GUI" = 1 ] && mapfile -t MG < <(missing_gui)
if [ ${#MC[@]} -gt 0 ] || [ ${#MG[@]} -gt 0 ]; then
  for m in "${MC[@]}" "${MG[@]}"; do say "  missing: $m"; done
  pkgs="$CORE_PKGS"; [ "$GUI" = 1 ] && pkgs="$pkgs $GUI_PKGS"
  if [ "$DEPS" = 1 ]; then
    # shellcheck disable=SC2086
    install_pkgs $pkgs
    mapfile -t MC < <(missing_core)
    [ "$GUI" = 1 ] && mapfile -t MG < <(missing_gui)
  else
    say ""
    if [ -n "$PKG_INSTALL" ]; then
      say "Install them with:"; say "  sudo $PKG_INSTALL $pkgs"
    else
      say "Install the packages that provide them, then run this again."
    fi
    say "(or run ./install.sh --install-deps)"
  fi
fi
for m in "${MC[@]}"; do
  case "$m" in gpg*) warn "$m" ;; *) die "still missing: $m" ;; esac
done
[ ${#MG[@]} -gt 0 ] && warn "continuing without: ${MG[*]}"
say "  ok"

# ---------- an older, hand-built install (rclone-backup.sh + timers) ----------

LEGACY=()
for f in "$CONFIG_HOME/systemd/user/rclone-backup.timer" "$CONFIG_HOME/systemd/user/rclone-backup-quick.timer" \
         "$HOME/.local/bin/rclone-backup.sh" "$EXTDIR/backup_emblems.py"; do
  [ -e "$f" ] && LEGACY+=("$f")
done
if [ ${#LEGACY[@]} -gt 0 ]; then
  step "Replacing an older FileJump Backup install"
  say "  Found: ${LEGACY[*]}"
  ask_yes "  Turn off its timers and move its files to $DATADIR/legacy?" || die "Stopped; nothing was changed."
  mkdir -p "$DATADIR/legacy"
  systemctl --user disable --now rclone-backup.timer rclone-backup-quick.timer >/dev/null 2>&1 || true
  for f in "$CONFIG_HOME"/systemd/user/rclone-backup{,-quick}.{service,timer} \
           "$HOME"/.local/bin/{rclone-backup.sh,rclone-backup-quick,rclone-backup-manifest.py} \
           "$EXTDIR/backup_emblems.py" "$HOME/.local/lib/filejump-backup/README.md"; do
    [ -e "$f" ] && mv -f "$f" "$DATADIR/legacy/"
  done
  systemctl --user daemon-reload >/dev/null 2>&1 || true
  say "  Done. A sync that was already running carries on until it finishes."
fi

# ---------- files ----------

step "Installing to $PREFIX"
mkdir -p "$DATADIR"
: > "$MANIFEST_LIST.new"
put() {  # put MODE SRC DEST: copy with @PLACEHOLDERS@ filled in
  mkdir -p "$(dirname "$3")"
  sed -e "s|@BINDIR@|$BINDIR|g" -e "s|@LIBDIR@|$LIBDIR|g" -e "s|@DATADIR@|$DATADIR|g" -e "s|@ICONDIR@|$ICONDIR|g" \
    "$2" > "$3.tmp"
  chmod "$1" "$3.tmp"
  mv -f "$3.tmp" "$3"
  echo "$3" >> "$MANIFEST_LIST.new"
}
for f in filejump filejump-sync filejump-nightly; do put 755 "$SRC/bin/$f" "$BINDIR/$f"; done
(cd "$SRC/lib" && find . -name '*.py' -not -path '*/__pycache__/*') | while read -r f; do
  put 644 "$SRC/lib/$f" "$LIBDIR/${f#./}"
done
put 644 "$SRC/data/excludes.default" "$DATADIR/excludes.default"
put 644 "$SRC/data/config.example.ini" "$DATADIR/config.example.ini"
put 644 "$SRC/README.md" "$DATADIR/README.md"
(cd "$SRC/data/icons" && find . -name '*.svg') | while read -r icon; do
  put 644 "$SRC/data/icons/$icon" "$ICONDIR/${icon#./}"
done
put 644 "$SRC/data/mime/filejump-cloud.xml" "$SHAREDIR/mime/packages/filejump-cloud.xml"
put 644 "$SRC/data/applications/filejump-open.desktop.in" "$SHAREDIR/applications/filejump-open.desktop"

if [ "$GUI" = 1 ]; then
  put 755 "$SRC/bin/filejump-tray" "$BINDIR/filejump-tray"
  put 644 "$SRC/data/applications/filejump-activity.desktop.in" "$SHAREDIR/applications/filejump-activity.desktop"
  put 644 "$SRC/data/applications/filejump-settings.desktop.in" "$SHAREDIR/applications/filejump-settings.desktop"
  put 644 "$SRC/data/autostart/filejump-tray.desktop.in" "$CONFIG_HOME/autostart/filejump-tray.desktop"
  put 644 "$SRC/nautilus/filejump_backup.py" "$EXTDIR/filejump_backup.py"
fi

# The COSMIC panel applet: built from applet/ with --cosmic-applet; an installed one is kept on reinstall.
APPLET_BIN="$BINDIR/cosmic-applet-filejump"
APPLET_DESKTOP="$SHAREDIR/applications/dev.filejump.BackupApplet.desktop"
if [ "$GUI" = 1 ] && [ "$APPLET" = 1 ]; then
  step "Building the COSMIC panel applet (the first build takes several minutes)"
  command -v cargo >/dev/null || die "the applet needs Rust (cargo): see https://rustup.rs"
  if ! (cd "$SRC/applet" && cargo build --release 2>&1 | tail -3); then
    die "the applet didn't build (see above). It needs the development packages for xkbcommon, fontconfig, freetype and expat (Debian/Ubuntu: libxkbcommon-dev libfontconfig-dev libfreetype-dev libexpat1-dev pkgconf)."
  fi
  [ -x "$SRC/applet/target/release/cosmic-applet-filejump" ] || die "the applet didn't build (see above)"
  install -Dm755 "$SRC/applet/target/release/cosmic-applet-filejump" "$APPLET_BIN"
  echo "$APPLET_BIN" >> "$MANIFEST_LIST.new"
  put 644 "$SRC/data/applications/dev.filejump.BackupApplet.desktop.in" "$APPLET_DESKTOP"
elif [ "$GUI" = 1 ] && [ -x "$APPLET_BIN" ]; then
  echo "$APPLET_BIN" >> "$MANIFEST_LIST.new"  # keep the one already built
  put 644 "$SRC/data/applications/dev.filejump.BackupApplet.desktop.in" "$APPLET_DESKTOP"
fi

# Files from a previous version that this one no longer installs.
if [ -f "$MANIFEST_LIST" ]; then
  sort -u "$MANIFEST_LIST.new" > "$MANIFEST_LIST.sorted"
  sort -u "$MANIFEST_LIST" | comm -23 - "$MANIFEST_LIST.sorted" | while read -r old; do rm -f "$old"; done
  rm -f "$MANIFEST_LIST.sorted"
fi
mv -f "$MANIFEST_LIST.new" "$MANIFEST_LIST"

command -v update-mime-database >/dev/null && update-mime-database "$SHAREDIR/mime" >/dev/null 2>&1 || true
command -v gtk-update-icon-cache >/dev/null && gtk-update-icon-cache -q -t -f "$ICONDIR/hicolor" >/dev/null 2>&1 || true
command -v update-desktop-database >/dev/null && update-desktop-database "$SHAREDIR/applications" >/dev/null 2>&1 || true
command -v xdg-mime >/dev/null && xdg-mime default filejump-open.desktop application/x-filejump-cloud application/x-filejump-cloud-folder >/dev/null 2>&1 || true
# COSMIC Files can't show badges yet, but it can offer our right-click actions.
if [ "$GUI" = 1 ] && command -v cosmic-files >/dev/null; then
  "$BINDIR/filejump" cosmic-files install | sed 's/^/  /' || warn "couldn't add the COSMIC Files actions"
fi
say "  ok ($(wc -l < "$MANIFEST_LIST") files)"

case ":$PATH:" in *":$BINDIR:"*) ;; *) warn "$BINDIR isn't on your PATH; add it to run \`filejump\` by name." ;; esac

# ---------- config and timers ----------

FJ="$BINDIR/filejump"
CONFIG="${FILEJUMP_BACKUP_CONFIG:-$CONFIG_HOME/filejump-backup/config.ini}"
if [ -f "$CONFIG" ]; then
  step "Updating the timers from $CONFIG"
  if [ "$ENABLE" = 1 ]; then "$FJ" install-units || warn "timers not updated (see above)"
  else "$FJ" install-units --no-enable || warn "timers not written (see above)"; fi
elif [ "$SETUP" = 1 ] && [ -t 0 ]; then
  step "Setting up"
  "$FJ" setup || warn "setup didn't finish; run \`filejump setup\` again any time"
else
  say ""
  say "Next: run \`filejump setup\` to choose your rclone remote and turn the backups on."
fi

# ---------- desktop session ----------

if [ "$GUI" = 1 ] && [ "$APPLET" = 1 ] && [ -f "$CONFIG" ]; then
  step "Adding the applet to the COSMIC panel"
  "$FJ" panel applet || warn "add “FileJump Backup” yourself in Settings > Desktop > Panel > Configure panel applets"
elif [ "$GUI" = 1 ] && [ -n "${WAYLAND_DISPLAY:-}${DISPLAY:-}" ] && [ -f "$CONFIG" ] \
     && ! grep -qE '^panel *= *applet' "$CONFIG"; then
  pkill -f "python3 $BINDIR/[f]ilejump-tray" >/dev/null 2>&1 || true
  pkill -f "$BINDIR/[f]ilejump-tray" >/dev/null 2>&1 || true
  sleep 1
  setsid -f "$BINDIR/filejump-tray" >/dev/null 2>&1 < /dev/null || true
  say ""
  say "Panel icon started."
fi
if [ "$GUI" = 1 ] && [ -f "$CONFIG" ]; then
  say "Restart Nautilus to load the badges:  nautilus -q"
fi
say ""
say "Installed FileJump Backup. Documentation: $DATADIR/README.md"
