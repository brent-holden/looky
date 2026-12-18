#!/usr/bin/env bash
# Build the Looky .rpm (noarch) into dist/.
#   packaging/build-rpm.sh          needs: rpm-build, desktop-file-utils
set -euo pipefail
here="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
version=$(sed -n 's/^__version__ = "\(.*\)"/\1/p' "$here/src/looky/__init__.py")
top=$(mktemp -d)
trap 'rm -rf "$top"' EXIT
rpmbuild -bb --quiet \
  --define "_topdir $top" \
  --define "looky_version $version" \
  --define "looky_src $here" \
  --define "looky_date $(LC_ALL=C date '+%a %b %d %Y')" \
  "$here/packaging/looky.spec"
mkdir -p "$here/dist"
find "$top/RPMS" -name '*.rpm' -exec cp {} "$here/dist/" \;
ls "$here"/dist/looky-"$version"-*.rpm
