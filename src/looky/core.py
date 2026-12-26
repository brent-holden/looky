# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Brent Holden
"""Core logic for the icon pack installer.

GUI-free so it can be tested headlessly.  Downloads and archives are
treated as untrusted data:

* archives are extracted with tarfile's ``data`` filter, which blocks
  absolute paths, ``..`` traversal, device files and links that escape
  the extraction directory;
* zip members are extracted via :mod:`zipfile`, which sanitises member
  names and never creates symlinks;
* downloads and decompressed sizes are capped;
* nothing from an archive is ever executed, and executable bits are
  stripped when a theme is installed into the icons directory.
"""

from __future__ import annotations

import configparser
import glob
import hashlib
import json
import dataclasses
import http.client
import lzma
import zlib
import os
import re
import secrets
import shutil
import subprocess
import tarfile
import tempfile
import time
import urllib.error
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET
import zipfile
from dataclasses import dataclass
from html.parser import HTMLParser
from pathlib import Path

from . import __version__

__all__ = [
    "Appearance",
    "CancellationToken",
    "Cancelled",
    "FoundTheme",
    "IconTheme",
    "InstallError",
    "InstallSource",
    "InstalledTheme",
    "KIND_LABELS",
    "KIND_ORDER",
    "PAGE_SIZE",
    "PRODUCT_CATEGORIES",
    "PROTECTED_THEMES",
    "Product",
    "ProductSummary",
    "RemoteFile",
    "Removal",
    "SORT_MODES",
    "ThemeFamily",
    "USER_THEME_URL",
    "USER_THEME_UUID",
    "ROLE_ORDER",
    "EXTRA_ROLES",
    "apply_gtk4",
    "apply_roles",
    "appearance_mismatches",
    "check_updates",
    "cached_image",
    "classify_url",
    "cleanup_previews",
    "cleanup_staging",
    "current_appearance",
    "current_cursor_theme",
    "current_icon_theme",
    "current_shell_theme",
    "download_file",
    "enable_user_theme",
    "everywhere_roles",
    "extract_archive",
    "fetch_image",
    "fetch_product",
    "find_themes",
    "group_families",
    "gtk4_applied",
    "gtk4_broken",
    "gtk4_config_dir",
    "human_count",
    "human_size",
    "icons_dir",
    "in_flatpak",
    "install_theme",
    "installed_product_ids",
    "legacy_themes_dir",
    "link_themes",
    "list_installed",
    "list_products",
    "load_records",
    "looks_like_source",
    "managed_roots",
    "new_staging_dir",
    "path_for_key",
    "preview_url_at",
    "purge_removal",
    "purge_stale_removals",
    "record_for_product",
    "record_installed",
    "reset_appearance",
    "restore_removal",
    "revert_gtk4",
    "scheme_for",
    "set_color_scheme",
    "set_cursor_theme",
    "set_gtk_theme",
    "set_icon_theme",
    "set_shell_theme",
    "stage_removal",
    "strip_html",
    "summary_of",
    "target_dir",
    "theme_display_name",
    "theme_has_gtk4",
    "theme_kinds",
    "themes_dir",
    "themes_for_product",
    "unlink_themes",
    "update_available",
    "user_theme_status",
]

USER_AGENT = f"Looky/{__version__} (+GNOME desktop)"

# The OCS content API is served without the anti-bot wall that protects
# the regular website, and hands out short-lived signed download links.
LIST_API = "https://api.pling.com/ocs/v1/content/data"
OCS_API = LIST_API + "/{}"

PRODUCT_SITE_SUFFIXES = ("gnome-look.org", "pling.com", "opendesktop.org")
ARCHIVE_EXTENSIONS = (".zip", ".tar", ".tar.gz", ".tgz", ".tar.xz", ".txz", ".tar.bz2",
                      ".7z", ".rar")

# (category id, label) — the icon sections of the pling catalogue.
PRODUCT_CATEGORIES = (
    ("132", "Icon Themes"),
    ("107", "Cursor Themes"),
    ("135", "GTK Themes"),
    ("134", "Shell Themes"),
)
# What a theme folder can be.  One folder may be several (Orchis: gtk+shell).
KIND_LABELS = {"icons": "Icons", "cursors": "Cursors", "gtk": "GTK", "shell": "Shell",
               "grub": "Boot menu (GRUB)", "plymouth": "Boot splash (Plymouth)",
               "gdm": "Login screen (GDM)"}
KIND_ORDER = ("icons", "cursors", "gtk", "shell", "grub", "plymouth", "gdm")
# (OCS sortmode, label) — the API silently falls back to "new" for
# anything else, so only these three actually work.
SORT_MODES = (
    ("high", "Top rated"),
    ("new", "Newest"),
    ("alpha", "Name"),
)
PAGE_SIZE = 40

MAX_DOWNLOAD_BYTES = 1 << 30        # 1 GiB
MAX_UNCOMPRESSED_BYTES = 2 << 30    # 2 GiB
MAX_IMAGE_BYTES = 10 << 20          # 10 MiB
_CHUNK = 1 << 16

_SKIP_DIRS = {".git", "__MACOSX", "node_modules"}


class InstallError(Exception):
    """An error with a message that is safe to show to the user."""


class Cancelled(Exception):
    """Raised inside workers when the user presses Cancel."""


class CancellationToken:
    def __init__(self) -> None:
        self.cancelled = False

    def cancel(self) -> None:
        self.cancelled = True

    def check(self) -> None:
        if self.cancelled:
            raise Cancelled()


@dataclass(frozen=True)
class RemoteFile:
    name: str
    url: str
    size_bytes: int | None
    md5: str = ""               # as published by gnome-look.org ("" if unknown)


@dataclass(frozen=True)
class ProductSummary:
    """A catalogue entry, as shown in the browse gallery."""

    id: str
    name: str
    author: str
    score: int              # 0–100 rating
    downloads: int
    summary: str
    changed: str            # ISO timestamp
    preview: str            # thumbnail URL ("" if the pack has none)
    previews: tuple[str, ...]  # full-size screenshot URLs


@dataclass(frozen=True)
class Product:
    id: str
    name: str
    files: list[RemoteFile]
    author: str = ""
    score: int = 0
    downloads: int = 0
    summary: str = ""
    description: str = ""       # HTML, as served by the API
    changed: str = ""
    previews: tuple[str, ...] = ()
    github: tuple[str, ...] = ()   # "owner/repo" of GitHub links among its files


@dataclass(frozen=True)
class InstallSource:
    """Where the pack being installed came from, for the install record."""

    product_id: str
    product_name: str
    changed: str = ""
    file_name: str = ""
    md5: str = ""


def summary_of(product: Product) -> ProductSummary:
    """A gallery entry for a product looked up by ID (to open its page)."""
    return ProductSummary(
        id=product.id, name=product.name, author=product.author,
        score=product.score, downloads=product.downloads,
        summary=product.summary, changed=product.changed,
        preview=product.previews[0] if product.previews else "",
        previews=product.previews,
    )


@dataclass(frozen=True)
class IconTheme:
    """A theme found in an extracted pack: icons, cursors, GTK and/or Shell."""

    source_dir: Path
    display_name: str
    install_name: str
    kinds: frozenset = frozenset({"icons"})

    @property
    def target(self) -> str:
        """Where it installs: "icons" or "themes" (the user's folders), or
        "grub", "plymouth" or "gdm" (system-wide, needs root)."""
        for kind in ("grub", "plymouth", "gdm"):
            if kind in self.kinds:
                return kind
        return "themes" if self.kinds & {"gtk", "shell"} else "icons"

    @property
    def system_only(self) -> bool:
        return self.target in ("grub", "plymouth", "gdm")

    @property
    def key(self) -> str:
        return f"{self.target}/{self.install_name}"


FoundTheme = IconTheme


# ---------------------------------------------------------------------------
# locations


def in_flatpak() -> bool:
    return os.path.exists("/.flatpak-info")


def _host_data_home() -> Path:
    if in_flatpak():
        # Inside the sandbox XDG_DATA_HOME is ~/.var/app/<id>/data, which
        # the host never scans.  Use the host's data dir instead — the
        # manifest grants xdg-data/icons and xdg-data/themes.  Flatpak
        # only sets HOST_XDG_DATA_HOME when the host overrides the default.
        return Path(os.environ.get("HOST_XDG_DATA_HOME") or Path.home() / ".local" / "share")
    return Path(os.environ.get("XDG_DATA_HOME") or Path.home() / ".local" / "share")


def _host_config_home() -> Path:
    if in_flatpak():
        return Path(os.environ.get("HOST_XDG_CONFIG_HOME") or Path.home() / ".config")
    return Path(os.environ.get("XDG_CONFIG_HOME") or Path.home() / ".config")


def icons_dir() -> Path:
    """Icon and cursor themes, where GNOME Tweaks (on the host) finds them."""
    return _host_data_home() / "icons"


def themes_dir() -> Path:
    """GTK and GNOME Shell themes."""
    return _host_data_home() / "themes"


def legacy_themes_dir() -> Path:
    """~/.themes — older location, still read by GTK and User Themes."""
    return Path.home() / ".themes"


def target_dir(theme: IconTheme) -> Path:
    return themes_dir() if theme.target == "themes" else icons_dir()


def _cache_home() -> Path:
    return Path(os.environ.get("XDG_CACHE_HOME") or Path.home() / ".cache")


def new_staging_dir() -> Path:
    """A fresh, empty directory of our own for one archive."""
    root = _cache_home() / "looky"
    root.mkdir(parents=True, exist_ok=True)
    return Path(tempfile.mkdtemp(prefix="pack-", dir=root))


def cleanup_staging(max_age_days: float = 3.0) -> None:
    root = _cache_home() / "looky"
    if not root.is_dir():
        return
    cutoff = time.time() - max_age_days * 86400
    for entry in root.iterdir():
        if not entry.name.startswith("pack-"):
            continue
        try:
            if entry.stat().st_mtime < cutoff:
                shutil.rmtree(entry, ignore_errors=True)
        except FileNotFoundError:
            continue


def cleanup_previews(max_age_days: float = 30.0) -> None:
    root = _cache_home() / "looky" / "previews"
    if not root.is_dir():
        return
    cutoff = time.time() - max_age_days * 86400
    for entry in root.iterdir():
        try:
            if entry.stat().st_mtime < cutoff:
                entry.unlink()
        except OSError:
            continue


