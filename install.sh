#!/usr/bin/env bash
# Add the *source checkout* to the app grid (desktop entry + icon in
# ~/.local/share).  Do not combine with the Flatpak: this entry has the
# same ID and would shadow it.  Remove with:
#   rm ~/.local/share/applications/io.github.brent_holden.Looky.desktop
# (Before 1.5.0 the ID was dev.bholden.Looky; this script removes that
# entry and icon so the app doesn't show up twice.)
set -euo pipefail

here="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
data_home="${XDG_DATA_HOME:-$HOME/.local/share}"

mkdir -p "$data_home/applications" "$data_home/icons/hicolor/scalable/apps"
rm -f "$data_home/applications/dev.bholden.Looky.desktop" \
  "$data_home/icons/hicolor/scalable/apps/dev.bholden.Looky.svg"

install -m 0644 "$here/data/io.github.brent_holden.Looky.svg" \
  "$data_home/icons/hicolor/scalable/apps/io.github.brent_holden.Looky.svg"

sed "s|@EXEC@|$here/looky|" \
  "$here/data/io.github.brent_holden.Looky.desktop" \
  > "$data_home/applications/io.github.brent_holden.Looky.desktop"

command -v update-desktop-database >/dev/null 2>&1 \
  && update-desktop-database "$data_home/applications" || true

echo "Installed. Find “Looky” in the app grid (or run $here/looky)."
