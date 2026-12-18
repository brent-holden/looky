# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Brent Holden
"""Boot menu (GRUB), boot splash (Plymouth), login screen (GDM) and
all-users themes.

These need root, so they are only offered outside the Flatpak (the .rpm
and .deb packages, or a source checkout): the Flatpak sandbox can't ask
for an administrator password
(working around that would mean giving it access to run anything on the
computer).  Changes are made by :mod:`root_helper`, started through
``pkexec`` — one password prompt per batch of steps.

Everything that only *reads* (what's in use, what's installed) works
without root.
"""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import sys
from dataclasses import dataclass
from pathlib import Path

from . import core
from .core import InstallError

HELPER = Path(__file__).resolve().with_name("root_helper.py")
MARKER = ".looky-installed"
SYSTEM_KINDS = ("grub", "plymouth", "gdm")
KIND_TITLES = {"grub": "Boot Menu (GRUB)", "plymouth": "Boot Splash (Plymouth)",
               "gdm": "Login Screen (GDM)"}
# gnome-look.org categories for these
CATEGORIES = (("109", "GRUB Themes"), ("108", "Boot Splash Themes"),
              ("131", "Login Screen Themes"))


def _root(path: str) -> Path:
    """A system path (redirected under LOOKY_HELPER_ROOT in tests)."""
    return Path(os.environ.get("LOOKY_HELPER_ROOT", "") + path)


def available() -> bool:
    """Root features work here: not in the Flatpak, and pkexec exists."""
    if os.environ.get("LOOKY_HELPER_DIRECT") == "1":
        return True
    return (not core.in_flatpak() and shutil.which("pkexec") is not None
            and HELPER.is_file())


def missing_tools() -> list[str]:
    """Tools the root features would need that aren't installed."""
    out = []
    if not (shutil.which("update-grub") or shutil.which("grub2-mkconfig")
            or shutil.which("grub-mkconfig")):
        out.append("GRUB tools (grub2-mkconfig / update-grub)")
    if not (shutil.which("plymouth-set-default-theme")
            or (shutil.which("update-alternatives") and shutil.which("update-initramfs"))):
        out.append("Plymouth tools (plymouth-set-default-theme)")
    if not shutil.which("glib-compile-resources"):
        out.append("glib-compile-resources (for login screen themes)")
    return out


# --- running the helper --------------------------------------------------------


def run_plan(ops: list[dict]) -> list[dict]:
    """Run steps as root (one password prompt).  Raises InstallError."""
    if not ops:
        return []
    staging = core.new_staging_dir()
    plan = staging / "plan.json"
    plan.write_text(json.dumps({"ops": ops}), encoding="utf-8")
    python = "/usr/bin/python3" if os.path.exists("/usr/bin/python3") else sys.executable
    if os.environ.get("LOOKY_HELPER_DIRECT") == "1":   # tests: no root, no prompt
        cmd = [sys.executable, "-I", str(HELPER), str(plan)]
    else:
        cmd = ["pkexec", python, "-I", str(HELPER), str(plan)]
    try:
        proc = subprocess.run(cmd, capture_output=True, text=True, timeout=3600)
    except (OSError, subprocess.SubprocessError) as exc:
        raise InstallError(f"Couldn't ask for administrator rights: {exc}") from exc
    finally:
        shutil.rmtree(staging, ignore_errors=True)
    if proc.returncode in (126, 127) and not proc.stdout.strip():
        raise InstallError("No administrator password was given, so nothing was changed.")
    try:
        result = json.loads(proc.stdout.strip().splitlines()[-1])
    except (ValueError, IndexError) as exc:
        detail = (proc.stderr or proc.stdout).strip()[-400:]
        raise InstallError(f"The administrator step failed.\n{detail}") from exc
    if not result.get("ok"):
        raise InstallError(result.get("error") or "The administrator step failed.")
    return result.get("done") or []


# --- what's there ----------------------------------------------------------------


def _ours(path: Path) -> bool:
    return (path / MARKER).is_file() and not path.is_symlink()


def grub_default() -> str:
    try:
        return _root("/etc/default/grub").read_text(encoding="utf-8")
    except OSError:
        return ""


def grub_current() -> str:
    """Name of the GRUB theme in use ("" for none)."""
    value = ""
    for m in re.finditer(r"^[ \t]*GRUB_THEME=(.*)$", grub_default(), re.MULTILINE):
        value = m.group(1).strip().strip("'\"")
    m = re.search(r"/themes/([^/]+)/[^/]+$", value)
    return m.group(1) if m else ""


def grub_restorable() -> bool:
    return (_root("/var/lib/looky/grub") / "default-grub.orig").is_file()


def plymouth_themes() -> list[tuple[str, bool]]:
    """(name, installed by Looky) for every boot splash theme."""
    root = _root("/usr/share/plymouth/themes")
    out = []
    try:
        entries = sorted(root.iterdir(), key=lambda p: p.name.lower())
    except OSError:
        return []
    for entry in entries:
        if entry.is_dir() and (entry / f"{entry.name}.plymouth").is_file():
            out.append((entry.name, _ours(entry)))
    return out


