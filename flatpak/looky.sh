#!/bin/sh
# Launcher installed as /app/bin/looky inside the Flatpak.
export PYTHONPATH=/app/share/looky
exec python3 -m looky "$@"
