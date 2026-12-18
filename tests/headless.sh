#!/bin/sh
# SPDX-License-Identifier: GPL-3.0-or-later
# Run a command (a GUI test, the screenshot renderer) on a private, headless
# display so no windows show up on your desktop:
#
#   tests/headless.sh python3 -I tests/test_gui_smoke.py
#
# Uses a headless mutter (Wayland) in its own D-Bus session if mutter is
# installed, otherwise Xvfb.  Your own session's display is never used.
set -eu
[ $# -gt 0 ] || { echo "usage: $0 command [args…]" >&2; exit 2; }

if command -v mutter >/dev/null 2>&1; then
    exec dbus-run-session -- sh -c '
        name="looky-headless-$$"
        runtime="${XDG_RUNTIME_DIR:-/tmp}"
        mutter --headless --wayland --no-x11 --virtual-monitor 1280x900 \
               --wayland-display "$name" >/dev/null 2>&1 &
        mutter_pid=$!
        trap "kill $mutter_pid 2>/dev/null" EXIT INT TERM
        i=0
        while [ ! -S "$runtime/$name" ]; do
            i=$((i + 1))
            [ $i -lt 100 ] || { echo "headless mutter did not start" >&2; exit 1; }
            sleep 0.1
        done
        unset DISPLAY
        WAYLAND_DISPLAY="$name" GDK_BACKEND=wayland "$@"
    ' sh "$@"
elif command -v xvfb-run >/dev/null 2>&1; then
    unset WAYLAND_DISPLAY
    GDK_BACKEND=x11 exec xvfb-run -a -s "-screen 0 1280x900x24" dbus-run-session -- "$@"
else
    echo "needs mutter or xvfb-run for a headless display" >&2
    exit 1
fi