def human_size(n: int | None) -> str:
    if not n:
        return ""
    for unit in ("B", "kB", "MB", "GB"):
        if n < 1000 or unit == "GB":
            return f"{n:.0f} B" if unit == "B" else f"{n:.1f} {unit}"
        n /= 1000
    return f"{n:.1f} GB"


def human_count(n: int | None) -> str:
    if not n:
        return "0"
    if n >= 1_000_000:
        return f"{n / 1_000_000:.1f}M"
    if n >= 1_000:
        return f"{n / 1_000:.1f}k"
    return str(n)


# ---------------------------------------------------------------------------
# links


def _host_of(url: str) -> str:
    return (urllib.parse.urlsplit(url).hostname or "").lower()


def classify_url(url: str) -> tuple[str, ...]:
    """Decide what a pasted link is.

    Returns ``("product", product_id)`` for a gnome-look.org / pling.com
    product page, ``("github", "owner/repo")`` for a GitHub project, or
    ``("direct", url)`` for a direct archive link.
    Raises :class:`InstallError` for anything else.
    """
    url = url.strip()
    if not re.match(r"^https?://", url, re.IGNORECASE):
        raise InstallError("That doesn't look like a web link.")
    host = _host_of(url)
    path = urllib.parse.urlsplit(url).path
    # Signed file links live on *.pling.com too, so check them before
    # treating every pling.com host as a product page.
    if _pling_download_host(url) and path.startswith("/api/files/"):
        return ("direct", url)
    if any(host == s or host.endswith("." + s) for s in PRODUCT_SITE_SUFFIXES):
        m = re.search(r"/p/(\d+)", path)
        if m:
            return ("product", m.group(1))
        raise InstallError(
            "Couldn't find a pack ID in that link.\n"
            "Paste the page of one theme pack, e.g. https://www.gnome-look.org/p/1166289"
        )
    if host == "pling.com" or host.endswith(".pling.com"):
        return ("direct", url)
    if any(path.lower().endswith(ext) for ext in ARCHIVE_EXTENSIONS):
        return ("direct", url)
    from .github import parse_repo
    repo = parse_repo(url)
    if repo:
        return ("github", repo)
    raise InstallError(
        "Unsupported link.\nPaste a gnome-look.org pack page, a GitHub project, or a "
        "direct link to a .tar.gz / .tar.xz / .zip file."
    )


def _pling_download_host(url: str) -> bool:
    host = _host_of(url)
    return host == "pling.com" or host.endswith(".pling.com")


# ---------------------------------------------------------------------------
# product lookup and browsing


def _ocs_get(url: str) -> ET.Element:
    req = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
    try:
        with urllib.request.urlopen(req, timeout=30) as resp:
            body = resp.read()
    except urllib.error.HTTPError as exc:
        if exc.code == 404:
            raise InstallError("gnome-look.org has no product with that ID.") from exc
        raise InstallError(f"gnome-look.org API error: HTTP {exc.code}") from exc
    except urllib.error.URLError as exc:
        raise InstallError(f"Couldn't reach gnome-look.org: {exc.reason}") from exc
    except (OSError, http.client.HTTPException) as exc:
        # urllib leaves a read timeout or a dropped connection unwrapped
        raise InstallError(f"Couldn't reach gnome-look.org: {exc or type(exc).__name__}") from exc
    try:
        return ET.fromstring(body)
    except ET.ParseError as exc:
        raise InstallError("gnome-look.org returned an unreadable response.") from exc


def _to_int(text: str | None) -> int:
    try:
        return int((text or "").strip())
    except ValueError:
        return 0


def _preview_urls(content: ET.Element, prefix: str) -> tuple[str, ...]:
    urls = []
    for index in range(1, 6):
        url = (content.findtext(f"{prefix}{index}") or "").strip()
        if url.startswith("https://"):
            urls.append(url)
    return tuple(urls)


def list_products(
    category: str = "386",
    sort: str = "high",
    page: int = 0,
    pagesize: int = PAGE_SIZE,
    search: str | None = None,
) -> list[ProductSummary]:
    """List products in a category, one page at a time."""
    params = {"categories": category, "sortmode": sort,
              "page": page, "pagesize": pagesize}
    if search:
        params["search"] = search
    url = LIST_API + "?" + urllib.parse.urlencode(params)
    root = _ocs_get(url)
    items: list[ProductSummary] = []
    for content in root.findall("./data/content"):
        previews = _preview_urls(content, "previewpic")
        small = _preview_urls(content, "smallpreviewpic")
        summary = (content.findtext("summary") or "").strip()
        items.append(
            ProductSummary(
                id=(content.findtext("id") or "").strip(),
                name=(content.findtext("name") or "").strip() or "Unnamed",
                author=(content.findtext("personid") or "").strip(),
                score=_to_int(content.findtext("score")),
                downloads=_to_int(content.findtext("downloads")),
                summary=summary,
                changed=(content.findtext("changed") or "").strip(),
                preview=(small[0] if small else (previews[0] if previews else "")),
                previews=previews,
            )
        )
    return [item for item in items if item.id]


def fetch_product(product_id: str) -> Product:
    """Look up a product on the pling/gnome-look OCS API and list its files."""
    root = _ocs_get(OCS_API.format(product_id))
    content = root.find("./data/content")
    if content is None:
        raise InstallError("gnome-look.org returned no data for that product.")

    name = (content.findtext("name") or "").strip() or f"Product {product_id}"
    files: list[RemoteFile] = []
    github: list[str] = []
    index = 1
    while True:
        file_name = content.findtext(f"downloadname{index}")
        if file_name is None:
            break
        link = (content.findtext(f"downloadlink{index}") or "").strip()
        way = (content.findtext(f"downloadway{index}") or "").strip()
        size_kb = (content.findtext(f"downloadsize{index}") or "").strip()
        # downloadway 1 == hosted file with a direct link; other values
        # point at external websites we can't download from.
        if way == "1" and link.startswith("https://") and _pling_download_host(link):
            size = int(size_kb) * 1000 if size_kb.isdigit() else None
            md5 = (content.findtext(f"downloadmd5sum{index}") or "").strip().lower()
            files.append(
                RemoteFile(
                    name=file_name.strip() or f"File {index}",
                    url=link,
                    size_bytes=size,
                    md5=md5 if re.fullmatch(r"[0-9a-f]{32}", md5) else "",
                )
            )
        else:
            from .github import parse_repo   # an author's GitHub page
            repo = parse_repo(link)
            if repo and repo not in github:
                github.append(repo)
        index += 1

    return Product(
        id=product_id,
        name=name,
        files=files,
        author=(content.findtext("personid") or "").strip(),
        score=_to_int(content.findtext("score")),
        downloads=_to_int(content.findtext("downloads")),
        summary=(content.findtext("summary") or "").strip(),
        description=(content.findtext("description") or "").strip(),
        changed=(content.findtext("changed") or "").strip(),
        previews=_preview_urls(content, "previewpic"),
        github=tuple(github),
    )


class _TextExtractor(HTMLParser):
    """Collects the text content of an HTML fragment."""

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.parts: list[str] = []

    def handle_starttag(self, tag, attrs):
        if tag in ("br", "p", "li", "tr"):
            self.parts.append("\n")

    def handle_data(self, data):
        self.parts.append(data)


def strip_html(text: str) -> str:
    if not text:
        return ""
    parser = _TextExtractor()
    try:
        parser.feed(text)
        parser.close()
    except Exception:
        return re.sub(r"<[^>]+>", "", text)
    return re.sub(r"\n{3,}", "\n\n", "".join(parser.parts)).strip()


# ---------------------------------------------------------------------------
# preview images


_CDN_SIZE_RE = re.compile(r"/cache/\d+x\d+(-\d+)?/")


def preview_url_at(url: str, width: int, height: int) -> str:
    """Ask the pling image CDN for a copy that fits within width×height.

    The API hands out ``/cache/770x540-4/`` URLs; the CDN accepts any
    box there and returns an aspect-preserving resize.
    """
    if not _CDN_SIZE_RE.search(url):
        return url
    return _CDN_SIZE_RE.sub(f"/cache/{width}x{height}-4/", url, count=1)


def fetch_image(url: str, *, max_bytes: int = MAX_IMAGE_BYTES) -> bytes:
    """Download an image, but only from the pling image hosts."""
    if not _pling_download_host(url):
        raise InstallError("Refusing to fetch an image from an unexpected host.")
    req = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
    try:
        with urllib.request.urlopen(req, timeout=30) as resp:
            data = resp.read(max_bytes + 1)
    except urllib.error.URLError as exc:
        raise InstallError(f"Couldn't load preview image: {exc.reason}") from exc
    except (OSError, http.client.HTTPException) as exc:
        raise InstallError(f"Couldn't load preview image: {exc or type(exc).__name__}") from exc
    if len(data) > max_bytes:
        raise InstallError("Preview image suspiciously large — skipped.")
    return data


def cached_image(url: str) -> bytes:
    """Image bytes from the disk cache, downloading them if needed."""
    cache_dir = _cache_home() / "looky" / "previews"
    cache_dir.mkdir(parents=True, exist_ok=True)
    key = hashlib.sha256(url.encode()).hexdigest()[:24]
    suffix = Path(urllib.parse.urlsplit(url).path).suffix
    if not re.fullmatch(r"\.[A-Za-z0-9]{1,5}", suffix):
        suffix = ".img"
    cache_file = cache_dir / (key + suffix)
    try:
        if cache_file.is_file() and cache_file.stat().st_size > 0:
            return cache_file.read_bytes()
    except OSError:
        pass
    data = fetch_image(url)
    tmp = cache_file.with_suffix(suffix + ".tmp")
    tmp.write_bytes(data)
    tmp.replace(cache_file)
    return data


# ---------------------------------------------------------------------------
# download


def _sanitize_filename(name: str) -> str:
    name = re.sub(r"[^A-Za-z0-9._+-]+", "_", name).strip("._")
    return (name[:120] or "icon-pack")


