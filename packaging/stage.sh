#!/usr/bin/env bash
# Install Looky's files into a root tree, as a system package lays them out.
# Shared by the .rpm and .deb builds.
#
#   packaging/stage.sh DESTDIR
#
#   /usr/bin/looky                         launcher
#   /usr/share/looky/looky/                the Python package (incl. root_helper.py)
#   /usr/share/applications, icons, metainfo
set -euo pipefail
dest="${1:?usage: stage.sh DESTDIR}"
here="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
id=io.github.brent_holden.Looky

install -d "$dest/usr/share/looky/looky"
install -m 0644 "$here"/src/looky/*.py "$dest/usr/share/looky/looky/"
install -Dm 0755 "$here/packaging/looky-launcher" "$dest/usr/bin/looky"
install -Dm 0644 "$here/data/$id.svg" "$dest/usr/share/icons/hicolor/scalable/apps/$id.svg"
install -Dm 0644 "$here/data/$id.metainfo.xml" "$dest/usr/share/metainfo/$id.metainfo.xml"
install -d "$dest/usr/share/applications"
sed 's|@EXEC@|looky|' "$here/data/$id.desktop" > "$dest/usr/share/applications/$id.desktop"
chmod 0644 "$dest/usr/share/applications/$id.desktop"
install -Dm 0644 "$here/LICENSE" "$dest/usr/share/licenses/looky/LICENSE"
