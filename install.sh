#!/usr/bin/env bash
# Add the *source checkout* to the app grid (desktop entry + icon in
# ~/.local/share).  Do not combine with the Flatpak: this entry has the
# same ID and would shadow it.  Remove with:
#   rm ~/.local/share/applications/dev.bholden.Looky.desktop
set -euo pipefail

here="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
data_home="${XDG_DATA_HOME:-$HOME/.local/share}"

mkdir -p "$data_home/applications" "$data_home/icons/hicolor/scalable/apps"

install -m 0644 "$here/data/dev.bholden.Looky.svg" \
  "$data_home/icons/hicolor/scalable/apps/dev.bholden.Looky.svg"

sed "s|@EXEC@|$here/looky|" \
  "$here/data/dev.bholden.Looky.desktop" \
  > "$data_home/applications/dev.bholden.Looky.desktop"

command -v update-desktop-database >/dev/null 2>&1 \
  && update-desktop-database "$data_home/applications" || true

echo "Installed. Find “Looky” in the app grid (or run $here/looky)."