def download_file(
    url: str,
    dest_dir: Path,
    *,
    progress=None,
    cancel: CancellationToken | None = None,
    max_bytes: int = MAX_DOWNLOAD_BYTES,
) -> Path:
    """Stream ``url`` into ``dest_dir``; returns the archive path."""
    filename = _sanitize_filename(
        urllib.parse.unquote(Path(urllib.parse.urlsplit(url).path).name)
    )
    dest = dest_dir / filename
    req = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
    try:
        with urllib.request.urlopen(req, timeout=60) as resp:
            if resp.status != 200:
                raise InstallError(f"Download failed: HTTP {resp.status}")
            total: int | None = None
            length = resp.headers.get("Content-Length")
            if length and length.isdigit():
                total = int(length)
                if total > max_bytes:
                    raise InstallError(
                        f"That file is {human_size(total)} — too large to install."
                    )
            done = 0
            with open(dest, "wb") as out:
                while chunk := resp.read(_CHUNK):
                    if cancel:
                        cancel.check()
                    done += len(chunk)
                    if done > max_bytes:
                        raise InstallError(
                            "The download grew past the size limit — stopped."
                        )
                    out.write(chunk)
                    if progress:
                        progress(done, total)
    except urllib.error.HTTPError as exc:
        if exc.code in (401, 403):
            raise InstallError(
                "The server refused the download (HTTP "
                f"{exc.code}).\nIf you pasted a direct file link it has probably "
                "expired — paste the pack's gnome-look.org page instead."
            ) from exc
        raise InstallError(f"Download failed: HTTP {exc.code}") from exc
    except urllib.error.URLError as exc:
        raise InstallError(f"Download failed: {exc.reason}") from exc
    except (TimeoutError, ConnectionError, http.client.HTTPException) as exc:
        raise InstallError(f"The download was cut off ({exc or type(exc).__name__}). Try again.") from exc
    except OSError as exc:
        raise InstallError(f"Couldn't save the download: {exc}") from exc

    if total is not None and done < total:
        raise InstallError(
            f"The download was cut off ({human_size(done)} of {human_size(total)}). Try again."
        )
    if done == 0:
        raise InstallError(
            "The server sent an empty file — the download link may have expired."
        )
    return dest


# ---------------------------------------------------------------------------
# extraction


def _compressed_magic(archive: Path) -> bool:
    """Whether the file starts like a gzip, xz or bzip2 stream."""
    try:
        with open(archive, "rb") as fh:
            head = fh.read(6)
    except OSError:
        return False
    return head.startswith((b"\x1f\x8b", b"\xfd7zXZ", b"BZh"))


def extract_archive(
    archive: Path,
    dest_dir: Path,
    *,
    progress=None,
    cancel: CancellationToken | None = None,
) -> int:
    """Extract a tar.* or zip archive into the empty directory ``dest_dir``.

    Returns how many unsafe entries (absolute or escaping links/paths,
    device files) were left out.
    """
    try:
        with tarfile.open(archive, "r:*") as tf:
            members = tf.getmembers()
            _check_total_size(m.size for m in members if m.isreg())
            return _extract_tar(tf, members, dest_dir, progress, cancel)
    except tarfile.ReadError as exc:
        # A compressed file that won't open as a tar is damaged; anything
        # else may be a zip.
        if _compressed_magic(archive):
            raise InstallError("This archive is damaged (it may be an incomplete download).") from exc
    except tarfile.TarError as exc:
        raise InstallError(f"This archive is damaged or unsafe: {exc}") from exc
    except (EOFError, lzma.LZMAError, zlib.error, OSError) as exc:
        # a truncated or corrupt .gz/.xz/.bz2 stream
        raise InstallError("This archive is damaged (it may be an incomplete download).") from exc

    if not zipfile.is_zipfile(archive):
        if _libarchive_kind(archive):   # 7z / RAR
            return _extract_libarchive(archive, dest_dir, progress, cancel)
        try:
            with open(archive, "rb") as fh:
                head = fh.read(512).lstrip().lower()
        except OSError:
            head = b""
        if head.startswith((b"<!doctype html", b"<html")):
            raise InstallError(
                "That file is a web page, not a theme — the author uploaded a "
                "link to their website.\nPick another file from the list."
            )
        raise InstallError(
            "Not a supported archive (expected .tar.gz, .tar.xz, .zip or .7z)."
        )
    try:
        with zipfile.ZipFile(archive) as zf:
            members = zf.infolist()
            _check_total_size(m.file_size for m in members if not m.is_dir())
            _extract_zip(zf, members, dest_dir, progress, cancel)
    except zipfile.BadZipFile as exc:
        raise InstallError("This archive is damaged (bad zip).") from exc
    return 0   # zipfile sanitises names itself and never creates links


# --- 7z / RAR via libarchive ----------------------------------------------
#
# Python can't read 7z.  libarchive (in every GNOME system and runtime)
# can, so it's used through ctypes — no extra dependency.  libarchive is
# only asked to *parse*; Looky writes every file itself, applying the same
# rules as tarfile's "data" filter (see _extract_libarchive).

_SEVENZIP_MAGIC = b"7z\xbc\xaf\x27\x1c"
_RAR_MAGIC = b"Rar!\x1a\x07"
_AE_IFMT, _AE_IFREG, _AE_IFDIR, _AE_IFLNK = 0o170000, 0o100000, 0o040000, 0o120000
_ARCHIVE_EOF, _ARCHIVE_OK, _ARCHIVE_WARN = 1, 0, -20
_libarchive = None


def _load_libarchive():
    global _libarchive
    if _libarchive is not None:
        return _libarchive
    import ctypes
    import ctypes.util

    name = ctypes.util.find_library("archive") or "libarchive.so.13"
    try:
        la = ctypes.CDLL(name)
    except OSError as exc:
        raise InstallError("Opening 7z files needs libarchive, which wasn't found.") from exc
    vp, cp, i64 = ctypes.c_void_p, ctypes.c_char_p, ctypes.c_int64
    sigs = {
        "archive_read_new": (vp, []),
        "archive_read_support_format_7zip": (ctypes.c_int, [vp]),
        "archive_read_support_format_rar": (ctypes.c_int, [vp]),
        "archive_read_support_format_rar5": (ctypes.c_int, [vp]),
        "archive_read_open_filename": (ctypes.c_int, [vp, cp, ctypes.c_size_t]),
        "archive_read_next_header": (ctypes.c_int, [vp, ctypes.POINTER(vp)]),
        "archive_read_data": (ctypes.c_ssize_t, [vp, vp, ctypes.c_size_t]),
        "archive_read_free": (ctypes.c_int, [vp]),
        "archive_error_string": (cp, [vp]),
        "archive_filter_bytes": (i64, [vp, ctypes.c_int]),
        "archive_entry_pathname_utf8": (cp, [vp]),
        "archive_entry_pathname": (cp, [vp]),
        "archive_entry_filetype": (ctypes.c_uint, [vp]),
        "archive_entry_symlink_utf8": (cp, [vp]),
        "archive_entry_symlink": (cp, [vp]),
        "archive_entry_hardlink": (cp, [vp]),
        "archive_entry_is_data_encrypted": (ctypes.c_int, [vp]),
    }
    for func, (restype, argtypes) in sigs.items():
        f = getattr(la, func)
        f.restype, f.argtypes = restype, argtypes
    _libarchive = la
    return la


def _libarchive_kind(archive: Path) -> str | None:
    try:
        with open(archive, "rb") as fh:
            head = fh.read(8)
    except OSError:
        return None
    if head.startswith(_SEVENZIP_MAGIC):
        return "7z"
    if head.startswith(_RAR_MAGIC):
        return "rar"
    return None


def _decode(raw: bytes | None) -> str | None:
    return raw.decode("utf-8", "surrogateescape") if raw is not None else None


def _within(path: str, root: str) -> bool:
    return os.path.commonpath([path, root]) == root


def _extract_libarchive(archive: Path, dest_dir: Path, progress, cancel) -> int:
    """Extract 7z/RAR with the same rules as tarfile's "data" filter.

    Leading "/" is stripped; entries with ".." or that would land (or
    write through a link) outside ``dest_dir`` are skipped; links are only
    created when relative and pointing inside; hard links and device files
    are skipped; files are written fresh with mode 0644.  Returns the
    number of entries left out.
    """
    import ctypes

    la = _load_libarchive()
    a = la.archive_read_new()
    if not a:
        raise InstallError("Couldn't open the archive.")
    root = os.path.realpath(dest_dir)
    total_size = os.path.getsize(archive) or 1
    skipped = written = count = 0
    buf = ctypes.create_string_buffer(_CHUNK)

    def error(prefix: str) -> InstallError:
        msg = _decode(la.archive_error_string(a)) or "unknown error"
        if any(w in msg.lower() for w in ("encrypt", "password", "passphrase")):
            return InstallError("This archive is password-protected, so it "
                                "can't be installed.")
        return InstallError(f"{prefix}: {msg}")

    try:
        for fmt in ("7zip", "rar", "rar5"):
            getattr(la, f"archive_read_support_format_{fmt}")(a)
        if la.archive_read_open_filename(a, os.fsencode(archive), 1 << 16) != _ARCHIVE_OK:
            raise error("This archive is damaged or unsupported")
        entry = ctypes.c_void_p()
        while True:
            status = la.archive_read_next_header(a, ctypes.byref(entry))
            if status == _ARCHIVE_EOF:
                break
            if status not in (_ARCHIVE_OK, _ARCHIVE_WARN):
                raise error("This archive is damaged")
            count += 1
            if cancel and count % 64 == 0:
                cancel.check()
            if progress:
                progress(min(la.archive_filter_bytes(a, -1), total_size), total_size)
            if la.archive_entry_is_data_encrypted(entry):
                raise InstallError("This archive is password-protected, so it "
                                   "can't be installed.")

            name = _decode(la.archive_entry_pathname_utf8(entry)
                           or la.archive_entry_pathname(entry)) or ""
            parts = [p for p in name.replace("\\", "/").split("/") if p not in ("", ".")]
            ftype = la.archive_entry_filetype(entry) & _AE_IFMT
            if ftype == 0:
                # 7z files made on Windows (or by some tools) carry no Unix
                # file type; 7-Zip and bsdtar treat those as plain files
                # (folders are still marked, or end in "/").
                ftype = _AE_IFDIR if name.endswith(("/", "\\")) else _AE_IFREG
            if not parts or ".." in parts or la.archive_entry_hardlink(entry):
                skipped += 1
                continue
            target = os.path.join(root, *parts)
            parent = os.path.realpath(os.path.dirname(target))
            if not _within(parent, root) or os.path.islink(target):
                skipped += 1   # would land outside, or write through a link
                continue

            if ftype == _AE_IFDIR:
                os.makedirs(target, mode=0o755, exist_ok=True)
            elif ftype == _AE_IFREG:
                if os.path.isdir(target):
                    skipped += 1   # a folder already has this name
                    continue
                os.makedirs(parent, mode=0o755, exist_ok=True)
                fd = os.open(target, os.O_WRONLY | os.O_CREAT | os.O_TRUNC
                             | os.O_NOFOLLOW, 0o644)
                with os.fdopen(fd, "wb") as out:
                    while True:
                        n = la.archive_read_data(a, buf, _CHUNK)
                        if n == 0:
                            break
                        if n < 0:
                            raise error("Couldn't read the archive")
                        written += n
                        if written > MAX_UNCOMPRESSED_BYTES:
                            raise InstallError(
                                f"The archive expands to more than "
                                f"{human_size(MAX_UNCOMPRESSED_BYTES)} — too large "
                                "to install.")
                        out.write(buf.raw[:n])
            elif ftype == _AE_IFLNK:
                link = _decode(la.archive_entry_symlink_utf8(entry)
                               or la.archive_entry_symlink(entry)) or ""
                resolved = os.path.realpath(os.path.join(os.path.dirname(target), link))
                if not link or os.path.isabs(link) or not _within(resolved, root):
                    skipped += 1
                    continue
                os.makedirs(parent, mode=0o755, exist_ok=True)
                if os.path.isdir(target):
                    skipped += 1   # a real folder already has this name
                    continue
                if os.path.exists(target):
                    os.unlink(target)   # duplicate entry: last one wins
                os.symlink(link, target)
            else:
                skipped += 1   # devices, FIFOs, sockets
    except OSError as exc:
        raise InstallError(f"Couldn't unpack the archive: {exc}") from exc
    finally:
        la.archive_read_free(a)
    if progress:
        progress(total_size, total_size)
    return skipped


