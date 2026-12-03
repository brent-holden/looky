#!/usr/bin/env bash
# Build Looky as a Flatpak and install it for the current user.
#
# Needs (once):  flatpak install --user flathub org.flatpak.Builder org.gnome.Sdk//51
set -euo pipefail

here="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
state="$here/../.flatpak-builder"
cd "$here"

flatpak run org.flatpak.Builder \
  --user --install --force-clean \
  --state-dir="$state" \
  "$state/build" \
  dev.bholden.Looky.yml

echo
echo "Installed. Run it from the app grid, or:  flatpak run dev.bholden.Looky"