def plymouth_current() -> str:
    try:
        text = _root("/etc/plymouth/plymouthd.conf").read_text(encoding="utf-8")
        m = re.search(r"^\s*Theme\s*=\s*(\S+)", text, re.MULTILINE)
        if m:
            return m.group(1)
    except OSError:
        pass
    link = _root("/usr/share/plymouth/themes/default.plymouth")
    if link.is_symlink():
        return Path(os.path.realpath(link)).stem
    if shutil.which("plymouth-set-default-theme") and "LOOKY_HELPER_ROOT" not in os.environ:
        try:
            return subprocess.run(["plymouth-set-default-theme"], capture_output=True,
                                  text=True, timeout=10).stdout.strip()
        except (OSError, subprocess.SubprocessError):
            pass
    return ""


def plymouth_restorable() -> bool:
    return (_root("/var/lib/looky") / "plymouth.json").is_file()


@dataclass(frozen=True)
class GdmState:
    theme: str = ""          # "" = GNOME's own
    replaced: bool = False   # a gnome-shell update put its own file back


def gdm_state() -> GdmState:
    try:
        data = json.loads((_root("/var/lib/looky/gdm") / "state.json").read_text())
    except (OSError, ValueError):
        return GdmState()
    if not isinstance(data, dict) or not data.get("theme"):
        return GdmState()
    target = (_root("/usr/share/gnome-shell/theme/looky/gnome-shell-theme.gresource")
              if data.get("mode") == "alternatives"
              else _root("/usr/share/gnome-shell/gnome-shell-theme.gresource"))
    try:
        import hashlib

        current = hashlib.sha256(target.read_bytes()).hexdigest()
    except OSError:
        current = ""
    return GdmState(theme=str(data["theme"]), replaced=current != data.get("ours_sha"))


def all_users_themes() -> list[core.InstalledTheme]:
    """Themes Looky installed into /usr/share for every user."""
    out = []
    for area, root in (("icons", _root("/usr/share/icons")), ("themes", _root("/usr/share/themes"))):
        try:
            entries = sorted(root.iterdir(), key=lambda p: p.name.lower())
        except OSError:
            continue
        for entry in entries:
            if entry.is_dir() and _ours(entry):
                kinds = core.theme_kinds(entry) & core._AREA_KINDS[area]
                if kinds:
                    out.append(core.InstalledTheme(entry.name, core.theme_display_name(entry),
                                                   kinds, root, area))
    return out


# --- which packs Looky installed system-wide (for names and badges) -----------


def _records_path() -> Path:
    return core._records_path().with_name("system.json")


def load_records() -> dict[str, dict]:
    """{"grub/Name" etc.: {"product_id", "product_name"}}"""
    try:
        data = json.loads(_records_path().read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    themes = data.get("themes") if isinstance(data, dict) else None
    return {k: v for k, v in (themes or {}).items()
            if isinstance(k, str) and isinstance(v, dict)}


def record(keys: list[str], source: core.InstallSource | None) -> None:
    """Remember system-wide installs (with their pack, if known)."""
    records = load_records()
    for key in keys:
        records[key] = ({"product_id": source.product_id, "product_name": source.product_name}
                        if source else {})
    _save(records)


def forget(key: str) -> None:
    records = load_records()
    records.pop(key, None)
    _save(records)


def _save(records: dict) -> None:
    path = _records_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps({"version": 1, "themes": records}, indent=1), encoding="utf-8")


def grub_themes() -> list[str]:
    """GRUB themes Looky installed (GRUB's folder is root-only, so this
    comes from Looky's own records)."""
    return sorted(k.split("/", 1)[1] for k in load_records() if k.startswith("grub/"))


def product_ids() -> set[str]:
    return {r["product_id"] for r in load_records().values() if r.get("product_id")}


# --- plans -------------------------------------------------------------------------


def install_ops(theme: core.IconTheme, *, all_users: bool = False,
                product_id: str = "") -> list[dict]:
    """Steps to install a theme from a pack system-wide."""
    if theme.target == "gdm":
        resource = _gdm_resource(theme.source_dir)
        return [{"op": "gdm-apply", "gresource": str(resource), "name": theme.install_name}]
    kind = theme.target if theme.target in ("grub", "plymouth") else (
        theme.target if all_users else None)
    if kind is None:
        return []
    return [{"op": "install", "kind": kind, "src": str(theme.source_dir),
             "name": theme.install_name, "product": product_id}]


def _gdm_resource(directory: Path) -> Path:
    for candidate in sorted(directory.glob("*.gresource")):
        if candidate.is_file() and not candidate.is_symlink():
            return candidate
    raise InstallError("No login screen resource found in that theme.")