def _check_total_size(sizes) -> None:
    total = sum(sizes)
    if total > MAX_UNCOMPRESSED_BYTES:
        raise InstallError(
            f"The archive expands to {human_size(total)} — too large to install."
        )


def _extract_tar(tf, members, dest_dir, progress, cancel) -> int:
    total = len(members)
    last_pct = [-1]

    def report(done: int) -> None:
        if progress:
            pct = int(done * 100 / total)
            if pct != last_pct[0]:
                last_pct[0] = pct
                progress(done, total)

    skipped = 0
    for n, member in enumerate(members, 1):
        if cancel and n % 64 == 0:
            cancel.check()
        # filter="data" blocks absolute paths, "..", device files and
        # links escaping dest_dir, and strips setuid/exec bits.  It checks
        # *before* writing anything, so a rejected entry is simply left
        # out — packs sometimes contain one stray link to the author's own
        # home folder, which shouldn't sink the whole install.
        try:
            tf.extract(member, dest_dir, filter="data")
        except tarfile.FilterError:
            skipped += 1
        report(n)
    return skipped


def _extract_zip(zf, members, dest_dir, progress, cancel) -> None:
    total = len(members)
    last_pct = [-1]

    def report(done: int) -> None:
        if progress:
            pct = int(done * 100 / total)
            if pct != last_pct[0]:
                last_pct[0] = pct
                progress(done, total)

    for n, member in enumerate(members, 1):
        if cancel and n % 64 == 0:
            cancel.check()
        # zipfile sanitises member names (no absolute paths, no "..")
        # and extracts symlinks as plain files.
        zf.extract(member, dest_dir)
        report(n)


# ---------------------------------------------------------------------------
# theme discovery and installation


def _read_index(path: Path) -> configparser.ConfigParser | None:
    parser = configparser.ConfigParser(strict=False, interpolation=None)
    try:
        parser.read_string(path.read_text(encoding="utf-8", errors="replace"))
    except (OSError, configparser.Error):
        return None
    return parser


def theme_kinds(directory: Path) -> frozenset:
    """What kind of theme a folder is, judged by what's inside it.

    ``index.theme`` alone says little: GTK and Shell themes have one too
    (``[Desktop Entry]``), so icon themes are recognised by an
    ``[Icon Theme]`` section that lists icon directories.
    """
    kinds = set()
    system = _system_kind(directory)
    if system:
        return frozenset({system})
    if any((directory / v / "gtk.css").is_file() for v in ("gtk-3.0", "gtk-4.0")):
        kinds.add("gtk")
    if (directory / "gnome-shell" / "gnome-shell.css").is_file():
        kinds.add("shell")
    if (directory / "cursors").is_dir():
        kinds.add("cursors")
    index = directory / "index.theme"
    if index.is_file():
        parser = _read_index(index)
        if parser is not None and parser.get(
            "Icon Theme", "Directories", fallback=""
        ).strip():
            kinds.add("icons")
    return frozenset(kinds)


_GRUB_MARKERS = ("+ boot_menu", "desktop-image", "title-text", "+boot_menu")


def _system_kind(directory: Path) -> str | None:
    """"grub", "plymouth" or "gdm" for boot/login themes, else None."""
    theme_txt = directory / "theme.txt"
    if theme_txt.is_file():
        try:
            head = theme_txt.read_text(encoding="utf-8", errors="replace")[:20000]
        except OSError:
            head = ""
        if any(m in head for m in _GRUB_MARKERS):
            return "grub"
    try:
        entries = list(os.scandir(directory))
    except OSError:
        return None
    for entry in entries:
        if not entry.is_file(follow_symlinks=False):
            continue
        if entry.name.endswith(".plymouth"):
            parser = _read_index(Path(entry.path))
            if parser is not None and parser.has_section("Plymouth Theme"):
                return "plymouth"
        if entry.name.endswith(".gresource"):
            try:
                with open(entry.path, "rb") as fh:
                    if fh.read(8) == b"GVariant":
                        return "gdm"
            except OSError:
                pass
    return None


def plymouth_name(directory: Path) -> str | None:
    """A boot splash must be installed under its .plymouth file's name."""
    for path in sorted(directory.glob("*.plymouth")):
        parser = _read_index(path)
        if parser is not None and parser.has_section("Plymouth Theme"):
            return path.stem
    return None


def theme_display_name(directory: Path) -> str:
    index = directory / "index.theme"
    if index.is_file():
        parser = _read_index(index)
        if parser is not None:
            for section in ("Icon Theme", "Desktop Entry", "X-GNOME-Metatheme"):
                name = parser.get(section, "Name", fallback="").strip()
                if name:
                    return name
    return directory.name


_SOURCE_MARKERS = ("install.sh", "build.sh", "meson.build", "Makefile", "parse-sass.sh")


def looks_like_source(root: Path) -> bool:
    """True if a pack is a theme's source code (needs a build script)."""
    for dirpath, dirnames, filenames in os.walk(root):
        if any(name in _SOURCE_MARKERS for name in filenames):
            return True
        if len(Path(dirpath).relative_to(root).parts) >= 2:
            dirnames.clear()   # markers live near the top of a source tree
    return False


def find_themes(root: Path, fallback_name: str | None = None) -> list[IconTheme]:
    """Find theme folders of any kind in an extracted pack.

    ``fallback_name`` names a theme whose files sit at the top of the
    archive (no folder of their own) and that has no ``index.theme`` name.
    """
    themes: list[IconTheme] = []
    stack: list[tuple[Path, int]] = [(root, 0)]
    while stack:
        directory, depth = stack.pop()
        kinds = theme_kinds(directory)
        if kinds:
            display = theme_display_name(directory)
            if "plymouth" in kinds and _safe_dir_name(plymouth_name(directory) or "") == \
                    (plymouth_name(directory) or ""):
                install = plymouth_name(directory)   # its files refer to that folder
                display = install if display == directory.name else display
            elif directory != root:
                install = directory.name
            elif display != directory.name:
                install = _safe_dir_name(display)
            else:
                # a theme at the archive's top level with no name of its
                # own: without the fallback the review page would show
                # the staging folder's random name
                display = fallback_name or display
                install = _safe_dir_name(display)
            themes.append(
                IconTheme(
                    source_dir=directory,
                    display_name=display,
                    install_name=install,
                    kinds=kinds,
                )
            )
            continue  # a theme's subfolders are its contents, not more themes
        if depth >= 8:
            continue
        try:
            entries = list(os.scandir(directory))
        except OSError:
            continue
        for entry in entries:
            if (
                entry.is_dir(follow_symlinks=False)
                and entry.name not in _SKIP_DIRS
                and not entry.name.startswith(".")
            ):
                stack.append((Path(entry.path), depth + 1))
    # Shared icon folders (hicolor holds apps' own icons): never installed
    # over, so not offered.
    themes = [t for t in themes if not (t.target == "icons" and t.install_name in PROTECTED_THEMES)]
    themes.sort(key=lambda t: (t.install_name.lower(), str(t.source_dir)))
    return _unique_install_names(themes)


def _unique_install_names(themes: list[IconTheme]) -> list[IconTheme]:
    """Two themes in one pack with the same folder name (light/Mytheme and
    dark/Mytheme) would install over each other: later ones get their
    parent folder's name added ("Mytheme-dark"), or a number."""
    taken: set[tuple[str, str]] = set()
    out = []
    for t in themes:
        name = t.install_name
        if (t.target, name.lower()) in taken:
            parent = _safe_dir_name(t.source_dir.parent.name)
            name = _safe_dir_name(f"{t.install_name}-{parent}")
            n = 2
            while (t.target, name.lower()) in taken:
                name = f"{t.install_name}-{n}"
                n += 1
            t = dataclasses.replace(t, install_name=name)
        taken.add((t.target, name.lower()))
        out.append(t)
    return out


def _safe_dir_name(name: str) -> str:
    name = re.sub(r"[^A-Za-z0-9._+-]+", "-", name).strip(".-")
    return name[:80] or "theme"


def install_theme(
    theme: IconTheme, dest_root: Path, *, cancel: CancellationToken | None = None
) -> Path:
    """Copy a theme into ``dest_root`` (replacing any previous copy)."""
    try:
        return _install_theme(theme, dest_root, cancel)
    except OSError as exc:
        raise InstallError(_write_error(dest_root, exc)) from exc


def _write_error(folder: Path, exc: OSError) -> str:
    """A readable message for a failed write into ``folder``."""
    import errno

    where = str(folder).replace(str(Path.home()), "~", 1)
    if exc.errno in (errno.EROFS, errno.EACCES, errno.EPERM):
        text = f"Looky isn't allowed to write to {where}."
        if in_flatpak():
            text += (" Its Flatpak permissions may have been changed (for example with"
                     " Flatseal or “flatpak override”); close and reopen Looky, and if"
                     " that doesn't help, reset its permissions.")
        return text
    if exc.errno == errno.ENOSPC:
        return f"There's no space left to install into {where}."
    return f"Couldn't install into {where}: {exc.strerror or exc}"


