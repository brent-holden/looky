#!/usr/bin/env bash
# Build the Looky .deb (all architectures) into dist/.
#   packaging/build-deb.sh          needs: dpkg-deb (Debian/Ubuntu)
#
# On a host without dpkg-deb (e.g. Fedora), it re-runs itself in a clean
# Ubuntu 26.04 container with podman or docker.
set -euo pipefail
here="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
if ! command -v dpkg-deb >/dev/null 2>&1; then
  runner="$(command -v podman || command -v docker || true)"
  [ -n "$runner" ] || { echo "need dpkg-deb, or podman/docker to build in Ubuntu" >&2; exit 1; }
  echo "==> dpkg-deb not found; building in Ubuntu 26.04"
  exec "$runner" run --rm -v "$here":/src:Z -w /src docker.io/library/ubuntu:26.04 \
    bash -euo pipefail -c 'apt-get update -qq && DEBIAN_FRONTEND=noninteractive apt-get install -y -qq --no-install-recommends dpkg-dev >/dev/null && exec packaging/build-deb.sh'
fi
version=$(sed -n 's/^__version__ = "\(.*\)"/\1/p' "$here/src/looky/__init__.py")
root=$(mktemp -d)
trap 'rm -rf "$root"' EXIT
"$here/packaging/stage.sh" "$root"
# Debian keeps licence and changelog in /usr/share/doc/<package>/
rm -rf "$root/usr/share/licenses"
install -d "$root/usr/share/doc/looky"
cat > "$root/usr/share/doc/looky/copyright" <<COPYRIGHT
Format: https://www.debian.org/doc/packaging-manuals/copyright-format/1.0/
Upstream-Name: Looky
Source: https://github.com/brent-holden/looky

Files: *
Copyright: 2026 Brent Holden
License: GPL-3.0-or-later
 On Debian systems, the full text of the GNU General Public License
 version 3 can be found in /usr/share/common-licenses/GPL-3.
COPYRIGHT
printf 'looky (%s) unstable; urgency=medium\n\n  * Looky %s; see https://github.com/brent-holden/looky/releases\n\n -- Brent Holden <brent.holden@gmail.com>  %s\n' \
  "$version" "$version" "$(LC_ALL=C date -R)" | gzip -9n > "$root/usr/share/doc/looky/changelog.gz"
chmod 0644 "$root/usr/share/doc/looky/"*
install -d "$root/DEBIAN"
size=$(du -sk --exclude=DEBIAN "$root" | cut -f1)
cat > "$root/DEBIAN/control" <<CONTROL
Package: looky
Version: $version
Section: gnome
Priority: optional
Architecture: all
Maintainer: Brent Holden <brent.holden@gmail.com>
Installed-Size: $size
Depends: python3, python3-gi, gir1.2-gtk-4.0, gir1.2-adw-1, gir1.2-gdkpixbuf-2.0, libarchive13t64 | libarchive13, pkexec | policykit-1
Recommends: libglib2.0-dev-bin, gnome-shell-extension-user-theme
Homepage: https://github.com/brent-holden/looky
Description: Browse and install themes from gnome-look.org
 Browse icon, cursor, GTK and GNOME Shell themes from gnome-look.org with
 preview screenshots, and install and apply them with one click. Also
 handles boot menu (GRUB), boot splash (Plymouth) and login screen (GDM)
 themes, asking for an administrator password for those.
CONTROL
mkdir -p "$here/dist"
out="$here/dist/looky_${version}_all.deb"
dpkg-deb --build --root-owner-group -Zxz "$root" "$out" >/dev/null
echo "$out"
