# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Brent Holden
"""Favorites, saved looks, and look sharing codes.

A *look* is a full appearance — icon, cursor, GTK 3, GTK 4 and Shell
theme — saved under a name.  It also remembers which gnome-look.org pack
(and file) each theme came from, so a look whose themes were removed, or
one shared from another computer, can download them again.

A sharing code is the look as compact JSON, compressed and base64url
encoded behind a ``looky1-`` prefix.  It only holds theme names and
public gnome-look.org IDs and file names; decoding treats it as untrusted.
"""

from __future__ import annotations

import base64
import dataclasses
import json
import os
import re
import zlib
from dataclasses import dataclass, field
from pathlib import Path

from . import core
from .core import InstallError

ROLES = core.ROLE_ORDER
ROLE_AREA = {"icons": "icons", "cursors": "icons",
             "gtk": "themes", "gtk4": "themes", "shell": "themes"}
CODE_PREFIX = "looky1-"
_MAX_CODE_CHARS = 16_000
_MAX_JSON_BYTES = 64_000
# Built into GTK / GNOME: always "available", never downloaded.
_BUILTIN = {"gtk": {"Adwaita", "Adwaita-dark", "HighContrast", "HighContrastInverse"},
            "icons": {"Adwaita", "hicolor"}, "cursors": {"Adwaita"}}


def _data_dir() -> Path:
    data_home = os.environ.get("XDG_DATA_HOME") or Path.home() / ".local" / "share"
    return Path(data_home) / "looky"


def _read_json(path: Path):
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None


def _write_json(path: Path, data) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(data, indent=1), encoding="utf-8")
    tmp.replace(path)


def _name_ok(name) -> bool:
    return isinstance(name, str) and len(name) <= 200 and (
        name == "" or core._plain_name(name))


# --------------------------------------------------------------- favorites

_SUMMARY_FIELDS = {f.name: f.type for f in dataclasses.fields(core.ProductSummary)}


def _favorites_path() -> Path:
    return _data_dir() / "favorites.json"


def _summary_from(data) -> core.ProductSummary | None:
    if not isinstance(data, dict) or not re.fullmatch(r"\d{1,12}", str(data.get("id", ""))):
        return None
    values = {}
    for name in _SUMMARY_FIELDS:
        value = data.get(name)
        if name in ("score", "downloads"):
            value = value if isinstance(value, int) else 0
        elif name == "previews":
            value = tuple(u for u in value or () if isinstance(u, str)
                          and u.startswith("https://"))[:5] if isinstance(value, list) else ()
        else:
            value = value if isinstance(value, str) else ""
        values[name] = value
    if values["preview"] and not values["preview"].startswith("https://"):
        values["preview"] = ""
    return core.ProductSummary(**values)


def load_favorites() -> list[core.ProductSummary]:
    """Saved packs, most recently starred first."""
    data = _read_json(_favorites_path())
    items = data.get("favorites") if isinstance(data, dict) else None
    out = []
    for entry in items if isinstance(items, list) else []:
        summary = _summary_from(entry)
        if summary is not None and all(s.id != summary.id for s in out):
            out.append(summary)
    return out


def favorite_ids() -> set[str]:
    return {s.id for s in load_favorites()}


def set_favorite(summary: core.ProductSummary, starred: bool) -> None:
    items = [s for s in load_favorites() if s.id != summary.id]
    if starred:
        items.insert(0, summary)
    _write_json(_favorites_path(), {
        "version": 1,
        "favorites": [dict(dataclasses.asdict(s), previews=list(s.previews)) for s in items],
    })


# ------------------------------------------------------------------- looks


@dataclass(frozen=True)
class Look:
    name: str
    roles: dict = field(default_factory=dict)      # role -> theme name ("" = default)
    # "icons/Name" or "themes/Name" -> {"product": id, "product_name": …, "file": …}
    sources: dict = field(default_factory=dict)

    def summary(self) -> str:
        labels = {"icons": "Icons", "cursors": "Cursor", "gtk": "GTK 3",
                  "gtk4": "GTK 4", "shell": "Shell"}
        parts = [f"{labels[r]}: {self.roles[r] or 'default'}" for r in ROLES
                 if r in self.roles and (self.roles[r] or r != "gtk4")]
        return " · ".join(parts)

    def theme_keys(self) -> dict[str, str]:
        """{role: record key} for the roles that name a theme."""
        return {r: f"{ROLE_AREA[r]}/{n}" for r, n in self.roles.items() if n}