def _install_theme(
    theme: IconTheme, dest_root: Path, cancel: CancellationToken | None
) -> Path:
    if dest_root == icons_dir() and theme.install_name in PROTECTED_THEMES:
        raise InstallError(f"“{theme.install_name}” is a shared icon folder apps rely on; Looky won't replace it.")
    dest_root.mkdir(parents=True, exist_ok=True)
    target = dest_root / theme.install_name

    staging = Path(
        tempfile.mkdtemp(prefix=f".new-{theme.install_name}-", dir=dest_root)
    )
    staging.rmdir()  # copytree wants to create it itself
    try:
        # symlinks inside the pack were validated at extraction time
        # (relative, in-tree) so they are copied as-is.
        shutil.copytree(theme.source_dir, staging, symlinks=True)
        if cancel:
            cancel.check()
        _normalize_perms(staging)

        previous = None
        if target.exists():
            previous = Path(
                tempfile.mkdtemp(prefix=f".old-{theme.install_name}-", dir=dest_root)
            )
            previous.rmdir()
            target.rename(previous)
        try:
            staging.rename(target)
        except OSError:
            if previous is not None:
                previous.rename(target)  # put the old copy back
            raise
        if previous is not None:
            shutil.rmtree(previous, ignore_errors=True)
    finally:
        shutil.rmtree(staging, ignore_errors=True)
    return target


def _normalize_perms(root: Path) -> None:
    os.chmod(root, 0o755)
    for dirpath, dirnames, filenames in os.walk(root):
        for name in dirnames:
            path = os.path.join(dirpath, name)
            if not os.path.islink(path):
                os.chmod(path, 0o755)
        for name in filenames:
            path = os.path.join(dirpath, name)
            if not os.path.islink(path):
                os.chmod(path, 0o644)


# ---------------------------------------------------------------------------
# GNOME integration


def _gsettings_env() -> dict[str, str] | None:
    """Environment that makes ``gsettings`` use the *host's* settings.

    Inside the Flatpak, GSettings would otherwise use a private store in
    ~/.var/app.  Only this subprocess is pointed at the host's dconf, so
    the appearance keys it is called for are the only host settings the
    app can touch:

    * GIO_EXTRA_MODULES loads the dconf backend bundled in the Flatpak
      (the GNOME runtime doesn't ship one);
    * reads come straight from the host's ~/.config/dconf/user (granted
      read-only) — dconf always looks under $XDG_CONFIG_HOME/dconf;
    * writes go over D-Bus to the host's dconf service (ca.desrt.dconf).
    """
    if not in_flatpak():
        return None
    env = dict(os.environ)
    env.update(
        GSETTINGS_BACKEND="dconf",
        GIO_EXTRA_MODULES="/app/lib/gio/modules",
        XDG_CONFIG_HOME=str(_host_config_home()),
    )
    return env


_INTERFACE = "org.gnome.desktop.interface"
USER_THEME_UUID = "user-theme@gnome-shell-extensions.gcampax.github.com"
USER_THEME_URL = "https://extensions.gnome.org/extension/19/user-themes/"
_USER_THEME_SCHEMA = "org.gnome.shell.extensions.user-theme"
_INTERFACE_KEYS = {"icons": "icon-theme", "cursors": "cursor-theme", "gtk": "gtk-theme",
                   "scheme": "color-scheme"}
ROLE_ORDER = ("icons", "cursors", "gtk", "gtk4", "shell")
# Set by "Apply everywhere" (and undone with it), but not part of a saved
# look: the light/dark preference that libadwaita apps and portals follow.
EXTRA_ROLES = ("scheme",)


def _settings_writes_disabled() -> bool:
    # set by the test-suite so no test can ever change the real desktop
    return os.environ.get("LOOKY_NO_SETTINGS_WRITES") == "1"


def _user_theme_schemadir() -> str | None:
    """The User Themes extension's compiled schema on the host.

    Inside the Flatpak a copy of the schema is bundled (found by default).
    """
    if in_flatpak():
        return None
    data_home = os.environ.get("XDG_DATA_HOME") or str(Path.home() / ".local" / "share")
    for base in (Path(data_home), Path("/usr/share")):
        schemas = base / "gnome-shell" / "extensions" / USER_THEME_UUID / "schemas"
        if (schemas / "gschemas.compiled").is_file():
            return str(schemas)
    return None


def _gsettings(action: str, schema: str, key: str, *values: str,
               schemadir: str | None = None) -> subprocess.CompletedProcess:
    cmd = ["gsettings"]
    if schemadir:
        cmd += ["--schemadir", schemadir]
    cmd += [action, schema, key, *values]
    return subprocess.run(cmd, check=True, capture_output=True, text=True,
                          timeout=30, env=_gsettings_env())


def _gsettings_get(key: str, schema: str = _INTERFACE,
                   schemadir: str | None = None) -> str:
    try:
        out = _gsettings("get", schema, key, schemadir=schemadir).stdout.strip()
    except (OSError, subprocess.SubprocessError):
        return ""
    return out.strip("'\"")


def _gsettings_write(action: str, key: str, *values: str, schema: str = _INTERFACE,
                     schemadir: str | None = None) -> None:
    if _settings_writes_disabled():
        raise InstallError("Changing desktop settings is disabled (test mode).")
    try:
        _gsettings(action, schema, key, *values, schemadir=schemadir)
    except subprocess.CalledProcessError as exc:
        detail = (exc.stderr or "").strip() or str(exc)
        raise InstallError(f"Couldn't apply the theme: {detail}") from exc
    except (OSError, subprocess.SubprocessError) as exc:
        raise InstallError(f"Couldn't apply the theme: {exc}") from exc


def current_icon_theme() -> str:
    return _gsettings_get("icon-theme")


def current_cursor_theme() -> str:
    return _gsettings_get("cursor-theme")


def current_shell_theme() -> str:
    return _gsettings_get("name", _USER_THEME_SCHEMA, _user_theme_schemadir())


def set_icon_theme(name: str) -> None:
    _gsettings_write("set", "icon-theme", name)


def set_cursor_theme(name: str) -> None:
    _gsettings_write("set", "cursor-theme", name)


def set_gtk_theme(name: str) -> None:
    _gsettings_write("set", "gtk-theme", name)


def set_shell_theme(name: str) -> None:
    status = user_theme_status()
    if status == "missing":
        raise InstallError(
            "Shell themes need the “User Themes” GNOME extension.\n"
            "Install it, then try again."
        )
    if status in ("disabled", "error"):
        raise InstallError(
            "The “User Themes” extension is turned off or not working.\n"
            "Turn it on in the Installed tab, then try again."
        )
    _gsettings_write("set", "name", name, schema=_USER_THEME_SCHEMA,
                     schemadir=_user_theme_schemadir())


def reset_appearance(kind: str) -> None:
    """Back to the default for "icons", "cursors", "gtk", "shell" or "gtk4"."""
    if kind == "gtk4":
        revert_gtk4()
    elif kind == "shell":
        _gsettings_write("set", "name", "", schema=_USER_THEME_SCHEMA,
                         schemadir=_user_theme_schemadir())
    else:
        _gsettings_write("reset", _INTERFACE_KEYS[kind])


def set_color_scheme(value: str) -> None:
    _gsettings_write("set", "color-scheme", value)


_SETTERS = {"icons": set_icon_theme, "cursors": set_cursor_theme,
            "gtk": set_gtk_theme, "shell": set_shell_theme, "scheme": set_color_scheme}


def _current_role(role: str) -> str:
    if role == "gtk4":
        # styles GTK 4 can't load count as none, so applying again fixes them
        return "" if gtk4_broken() else gtk4_applied()
    if role == "shell":
        return current_shell_theme() if user_theme_status() != "missing" else ""
    return _gsettings_get(_INTERFACE_KEYS[role])


def _set_role(role: str, value: str) -> None:
    if not value:
        reset_appearance(role)
    elif role == "gtk4":
        theme = next((t for t in list_installed()
                      if t.dir_name == value and "gtk" in t.kinds and theme_has_gtk4(t.path)),
                     None)
        if theme is None:
            raise InstallError(f"“{value}” isn't installed, or has no styles for GTK 4 apps.")
        apply_gtk4(theme)
    else:
        _SETTERS[role](value)


def apply_roles(assignments: dict[str, str]) -> dict[str, str]:
    """Set several appearance roles ("icons", "cursors", "gtk", "gtk4",
    "shell") at once; "" means back to the default.

    All or nothing: if one fails, the ones already changed are put back.
    Returns what each role was before, for undo (pass it back in).
    """
    previous: dict[str, str] = {}
    try:
        for role in ROLE_ORDER + EXTRA_ROLES:
            if role not in assignments:
                continue
            before = _current_role(role)
            if before == assignments[role]:
                continue
            _set_role(role, assignments[role])
            previous[role] = before
    except InstallError:
        for role, value in reversed(list(previous.items())):
            try:
                _set_role(role, value)
            except InstallError:
                pass
        raise
    return previous


# --- one theme on every app --------------------------------------------------
#
# Why windows end up looking different even with "the same" theme:
#   * GTK 3 apps follow the gtk-theme setting — and so do Electron/Chromium
#     apps (Slack, VS Code, Capacities…), which draw their title bar with GTK 3.
#   * libadwaita (GTK 4) apps ignore it; only ~/.config/gtk-4.0 restyles them.
#   * Flatpak apps (Electron ones included) see neither unless the Flatpak
#     Apps switch shares ~/.local/share/themes and ~/.config/gtk-4.0.
#   * The light/dark preference decides which variant libadwaita apps and
#     portals use.
# Setting only one of these is what leaves, say, macOS traffic lights on
# Slack and round grey buttons on Files.

_DARK = re.compile(r"(?:^|[-_. ])dark(?:$|[-_. ])", re.IGNORECASE)
_LIGHT = re.compile(r"(?:^|[-_. ])light(?:$|[-_. ])", re.IGNORECASE)


def scheme_for(theme_name: str) -> str | None:
    """The color-scheme matching a theme's variant: "prefer-dark" for
    "…-Dark", "default" for "…-Light", None when the name doesn't say."""
    if _DARK.search(theme_name):
        return "prefer-dark"
    if _LIGHT.search(theme_name):
        return "default"
    return None


