#!/usr/bin/env bash
# Install the dependencies with install.sh, then run both test suites, in fresh containers.
# Usage: tests/test_distros.sh [IMAGE...]   (default: debian:12 ubuntu:24.04 fedora:41 archlinux:latest)
set -uo pipefail
REPO="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
[ $# -gt 0 ] || set -- debian:12 ubuntu:24.04 fedora:41 archlinux:latest
status=0
for image in "$@"; do
  echo "################ $image"
  docker run --rm -v "$REPO:/src:ro" -e PYTHONDONTWRITEBYTECODE=1 -e DEBIAN_FRONTEND=noninteractive "$image" bash -c '
    set -e
    command -v pacman >/dev/null && pacman -Sy --noconfirm >/dev/null
    cp -r /src /work && cd /work
    ./install.sh --install-deps --yes --no-setup --no-enable > /tmp/install.log 2>&1 || { cat /tmp/install.log; exit 1; }
    grep -E "missing|warning" /tmp/install.log || true
    echo "rclone: $(rclone version | head -1)  python: $(python3 --version)"
    python3 -c "
import gi
gi.require_version(\"Gtk\", \"3.0\")
try:
    gi.require_version(\"AyatanaAppIndicator3\", \"0.1\"); from gi.repository import AyatanaAppIndicator3
except ValueError:
    gi.require_version(\"AppIndicator3\", \"0.1\"); from gi.repository import AppIndicator3
print(\"panel icon libraries: ok\")"
    ls /usr/lib*/nautilus/extensions-*/libnautilus-python.so /usr/lib/*/nautilus/extensions-*/libnautilus-python.so 2>/dev/null | head -1 | sed "s/^/nautilus-python: /"
    command -v zenity >/dev/null && echo "zenity: ok"
    python3 tests/test_e2e.py | tail -1
    python3 tests/test_e2e.py --backend fake | tail -1
    python3 tests/test_factory.py | tail -1
    python3 tests/test_rc.py | tail -1
    python3 tests/test_nautilus.py | tail -1
    python3 tests/test_cosmic.py | tail -1
    python3 tests/test_queue.py | tail -1
    python3 tests/test_settings.py 2>/dev/null | tail -1
    tests/test_install.sh | tail -1
  ' || status=1
done
exit $status