def look_from_appearance(name: str, appearance: core.Appearance,
                         records: dict[str, dict] | None = None) -> Look:
    records = core.load_records() if records is None else records
    roles = {"icons": appearance.icons, "cursors": appearance.cursors,
             "gtk": appearance.gtk, "gtk4": appearance.gtk4}
    if appearance.shell_status == "active":
        roles["shell"] = appearance.shell
    sources = {}
    for key in {f"{ROLE_AREA[r]}/{n}" for r, n in roles.items() if n}:
        record = records.get(key) or {}
        if record.get("product_id"):
            source = {"product": record["product_id"],
                      "product_name": record.get("product_name", "")}
            if record.get("file"):
                source["file"] = record["file"]
            sources[key] = source
    return Look(name=name.strip() or "My Look", roles=roles, sources=sources)


def _clean_source(value) -> dict | None:
    if not isinstance(value, dict):
        return None
    product = str(value.get("product", ""))
    if not re.fullmatch(r"\d{1,12}", product):
        return None
    out = {"product": product}
    for key in ("product_name", "file"):
        text = value.get(key)
        if isinstance(text, str) and text and len(text) <= 300 and "\n" not in text:
            out[key] = text
    return out


def _look_from(data) -> Look | None:
    if not isinstance(data, dict):
        return None
    name = data.get("name")
    if not isinstance(name, str) or not name.strip() or len(name) > 100:
        return None
    roles_in = data.get("roles")
    if not isinstance(roles_in, dict):
        return None
    roles = {r: roles_in[r] for r in ROLES if r in roles_in and _name_ok(roles_in[r])}
    if not roles:
        return None
    sources = {}
    sources_in = data.get("sources")
    for key, value in (sources_in.items() if isinstance(sources_in, dict) else ()):
        source = _clean_source(value)
        if source and core._valid_key(key):
            sources[key] = source
    return Look(name=name.strip(), roles=roles, sources=sources)


def _looks_path() -> Path:
    return _data_dir() / "looks.json"


def load_looks() -> list[Look]:
    data = _read_json(_looks_path())
    items = data.get("looks") if isinstance(data, dict) else None
    looks: list[Look] = []
    for entry in items if isinstance(items, list) else []:
        look = _look_from(entry)
        if look is not None and all(x.name != look.name for x in looks):
            looks.append(look)
    return looks


def _save_looks(looks: list[Look]) -> None:
    _write_json(_looks_path(), {"version": 1, "looks": [
        {"name": x.name, "roles": x.roles, "sources": x.sources} for x in looks]})


def save_look(look: Look) -> None:
    """Add a look, replacing one with the same name."""
    looks = [x for x in load_looks() if x.name != look.name]
    looks.append(look)
    _save_looks(looks)


def delete_look(name: str) -> None:
    _save_looks([x for x in load_looks() if x.name != name])


def unique_look_name(base: str) -> str:
    names = {x.name for x in load_looks()}
    if base not in names:
        return base
    n = 2
    while f"{base} {n}" in names:
        n += 1
    return f"{base} {n}"


# ---------------------------------------------------------- sharing codes


def encode_look(look: Look) -> str:
    payload = {"v": 1, "name": look.name, "roles": look.roles}
    used = set(look.theme_keys().values())
    sources = {k: v for k, v in look.sources.items() if k in used}
    if sources:
        payload["sources"] = sources
    raw = json.dumps(payload, separators=(",", ":"), ensure_ascii=False).encode()
    packed = base64.urlsafe_b64encode(zlib.compress(raw, 9)).decode().rstrip("=")
    return CODE_PREFIX + packed


def decode_look(code: str) -> Look:
    """Read a sharing code.  Raises InstallError if it isn't a valid one."""
    text = "".join((code or "").split())
    bad = InstallError("That isn't a Looky sharing code (they start with “looky1-”).")
    if not text.lower().startswith(CODE_PREFIX) or len(text) > _MAX_CODE_CHARS:
        raise bad
    body = text[len(CODE_PREFIX):]
    if not re.fullmatch(r"[A-Za-z0-9_-]+", body):
        raise bad
    try:
        packed = base64.urlsafe_b64decode(body + "=" * (-len(body) % 4))
        inflater = zlib.decompressobj()
        raw = inflater.decompress(packed, _MAX_JSON_BYTES)
        if inflater.unconsumed_tail:
            raise bad
        data = json.loads(raw)
    except (ValueError, zlib.error) as exc:
        raise InstallError("That sharing code is damaged or incomplete.") from exc
    if not isinstance(data, dict) or data.get("v") != 1:
        raise InstallError("That sharing code is from a newer Looky — update to use it.")
    look = _look_from(data)
    if look is None:
        raise InstallError("That sharing code has no themes in it.")
    return look


# ----------------------------------------------- what a look needs, and applying


def _search_dirs(area: str) -> list[Path]:
    home = Path.home()
    if area == "icons":
        dirs = [core.icons_dir(), home / ".icons", Path("/usr/share/icons"),
                Path("/usr/local/share/icons"), Path("/run/host/share/icons"),
                Path("/run/host/user-share/icons")]
    else:
        dirs = [core.themes_dir(), core.legacy_themes_dir(), Path("/usr/share/themes"),
                Path("/usr/local/share/themes"), Path("/run/host/share/themes")]
    return dirs