def everywhere_roles(theme: "InstalledTheme", shell_active: bool) -> dict[str, str]:
    """What applying a GTK theme "everywhere" sets, for :func:`apply_roles`.

    GTK 3 (and Electron) apps, GTK 4 apps — back to the default when the
    theme has no GTK 4 styles, rather than keeping another theme's — the
    Shell if the theme has one and User Themes is on, and the light/dark
    preference when the theme's name says which it is.
    """
    name = theme.dir_name
    if "gtk" not in theme.kinds:
        return {"shell": name} if "shell" in theme.kinds and shell_active else {}
    roles = {"gtk": name, "gtk4": name if theme_has_gtk4(theme.path) else ""}
    if "shell" in theme.kinds and shell_active:
        roles["shell"] = name
    scheme = scheme_for(name)
    if scheme:
        roles["scheme"] = scheme
    return roles


def appearance_mismatches(a: "Appearance", installed: list["InstalledTheme"],
                          flatpak_shared: bool | None) -> list[str]:
    """Reasons apps won't all look alike right now (empty if they will).

    ``flatpak_shared`` is whether the Flatpak Apps switch is on (None when
    Flatpak isn't in use).
    """
    problems = []
    gtk = "" if a.gtk in ("", "Adwaita") else a.gtk
    broken = gtk4_broken()
    if broken:
        problems.append("GTK 4 apps can't load the styles in ~/.config/gtk-4.0 "
                        "(they were copied in a form GTK 4 can't read)")
    theme = next((t for t in installed if t.dir_name == gtk and "gtk" in t.kinds), None)
    foreign = (not a.gtk4 and not broken
               and (gtk4_config_dir() / "gtk.css").is_file())
    foreign_text = ("GTK 4 apps use styles in ~/.config/gtk-4.0 that Looky didn't put "
                    "there, so they may not match")
    if gtk and theme is not None and theme_has_gtk4(theme.path) and a.gtk4 != gtk:
        problems.append(foreign_text if foreign else
                        f"GTK 4 apps use {'“' + a.gtk4 + '”' if a.gtk4 else 'the default look'}, "
                        f"GTK 3 apps use “{gtk}”")
    elif not gtk and a.gtk4:
        problems.append(f"GTK 4 apps use “{a.gtk4}”, GTK 3 apps use the default look")
    elif gtk and foreign:
        problems.append(foreign_text)
    if (gtk or a.gtk4) and flatpak_shared is False:
        problems.append("Flatpak apps can't see your GTK theme")
    return problems


# --- GNOME Shell's User Themes extension (needed for shell themes) ---------


def _shell_extensions_call(method: str, reply_type: str):
    from gi.repository import Gio, GLib   # lazy: core stays importable anywhere

    bus = Gio.bus_get_sync(Gio.BusType.SESSION, None)
    return bus.call_sync(
        "org.gnome.Shell.Extensions", "/org/gnome/Shell/Extensions",
        "org.gnome.Shell.Extensions", method,
        GLib.Variant("(s)", (USER_THEME_UUID,)), GLib.VariantType.new(reply_type),
        Gio.DBusCallFlags.NONE, 5000, None,
    ).unpack()


def user_theme_status() -> str:
    """"active", "disabled", "error", "missing" or "unknown"."""
    try:
        (info,) = _shell_extensions_call("GetExtensionInfo", "(a{sv})")
    except Exception:  # noqa: BLE001 — no Shell, no D-Bus access, …
        return "unknown"
    if not info:
        return "missing"
    if info.get("state") == 1:
        return "active"
    return "disabled" if not info.get("enabled") else "error"


def enable_user_theme() -> None:
    if _settings_writes_disabled():
        raise InstallError("Changing desktop settings is disabled (test mode).")
    try:
        (ok,) = _shell_extensions_call("EnableExtension", "(b)")
    except Exception as exc:  # noqa: BLE001
        raise InstallError(f"Couldn't turn on User Themes: {exc}") from exc
    if not ok:
        raise InstallError("GNOME Shell refused to turn on User Themes.")


# --- GTK 4 / libadwaita apps (~/.config/gtk-4.0) ---------------------------
#
# libadwaita ignores the gtk-theme setting; the only way to restyle those
# apps is user CSS in ~/.config/gtk-4.0.  We copy a theme's gtk-4.0 files
# there, back up whatever the user had, and record exactly what we made so
# "revert" removes only our files.  The record lives next to the files, so
# the Flatpak and a source checkout share it.

_GTK4_STATE = ".looky-gtk4.json"
_GTK4_BACKUP = ".looky-backup"


def gtk4_config_dir() -> Path:
    return _host_config_home() / "gtk-4.0"


def _plain_name(name) -> bool:
    return (isinstance(name, str) and bool(name) and name == Path(name).name
            and name not in (".", ".."))


