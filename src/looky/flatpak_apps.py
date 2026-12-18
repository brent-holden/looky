# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Brent Holden
"""Let other Flatpak apps use the user's GTK theme.

Flatpak apps already see icon and cursor themes in ~/.local/share/icons
(Flatpak exposes that folder to every app).  They can't see GTK themes in
~/.local/share/themes, nor the GTK 4 styles Looky copies into
~/.config/gtk-4.0.  Read-only access to both fixes that: Flatpak mirrors
granted xdg-data / xdg-config folders into each app's own data and config
folders, which is where GTK looks.  The theme *setting* already reaches
sandboxed apps through the settings portal.

That access is granted with Flatpak's global user override, the file
``flatpak override --user --filesystem=…`` writes.  Looky edits only the
``filesystems`` key: turning it on adds its two entries (replacing any
other entry for the same folders, such as a "!" that blocks them), turning
it off removes exactly those two; everything else in the file is kept.
Inside Looky's own sandbox this needs
``--filesystem=xdg-data/flatpak/overrides:create``.
"""

from __future__ import annotations

import os
import shutil
from pathlib import Path

from . import core
from .core import InstallError

ENTRIES = ("xdg-data/themes:ro", "xdg-config/gtk-4.0:ro")
_GROUP = "Context"
_KEY = "filesystems"


def overrides_dir() -> Path:
    return core._host_data_home() / "flatpak" / "overrides"


def override_file() -> Path:
    return overrides_dir() / "global"


_PERMISSION = "xdg-data/flatpak/overrides"


def _sandbox_allows(info_path: str = "/.flatpak-info") -> bool:
    """Whether Looky's own sandbox can reach the overrides folder.

    Without the permission, writing there would land in the sandbox's
    private, throwaway filesystem and silently do nothing.
    """
    import configparser

    parser = configparser.ConfigParser(strict=False, interpolation=None)
    try:
        parser.read(info_path, encoding="utf-8")
    except (OSError, configparser.Error, UnicodeDecodeError):
        return False
    entries = _split(parser.get("Context", "filesystems", fallback=""))
    allowed = False
    for entry in entries:   # later entries win, like Flatpak does
        if _bare(entry) == _PERMISSION:
            allowed = not entry.startswith("!") and not entry.endswith(":ro")
    return allowed


def available() -> bool:
    """Whether the option makes sense (Flatpak in use) and can work here."""
    if core.in_flatpak():
        return _sandbox_allows()
    return shutil.which("flatpak") is not None or (core._host_data_home() / "flatpak").is_dir()


def _split(value: str) -> list[str]:
    return [v for v in (s.strip() for s in value.split(";")) if v]


def _bare(entry: str) -> str:
    """The folder an entry names, without "!" or a ":ro"/":rw"/":create" mode."""
    entry = entry.lstrip("!")
    head, sep, mode = entry.rpartition(":")
    return head if sep and mode in ("ro", "rw", "create") else entry


def _load():
    from gi.repository import GLib

    keyfile = GLib.KeyFile()
    path = override_file()
    if path.exists():
        try:
            keyfile.load_from_file(str(path), GLib.KeyFileFlags.KEEP_COMMENTS)
        except GLib.Error as exc:
            raise InstallError(f"Couldn't read Flatpak's settings: {exc.message}") from exc
    return keyfile


def _entries(keyfile) -> list[str]:
    from gi.repository import GLib

    try:
        return _split(keyfile.get_string(_GROUP, _KEY))
    except GLib.Error:
        return []


def enabled() -> bool:
    try:
        entries = _entries(_load())
    except InstallError:
        return False
    return all(e in entries for e in ENTRIES)


def set_enabled(on: bool) -> None:
    if os.environ.get("LOOKY_NO_SETTINGS_WRITES") == "1" and not os.environ.get(
            "LOOKY_TEST_FLATPAK_OVERRIDES"):
        raise InstallError("Changing desktop settings is disabled (test mode).")
    keyfile = _load()
    if on:
        # our folders in any other form (a "!" blocking them, another mode)
        # would conflict: replace them with the read-only entries
        ours = {_bare(e) for e in ENTRIES}
        entries = [e for e in _entries(keyfile) if _bare(e) not in ours] + list(ENTRIES)
    else:
        entries = [e for e in _entries(keyfile) if e not in ENTRIES]
    if entries:
        keyfile.set_string(_GROUP, _KEY, ";".join(entries) + ";")
    else:
        try:
            keyfile.remove_key(_GROUP, _KEY)
        except Exception:  # noqa: BLE001 — wasn't there
            pass
    path = override_file()
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        text = keyfile.to_data()[0]
        tmp = path.with_name(".global.looky-tmp")
        tmp.write_text(text, encoding="utf-8")
        tmp.replace(path)
    except OSError as exc:
        raise InstallError(f"Couldn't change Flatpak's settings: {exc}") from exc
