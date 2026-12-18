# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Brent Holden
"""Sample icons and cursors from an unpacked theme, for the review page.

GUI-free: this finds files and decodes Xcursor images; the window turns
them into textures.  Everything read here comes from an untrusted pack,
so paths must stay inside the pack and sizes are capped.
"""

from __future__ import annotations

import configparser
import os
import struct
from pathlib import Path

from .core import _read_index

# Icons most themes have, in a few spellings each.
SAMPLE_ICONS = (
    ("folder", "inode-directory"),
    ("user-home", "folder-home"),
    ("org.gnome.Nautilus", "system-file-manager", "nautilus"),
    ("utilities-terminal", "org.gnome.Terminal", "org.gnome.Ptyxis", "terminal"),
    ("web-browser", "firefox", "org.mozilla.firefox", "internet-web-browser"),
    ("org.gnome.Settings", "preferences-system", "gnome-control-center"),
    ("text-x-generic", "text-plain"),
    ("accessories-text-editor", "org.gnome.TextEditor", "gedit"),
)
SAMPLE_CURSORS = (
    ("left_ptr", "default", "arrow"),
    ("hand2", "pointer", "hand1", "pointing_hand"),
    ("xterm", "text", "ibeam"),
    ("watch", "wait"),
    ("sb_h_double_arrow", "ew-resize", "h_double_arrow", "size_hor"),
    ("crosshair", "cross"),
)
MAX_ICON_BYTES = 2 << 20
MAX_CURSOR_BYTES = 4 << 20
MAX_CURSOR_SIDE = 256


def _inside(path: Path, root: Path) -> Path | None:
    """``path`` resolved, if it's a regular file inside ``root``."""
    try:
        real = Path(os.path.realpath(path))
        if real.is_relative_to(os.path.realpath(root)) and real.is_file():
            return real
    except OSError:
        pass
    return None


def _icon_dirs(theme_dir: Path, size: int) -> list[str]:
    """The theme's icon folders, best match for ``size`` first."""
    parser = _read_index(theme_dir / "index.theme")
    if parser is None:
        return []
    names = parser.get("Icon Theme", "Directories", fallback="")
    names += "," + parser.get("Icon Theme", "ScaledDirectories", fallback="")
    ranked = []
    for name in dict.fromkeys(n.strip() for n in names.split(",") if n.strip()):
        try:
            nominal = int(parser.get(name, "Size", fallback="0"))
            scale = int(parser.get(name, "Scale", fallback="1"))
        except (ValueError, configparser.Error):
            continue
        kind = parser.get(name, "Type", fallback="Threshold").strip()
        if kind == "Scalable":
            distance = 0.5          # right after an exact size match
        else:
            distance = abs(nominal * scale - size)
        ranked.append((distance, name))
    ranked.sort()
    return [name for _distance, name in ranked]


def _inherited(theme_dir: Path) -> list[Path]:
    """Sibling themes in the same pack this one inherits from (dark
    variants often only hold what differs from the main variant)."""
    parser = _read_index(theme_dir / "index.theme")
    if parser is None:
        return []
    out = []
    for name in parser.get("Icon Theme", "Inherits", fallback="").split(","):
        name = name.strip()
        sibling = theme_dir.parent / name
        if name and name not in ("hicolor", "Adwaita") and name == Path(name).name \
                and sibling.is_dir() and sibling != theme_dir:
            out.append(sibling)
    return out


def sample_icons(theme_dir: Path, *, size: int = 48, limit: int = 6,
                 root: Path | None = None) -> list[Path]:
    """Up to ``limit`` common icons (SVG or PNG files) from an icon theme."""
    root = root or theme_dir.parent
    themes = [theme_dir]
    for sibling in _inherited(theme_dir):
        themes.append(sibling)
    dirs = [(t, _icon_dirs(t, size)) for t in themes]
    found: list[Path] = []
    for spellings in SAMPLE_ICONS:
        hit = None
        for theme, subdirs in dirs:
            for sub in subdirs:
                for name in spellings:
                    for ext in (".svg", ".png"):
                        candidate = _inside(theme / sub / (name + ext), root)
                        if candidate and 0 < candidate.stat().st_size <= MAX_ICON_BYTES:
                            hit = candidate
                            break
                    if hit:
                        break
                if hit:
                    break
            if hit:
                break
        if hit and hit not in found:
            found.append(hit)
            if len(found) >= limit:
                break
    return found


def sample_cursor_files(theme_dir: Path, *, limit: int = 5) -> list[Path]:
    cursors = theme_dir / "cursors"
    found: list[Path] = []
    for spellings in SAMPLE_CURSORS:
        for name in spellings:
            hit = _inside(cursors / name, theme_dir)
            if hit:
                if hit not in found:
                    found.append(hit)
                break
        if len(found) >= limit:
            break
    return found


_XCURSOR_IMAGE = 0xFFFD0002


def read_xcursor(path: Path, nominal: int = 32):
    """The image closest to ``nominal`` px from an Xcursor file.

    Returns (width, height, pixels) — pixels as premultiplied ARGB words
    in little-endian byte order (B, G, R, A in memory) — or None if the
    file isn't a readable cursor.  First frame only for animations.
    """
    try:
        with open(path, "rb") as fh:
            data = fh.read(MAX_CURSOR_BYTES + 1)
    except OSError:
        return None
    if len(data) > MAX_CURSOR_BYTES or len(data) < 16 or data[:4] != b"Xcur":
        return None
    header, _version, ntoc = struct.unpack_from("<III", data, 4)
    if header < 16 or ntoc > 1024 or header + ntoc * 12 > len(data):
        return None
    best = None
    for i in range(ntoc):
        kind, subtype, position = struct.unpack_from("<III", data, header + i * 12)
        if kind != _XCURSOR_IMAGE:
            continue
        rank = abs(subtype - nominal)
        if best is None or rank < best[0]:
            best = (rank, position)
    if best is None:
        return None
    position = best[1]
    if position + 36 > len(data):
        return None
    chunk_header, kind, _subtype, _version, width, height = struct.unpack_from(
        "<IIIIII", data, position)
    if kind != _XCURSOR_IMAGE or chunk_header < 36:
        return None
    if not (0 < width <= MAX_CURSOR_SIDE and 0 < height <= MAX_CURSOR_SIDE):
        return None
    start = position + chunk_header
    end = start + width * height * 4
    if end > len(data):
        return None
    return width, height, data[start:end]