def _read_gtk4_state() -> dict | None:
    try:
        data = json.loads((gtk4_config_dir() / _GTK4_STATE).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    if not isinstance(data, dict):
        return None
    created = [n for n in data.get("created", [])
               if _plain_name(n) and not n.startswith(".looky")]
    theme = data.get("theme") if isinstance(data.get("theme"), str) else ""
    return {"theme": theme, "created": created}


def gtk4_applied() -> str:
    """Theme whose styles are in ~/.config/gtk-4.0 ("" if none of ours)."""
    state = _read_gtk4_state()
    return state["theme"] if state else ""


def theme_has_gtk4(path: Path) -> bool:
    return (path / "gtk-4.0" / "gtk.css").is_file()


def _remove_entries(directory: Path, names: list[str]) -> None:
    for name in names:
        if not _plain_name(name):
            continue
        path = directory / name
        if path.is_symlink() or path.is_file():
            path.unlink(missing_ok=True)
        elif path.is_dir():
            _force_rmtree(path)


def _contained(path: Path, root: Path) -> bool:
    try:
        return path.resolve(strict=True).is_relative_to(root.resolve())
    except OSError:
        return False


_RESOURCE_REF = re.compile(r"resource://(/[^\"')\s]+)")
# Resources GTK 4 apps always have: a user stylesheet may import these.
_BUILTIN_RESOURCES = ("/org/gtk/", "/org/gnome/Adwaita/", "/org/gnome/adwaita/")


def _foreign_resources(css: str) -> list[str]:
    return [r for r in _RESOURCE_REF.findall(css) if not r.startswith(_BUILTIN_RESOURCES)]


def gtk4_broken() -> bool:
    """Whether ~/.config/gtk-4.0/gtk.css imports styles GTK 4 can't find.

    Themes like WhiteSur ship gtk-4.0/gtk.css as one line importing
    ``resource:///org/gnome/theme/gtk.css`` from a gtk.gresource next to
    it.  GTK only loads that bundle for themes in a themes folder, never
    from ~/.config/gtk-4.0, so a plain copy fails silently and libadwaita
    apps keep their default look.  (Looky 1.8 and earlier copied them that way.)
    """
    try:
        css = (gtk4_config_dir() / "gtk.css").read_text(encoding="utf-8", errors="replace")
    except OSError:
        return False
    return bool(_foreign_resources(css))


def _unpack_gresource(stage: Path) -> None:
    """Turn a gtk.gresource-based copy of gtk-4.0 into plain files GTK 4
    can load from ~/.config/gtk-4.0 (see :func:`gtk4_broken`)."""
    import posixpath

    css_files = [p for p in stage.rglob("*.css") if p.is_file()]
    refs = set()
    for path in css_files:
        refs.update(_foreign_resources(path.read_text(encoding="utf-8", errors="replace")))
    if not refs:
        return
    bundle = stage / "gtk.gresource"
    if not bundle.is_file():
        raise InstallError("This theme's GTK 4 styles refer to files it doesn't include.")
    from gi.repository import Gio, GLib   # lazy: core stays importable anywhere

    try:
        resource = Gio.Resource.load(str(bundle))
    except GLib.Error as exc:
        raise InstallError(f"Couldn't read the theme's GTK 4 styles: {exc.message}") from exc
    prefix = posixpath.commonpath([posixpath.dirname(r) for r in refs]).rstrip("/")
    if not prefix:
        raise InstallError("This theme's GTK 4 styles are packed in a way Looky can't unpack.")

    def walk(path: str):
        try:
            names = resource.enumerate_children(path, Gio.ResourceLookupFlags.NONE)
        except GLib.Error:
            return
        for name in names:
            if name.endswith("/"):
                yield from walk(path + name)
            else:
                yield path + name

    unpacked = 0
    for rpath in walk(prefix + "/"):
        rel = rpath[len(prefix) + 1:]
        parts = rel.split("/")
        if not rel or any(p in ("", ".", "..") for p in parts):
            continue
        dest = stage.joinpath(*parts)
        if not _within(str(dest), str(stage)):
            continue
        dest.parent.mkdir(parents=True, exist_ok=True)
        data = resource.lookup_data(rpath, Gio.ResourceLookupFlags.NONE).get_data()
        dest.unlink(missing_ok=True)   # (the one-line stubs get replaced)
        dest.write_bytes(data)
        unpacked += 1
    if not unpacked:
        raise InstallError("This theme's GTK 4 styles are packed in a way Looky can't unpack.")
    bundle.unlink()
    # anything still pointing into the bundle now points at the plain files
    for path in (p for p in stage.rglob("*.css") if p.is_file()):
        text = path.read_text(encoding="utf-8", errors="replace")
        if f"resource://{prefix}/" not in text:
            continue
        rel_root = os.path.relpath(stage, path.parent)
        text = text.replace(f"resource://{prefix}/",
                            "" if rel_root == "." else rel_root + "/")
        path.write_text(text, encoding="utf-8")


def apply_gtk4(theme: "InstalledTheme") -> None:
    """Copy a theme's gtk-4.0 styles into ~/.config/gtk-4.0 (undoable)."""
    if not (theme.path / "gtk-4.0" / "gtk.css").is_file():
        raise InstallError(f"“{theme.dir_name}” has no styles for GTK 4 apps.")
    # Build the final files first (a theme's own links stay inside it), so a
    # gresource-packed theme can be unpacked before anything is replaced.
    stage = new_staging_dir()
    try:
        src = stage / "gtk-4.0"
        try:
            shutil.copytree(
                theme.path / "gtk-4.0", src, symlinks=False,
                ignore=lambda d, names: [n for n in names
                                         if not _contained(Path(d) / n, theme.path)],
            )
        except OSError as exc:
            raise InstallError(f"Couldn't read the theme's GTK 4 styles: {exc}") from exc
        _unpack_gresource(src)
        _copy_gtk4(theme.dir_name, src)
    finally:
        shutil.rmtree(stage, ignore_errors=True)


def _copy_gtk4(theme_name: str, src: Path) -> None:
    cfg = gtk4_config_dir()
    cfg.mkdir(parents=True, exist_ok=True)
    backup = cfg / _GTK4_BACKUP

    state = _read_gtk4_state()
    if state:   # replacing another theme of ours; the user's backup stays
        _remove_entries(cfg, state["created"])

    created: list[str] = []
    moved: list[tuple[Path, Path]] = []
    try:
        for entry in sorted(src.iterdir()):
            if entry.name.startswith(".") or not _contained(entry, src):
                continue   # hidden, or a link pointing outside the theme
            target = cfg / entry.name
            if os.path.lexists(target):   # the user's own file: keep it safe
                backup.mkdir(exist_ok=True)
                dest = backup / entry.name
                if os.path.lexists(dest):
                    dest = backup / f"{entry.name}.{time.strftime('%Y%m%d-%H%M%S')}"
                target.rename(dest)
                moved.append((dest, target))
            if entry.is_dir():
                shutil.copytree(
                    entry, target, symlinks=False,
                    ignore=lambda d, names: [n for n in names
                                             if not _contained(Path(d) / n, src)],
                )
            else:
                shutil.copy2(entry, target)
            created.append(entry.name)
        tmp = cfg / (_GTK4_STATE + ".tmp")
        tmp.write_text(json.dumps({"theme": theme_name, "created": created}),
                       encoding="utf-8")
        tmp.replace(cfg / _GTK4_STATE)
    except OSError as exc:
        _remove_entries(cfg, created)
        for dest, original in reversed(moved):
            try:
                dest.rename(original)
            except OSError:
                pass
        raise InstallError(f"Couldn't apply the theme to GTK 4 apps: {exc}") from exc


def revert_gtk4() -> None:
    """Remove our GTK 4 styles and put the user's own files back."""
    cfg = gtk4_config_dir()
    state = _read_gtk4_state()
    if state:
        _remove_entries(cfg, state["created"])
    backup = cfg / _GTK4_BACKUP
    if backup.is_dir() and not backup.is_symlink():
        for item in list(backup.iterdir()):
            if not os.path.lexists(cfg / item.name):
                item.rename(cfg / item.name)
        try:
            backup.rmdir()
        except OSError:
            pass   # something we couldn't restore stays in the backup
    (cfg / _GTK4_STATE).unlink(missing_ok=True)


# --- what the desktop is using right now ------------------------------------


@dataclass(frozen=True)
class Appearance:
    icons: str = ""
    cursors: str = ""
    gtk: str = ""
    gtk4: str = ""            # copied into ~/.config/gtk-4.0 by this app
    shell: str = ""
    shell_status: str = "unknown"
    # Installed themes the ones in use depend on (icon themes they inherit
    # from, themes their links point into): path -> the in-use theme's name.
    needed: tuple = ()

    def needed_by(self, theme: "InstalledTheme") -> str | None:
        """The in-use theme that relies on ``theme`` (removing it would
        break that one), if any."""
        return dict(self.needed).get(theme.path)

    def uses(self, theme: "InstalledTheme") -> set[str]:
        """Which roles this installed theme currently fills."""
        name, used = theme.dir_name, set()
        if "icons" in theme.kinds and name == self.icons:
            used.add("icons")
        if "cursors" in theme.kinds and name == self.cursors:
            used.add("cursors")
        if "gtk" in theme.kinds and name == self.gtk:
            used.add("gtk")
        if "gtk" in theme.kinds and name == self.gtk4:
            used.add("gtk4")
        if "shell" in theme.kinds and name == self.shell:
            used.add("shell")
        return used


def current_appearance() -> Appearance:
    status = user_theme_status()
    a = Appearance(
        icons=current_icon_theme(),
        cursors=current_cursor_theme(),
        gtk=_gsettings_get("gtk-theme"),
        gtk4=gtk4_applied(),
        shell=current_shell_theme() if status != "missing" else "",
        shell_status=status,
    )
    return dataclasses.replace(a, needed=tuple(theme_dependencies(a, list_installed()).items()))


def _inherits(theme_dir: Path) -> list[str]:
    """The themes an icon or cursor theme's index.theme says it inherits."""
    parser = configparser.ConfigParser(interpolation=None, strict=False)
    try:
        parser.read(theme_dir / "index.theme", encoding="utf-8")
    except (configparser.Error, UnicodeDecodeError, OSError):
        return []
    value = parser.get("Icon Theme", "Inherits", fallback="")
    return [n.strip() for n in value.split(",") if n.strip()]


def _link_targets(theme_dir: Path, limit: int = 20000) -> set[Path]:
    """Where the theme's symlinks point (resolved), looking at up to
    ``limit`` entries."""
    out: set[Path] = set()
    seen = 0
    for dirpath, dirnames, filenames in os.walk(theme_dir):
        for name in dirnames + filenames:
            seen += 1
            if seen > limit:
                return out
            path = os.path.join(dirpath, name)
            if os.path.islink(path):
                try:
                    out.add(Path(os.path.realpath(path)))
                except OSError:
                    pass
    return out


def theme_dependencies(appearance: Appearance, installed: list["InstalledTheme"]) -> dict[Path, str]:
    """Installed themes that the themes in use rely on: the icon themes
    they inherit from (all the way up) and the themes their links point
    into. {path: name of the in-use theme}."""
    by_name = {t.dir_name: t for t in installed}
    in_use = [t for t in installed if appearance.uses(t)]
    needed: dict[Path, str] = {}
    for user in in_use:
        stack = [user]
        visited = {user.path}
        while stack:
            theme = stack.pop()
            deps = [by_name[n] for n in _inherits(theme.path) if n in by_name]
            for target in _link_targets(theme.path):
                deps += [t for t in installed if t.path != theme.path and target.is_relative_to(t.path)]
            for dep in deps:
                if dep.path in visited:
                    continue
                visited.add(dep.path)
                if not appearance.uses(dep):
                    needed.setdefault(dep.path, user.dir_name)
                stack.append(dep)
    return needed


# ---------------------------------------------------------------------------
# installed themes: listing, grouping, removal

# Never offered for removal: hicolor is the fallback every icon lookup
# ends in (apps install their own icons there), the others are aliases.
PROTECTED_THEMES = frozenset({"hicolor", "default", "locolor"})
_TRASH_DIR = ".looky-trash"   # not a theme, so nothing lists it
_AREA_KINDS = {"icons": frozenset({"icons", "cursors"}),
               "themes": frozenset({"gtk", "shell"})}


def managed_roots() -> list[tuple[str, Path]]:
    return [("icons", icons_dir()), ("themes", themes_dir()),
            ("themes", legacy_themes_dir())]


@dataclass(frozen=True)
class InstalledTheme:
    dir_name: str
    display_name: str
    kinds: frozenset
    root: Path
    area: str               # "icons" or "themes"

    @property
    def path(self) -> Path:
        return self.root / self.dir_name

    @property
    def key(self) -> str:
        return f"{self.area}/{self.dir_name}"

    @property
    def legacy(self) -> bool:
        return self.root == legacy_themes_dir()


@dataclass(frozen=True)
class ThemeFamily:
    """Variants that belong together, e.g. Tela-circle-blue/-dark/-light."""

    key: str
    title: str
    themes: tuple
    product_id: str | None = None


def list_installed() -> list[InstalledTheme]:
    """Themes in the user's folders (system-wide ones can't be removed)."""
    themes: list[InstalledTheme] = []
    seen: set[Path] = set()
    for area, root in managed_roots():
        try:
            real = root.resolve()
            entries = sorted(os.scandir(root), key=lambda e: e.name.lower())
        except OSError:
            continue
        if real in seen:      # e.g. ~/.themes symlinked to ~/.local/share/themes
            continue
        seen.add(real)
        for entry in entries:
            if entry.name.startswith("."):
                continue
            if area == "icons" and entry.name in PROTECTED_THEMES:
                continue
            if not entry.is_dir():
                continue
            path = Path(entry.path)
            kinds = theme_kinds(path) & _AREA_KINDS[area]
            if kinds:
                themes.append(InstalledTheme(entry.name, theme_display_name(path),
                                             kinds, root, area))
    return themes


def _common_prefix(names: list[str]) -> str:
    split = [n.split("-") for n in names]
    prefix: list[str] = []
    for parts in zip(*split):
        if all(p.lower() == parts[0].lower() for p in parts):
            prefix.append(parts[0])
        else:
            break
    return "-".join(prefix)


def group_families(
    themes: list[InstalledTheme], records: dict[str, dict] | None = None
) -> list[ThemeFamily]:
    """Group variants into families.

    Themes this app installed are grouped by the gnome-look.org pack they
    came from.  Others are grouped by the first part of their folder name
    ("Tela-circle-blue-dark" → "Tela"), titled by the longest shared prefix.
    """
    records = records or {}
    groups: dict[str, list[InstalledTheme]] = {}
    titles: dict[str, str] = {}
    products: dict[str, str] = {}
    for theme in themes:
        record = records.get(theme.key) or {}
        product_id = record.get("product_id")
        if product_id:
            key = f"product:{product_id}"
            titles.setdefault(key, record.get("product_name") or theme.dir_name)
            products[key] = product_id
        else:
            key = "name:" + re.split(r"[-_ ]", theme.dir_name, maxsplit=1)[0].lower()
        groups.setdefault(key, []).append(theme)

    families = []
    for key, members in groups.items():
        members.sort(key=lambda t: (len(t.dir_name), t.dir_name.lower(), t.legacy))
        title = titles.get(key) or _common_prefix([m.dir_name for m in members])
        families.append(
            ThemeFamily(key=key, title=title or members[0].dir_name,
                        themes=tuple(members), product_id=products.get(key))
        )
    families.sort(key=lambda f: f.title.lower())
    return families


# --- which pack installed which theme (the app's own installs only) --------


def _records_path() -> Path:
    # inside the Flatpak this is the app's private data dir, which is fine
    data_home = os.environ.get("XDG_DATA_HOME") or Path.home() / ".local" / "share"
    return Path(data_home) / "looky" / "installed.json"


def path_for_key(key: str) -> Path:
    area, _, name = key.partition("/")
    return (themes_dir() if area == "themes" else icons_dir()) / name


def _valid_key(key) -> bool:
    if not isinstance(key, str):
        return False
    area, _, name = key.partition("/")
    return area in _AREA_KINDS and _plain_name(name)


def _awaiting_undo(key: str) -> bool:
    """Whether the theme is removed but still undoable (in a trash batch)."""
    path = path_for_key(key)
    return any((path.parent / _TRASH_DIR).glob(f"*/{glob.escape(path.name)}"))


def load_records(*, keep_undoable: bool = False) -> dict[str, dict]:
    """{"icons/Name" or "themes/Name": {"product_id", "product_name", …}},
    limited to themes that still exist (and, with ``keep_undoable``, ones
    removed but still in their undo window, so rewriting the file doesn't
    forget them)."""
    try:
        data = json.loads(_records_path().read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    themes = data.get("themes") if isinstance(data, dict) else None
    if not isinstance(themes, dict):
        return {}
    records = {}
    for key, record in themes.items():
        if isinstance(key, str) and "/" not in key:
            key = "icons/" + key          # 1.3 stored icon themes by bare name
        if _valid_key(key) and isinstance(record, dict) and (
            path_for_key(key).is_dir() or (keep_undoable and _awaiting_undo(key))
        ):
            records[key] = record
    return records


def _save_records(records: dict[str, dict]) -> None:
    path = _records_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps({"version": 2, "themes": records}, indent=1),
                   encoding="utf-8")
    tmp.replace(path)


def record_installed(
    keys: list[str], product_id: str | None, product_name: str | None,
    *, file_name: str = "", md5: str = "", changed: str = "",
) -> None:
    """Remember which gnome-look.org pack (and which of its files) themes
    came from; with no ``product_id``, forget it.

    ``md5`` and ``changed`` (the file's checksum and the pack's last-changed
    time, as gnome-look.org published them) are what update checks compare.
    A theme linked by hand (no file) has neither.
    """
    records = load_records(keep_undoable=True)
    stamp = time.strftime("%Y-%m-%dT%H:%M:%S")
    for key in keys:
        if not _valid_key(key):
            continue
        if product_id:
            record = {"product_id": product_id,
                      "product_name": product_name or "", "installed": stamp}
            for field, value in (("file", file_name), ("md5", md5), ("changed", changed)):
                if value:
                    record[field] = value
            records[key] = record
        else:
            records.pop(key, None)   # same name, different (unknown) source
    _save_records(records)


def link_themes(keys: list[str], product_id: str, product_name: str) -> None:
    """Mark themes installed some other way as coming from a pack."""
    if not re.fullmatch(r"\d{1,12}", product_id or ""):
        raise InstallError("That isn't a gnome-look.org pack.")
    keys = [k for k in keys if _valid_key(k) and path_for_key(k).is_dir()]
    if not keys:
        raise InstallError("Only themes in ~/.local/share can be linked to a pack.")
    # an existing installed-from record for the same pack keeps its details
    records = load_records()
    fresh = [k for k in keys if (records.get(k) or {}).get("product_id") != product_id]
    record_installed(fresh, product_id, product_name, changed="")
    if fresh:
        records = load_records(keep_undoable=True)
        for key in fresh:
            records[key]["linked"] = True
        _save_records(records)


def unlink_themes(keys: list[str]) -> None:
    record_installed(keys, None, None)


def update_available(records: list[dict], product: Product) -> bool:
    """Whether a pack changed since its themes were installed.

    Judged by the most recently installed theme from it: if the file it
    came from is no longer offered (its checksum is gone), the author has
    uploaded something new.  Records without a checksum (from before 1.6,
    or linked by hand) fall back to the pack's last-changed time.
    """
    if not product.files or not records:
        return False
    latest = max(records, key=lambda r: str(r.get("installed", "")))
    if latest.get("linked"):
        return False   # nothing to compare against
    md5 = latest.get("md5")
    offered = {f.md5 for f in product.files if f.md5}
    if md5 and offered:
        return md5 not in offered
    if not product.changed:
        return False
    if latest.get("changed"):
        return product.changed > latest["changed"]
    # only the install time (local, no zone) — compare whole days
    installed = str(latest.get("installed", ""))[:10]
    return bool(installed) and product.changed[:10] > installed


def check_updates(records: dict[str, dict] | None = None,
                  fetch=None) -> dict[str, Product]:
    """{product id: Product} for every installed pack with an update."""
    from concurrent.futures import ThreadPoolExecutor

    records = load_records() if records is None else records
    fetch = fetch or fetch_product
    by_product: dict[str, list[dict]] = {}
    for record in records.values():
        if record.get("product_id"):
            by_product.setdefault(record["product_id"], []).append(record)

    def one(product_id: str):
        try:
            return fetch(product_id)
        except InstallError:
            return None   # offline, or the pack is gone: just no badge

    with ThreadPoolExecutor(max_workers=4) as pool:
        products = list(pool.map(one, by_product))
    return {p.id: p for p in products
            if p is not None and update_available(by_product[p.id], p)}


def record_for_product(product_id: str) -> dict:
    """The most recent install record for a pack ({} if none)."""
    matches = [r for r in load_records().values() if r.get("product_id") == product_id]
    return max(matches, key=lambda r: str(r.get("installed", "")), default={})


def installed_product_ids(records: dict[str, dict] | None = None) -> set[str]:
    records = load_records() if records is None else records
    return {r["product_id"] for r in records.values() if r.get("product_id")}


def themes_for_product(product_id: str) -> list[str]:
    """Record keys ("area/name") of themes installed from a pack."""
    return sorted(k for k, r in load_records().items()
                  if r.get("product_id") == product_id)


# --- removal with undo -----------------------------------------------------


@dataclass(frozen=True)
class Removal:
    """Themes moved out of sight, one holding folder per theme folder root."""

    batches: tuple

    def names(self) -> list[str]:
        out = []
        for batch in self.batches:
            try:
                out += sorted(p.name for p in batch.iterdir())
            except OSError:
                pass
        return out


def _root_of(path: Path) -> Path | None:
    for _area, root in managed_roots():
        if path.parent == root:
            return root
    return None


def stage_removal(paths: list[Path]) -> Removal:
    """Move themes out of sight (instantly, same filesystem).

    Returns a :class:`Removal` for :func:`restore_removal` (undo) or
    :func:`purge_removal` (delete for good).  All-or-nothing.
    """
    paths = [Path(p) for p in paths]
    installed = {t.path: t for t in list_installed()}
    appearance = current_appearance()
    for path in paths:
        root = _root_of(path)
        if (root is None or not _plain_name(path.name) or path.name.startswith(".")
                or (root == icons_dir() and path.name in PROTECTED_THEMES)):
            raise InstallError(f"“{path.name}” can't be removed.")
        if not os.path.lexists(path):
            raise InstallError(f"“{path.name}” is no longer installed.")
        theme = installed.get(path)
        if theme is not None and appearance.uses(theme):
            raise InstallError(
                f"“{path.name}” is in use — switch to another theme before removing it."
            )
        user = appearance.needed_by(theme) if theme is not None else None
        if user:
            raise InstallError(
                f"“{path.name}” is needed by “{user}”, the theme in use — switch to another theme before removing it."
            )

    stamp = f"{time.strftime('%Y%m%d-%H%M%S')}-{secrets.token_hex(3)}"
    batches: dict[Path, Path] = {}
    moved: list[tuple[Path, Path]] = []
    try:
        for path in paths:
            root = path.parent
            if root not in batches:
                batches[root] = root / _TRASH_DIR / stamp
                batches[root].mkdir(parents=True)
            dest = batches[root] / path.name
            path.rename(dest)   # moves a symlink, never its target
            moved.append((dest, path))
    except OSError as exc:
        for dest, original in reversed(moved):
            try:
                dest.rename(original)
            except OSError:
                pass
        for batch in batches.values():
            shutil.rmtree(batch, ignore_errors=True)
        raise InstallError(f"Couldn't remove the theme: {exc}") from exc
    return Removal(tuple(batches.values()))


def restore_removal(removal: Removal) -> list[str]:
    """Undo :func:`stage_removal`.  Returns the names put back."""
    restored = []
    for batch in removal.batches:
        root = batch.parent.parent
        try:
            entries = list(batch.iterdir())
        except OSError:
            continue
        for entry in entries:
            target = root / entry.name
            if os.path.lexists(target):
                continue   # reinstalled in the meantime; keep the new copy
            try:
                entry.rename(target)
                restored.append(entry.name)
            except OSError:
                pass
    purge_removal(removal)
    return restored


def _force_rmtree(path: Path) -> None:
    def onexc(func, failed, exc):
        # packs sometimes ship read-only folders; make them writable, retry
        if isinstance(exc, PermissionError):
            try:
                os.chmod(os.path.dirname(failed), 0o755)
                if not os.path.islink(failed) and os.path.isdir(failed):
                    os.chmod(failed, 0o755)
                func(failed)
            except OSError:
                pass
        # anything else: leave it; purge_stale_removals retries next start

    if os.path.islink(path):
        path.unlink(missing_ok=True)
        return
    shutil.rmtree(path, onexc=onexc)   # never follows symlinks


def purge_removal(removal: Removal) -> None:
    """Delete staged themes for good."""
    roots = {root for _area, root in managed_roots()}
    for batch in removal.batches:
        holding = batch.parent
        if holding.name != _TRASH_DIR or holding.parent not in roots:
            continue   # only ever delete inside our own holding areas
        _force_rmtree(batch)
        try:
            holding.rmdir()
        except OSError:
            pass


_LEGACY_TRASH_DIRS = (".icon-installer-trash",)   # before the rename to Looky


def purge_stale_removals() -> None:
    """Finish deletions interrupted by a crash or quit."""
    holdings = [root / name for _area, root in managed_roots()
                for name in (_TRASH_DIR, *_LEGACY_TRASH_DIRS)]
    holdings = [h for h in holdings if h.is_dir() and not h.is_symlink()]
    # Snapshot every holding area before deleting anything: deleting a big
    # leftover takes a while, and a removal staged meanwhile (in any area)
    # is still undoable and must survive.
    stale = []
    for holding in holdings:
        try:
            stale.extend(holding.iterdir())
        except OSError:
            pass
    for entry in stale:
        _force_rmtree(entry)
    for holding in holdings:
        try:
            holding.rmdir()   # only if empty: a new removal keeps it
        except OSError:
            pass
