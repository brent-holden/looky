#!/usr/bin/env bash
# Build Looky as a Flatpak and install it for the current user.
#
# Needs (once):  flatpak install --user flathub org.flatpak.Builder org.gnome.Sdk//51
#
#   flatpak/build.sh           build + install
#   flatpak/build.sh --bundle  also write looky.flatpak (a single file you can share)
set -euo pipefail

here="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
state="$here/../.flatpak-builder"
cd "$here"

flatpak run org.flatpak.Builder \
  --user --install --force-clean \
  --state-dir="$state" \
  --repo="$state/repo" \
  "$state/build" \
  io.github.brent_holden.Looky.yml

if [[ "${1:-}" == "--bundle" ]]; then
  flatpak build-bundle "$state/repo" "$here/../looky.flatpak" io.github.brent_holden.Looky \
    --runtime-repo=https://flathub.org/repo/flathub.flatpakrepo
  echo "Wrote $(cd "$here/.." && pwd)/looky.flatpak"
fi

echo
echo "Installed. Run it from the app grid, or:  flatpak run io.github.brent_holden.Looky"