def theme_available(role: str, name: str) -> bool:
    """Whether a theme for this role can be found on this computer."""
    if not name or name in _BUILTIN.get(role, ()):
        return True
    if role == "gtk4":   # its files get copied, so it must be one of the user's
        return any(t.dir_name == name and core.theme_has_gtk4(t.path)
                   for t in core.list_installed())
    for base in _search_dirs(ROLE_AREA[role]):
        path = base / name
        try:
            if role == "icons" and (path / "index.theme").is_file():
                return True
            if role == "cursors" and (path / "cursors").is_dir():
                return True
            if role == "gtk" and any((path / v / "gtk.css").is_file()
                                     for v in ("gtk-3.0", "gtk-4.0")):
                return True
            if role == "shell" and (path / "gnome-shell" / "gnome-shell.css").is_file():
                return True
        except OSError:
            continue
    return False


@dataclass
class LookNeeds:
    """What applying a look needs first."""

    # (product id, product name, file name or "", [theme folder names]) per pack
    downloads: list = field(default_factory=list)
    # themes that aren't here and that we don't know where to get
    unknown: list = field(default_factory=list)

    @property
    def theme_count(self) -> int:
        return sum(len(d[3]) for d in self.downloads)


def look_needs(look: Look) -> LookNeeds:
    needs = LookNeeds()
    packs: dict[tuple[str, str], list] = {}
    seen: set[str] = set()
    for role, key in look.theme_keys().items():
        name = look.roles[role]
        if theme_available(role, name) or key in seen:
            continue
        seen.add(key)
        source = look.sources.get(key)
        if not source:
            needs.unknown.append(name)
            continue
        pack = packs.setdefault((source["product"], source.get("file", "")),
                                [source.get("product_name", ""), []])
        pack[1].append(name)
    for (product, file_name), (product_name, names) in packs.items():
        needs.downloads.append((product, product_name, file_name, sorted(names)))
    return needs


def applicable_roles(look: Look) -> dict[str, str]:
    """The look's roles, minus themes that still aren't available (a GTK 4
    theme must be installed to be copied; others are set by name anyway,
    in case they're installed somewhere Looky can't see, e.g. system-wide
    from inside the Flatpak)."""
    roles = dict(look.roles)
    if roles.get("gtk4") and not theme_available("gtk4", roles["gtk4"]):
        roles.pop("gtk4")
    if roles.get("shell") is not None and core.user_theme_status() != "active":
        roles.pop("shell")
    return roles


# ------------------------------------------- installing named themes from a pack


def _tokens(text: str) -> set[str]:
    return {t for t in re.split(r"[^a-z0-9]+", text.lower()) if len(t) > 1}


def _rank_files(files: list[core.RemoteFile], file_name: str,
                wanted: list[str]) -> list[core.RemoteFile]:
    archives = [f for f in files if f.name.lower().endswith(core.ARCHIVE_EXTENSIONS)] or files
    want = set().union(*(_tokens(w) for w in wanted)) if wanted else set()

    def score(f: core.RemoteFile):
        return (f.name != file_name, -len(_tokens(f.name) & want), f.size_bytes or 0)

    return sorted(archives, key=score)


def install_named_themes(product_id: str, file_name: str, wanted: list[str], *,
                         progress=None, cancel=None, max_files: int = 3):
    """Download a pack and install just the named theme folders from it.

    Tries the recorded file first, then the pack's other files that look
    most like the wanted names (up to ``max_files`` downloads).  Returns
    (installed InstalledTheme list, names still missing).
    """
    product = core.fetch_product(product_id)
    remaining = {w.lower(): w for w in wanted}
    installed: list[core.InstalledTheme] = []
    if not product.files:
        return installed, list(remaining.values())
    import shutil

    for rfile in _rank_files(product.files, file_name, wanted)[:max_files]:
        if not remaining:
            break
        staging = core.new_staging_dir()
        try:
            download = staging / "download"
            extracted = staging / "extracted"
            download.mkdir()
            extracted.mkdir()
            archive = core.download_file(rfile.url, download, progress=progress, cancel=cancel)
            core.extract_archive(archive, extracted, cancel=cancel)
            found = [t for t in core.find_themes(extracted) if t.install_name.lower() in remaining]
            done = []
            for theme in found:
                root = core.target_dir(theme)
                core.install_theme(theme, root, cancel=cancel)
                done.append(core.InstalledTheme(theme.install_name, theme.display_name,
                                                theme.kinds, root, theme.target))
                remaining.pop(theme.install_name.lower(), None)
            if done:
                core.record_installed([t.key for t in done], product.id, product.name,
                                      file_name=rfile.name, md5=rfile.md5,
                                      changed=product.changed)
                installed += done
        finally:
            shutil.rmtree(staging, ignore_errors=True)
    return installed, list(remaining.values())
