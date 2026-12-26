# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Brent Holden
"""GTK4/libadwaita front end for the icon pack installer."""

from __future__ import annotations

import dataclasses
import logging
import os
import queue
import re
import subprocess
import sys
import threading
import traceback
from collections import OrderedDict
from pathlib import Path
from typing import NamedTuple

import gi

gi.require_version("Gtk", "4.0")
gi.require_version("Adw", "1")
gi.require_version("GdkPixbuf", "2.0")
gi.require_version("Graphene", "1.0")
gi.require_version("Gsk", "4.0")
gi.require_version("Pango", "1.0")
from gi.repository import (  # noqa: E402
    Adw, Gdk, GdkPixbuf, Gio, GLib, GObject, Graphene, Gsk, Gtk, Pango,
)

from . import __version__, core, flatpak_apps, library, previews, system  # noqa: E402
from .github import github_files  # noqa: E402

APP_ID = "io.github.brent_holden.Looky"
log = logging.getLogger("looky")

FAVORITES = "favorites"           # pseudo-category: the user's starred packs
# Boot and login screen themes need root: only offered outside the Flatpak.
SYSTEM_OK = system.available()
_CATEGORIES = core.PRODUCT_CATEGORIES + (system.CATEGORIES if SYSTEM_OK else ())
CATEGORY_IDS = [cat_id for cat_id, _ in _CATEGORIES] + [FAVORITES]
CATEGORY_LABELS = [label for _, label in _CATEGORIES] + ["★ Favorites"]
# Which gnome-look categories to search when linking a theme to its pack.
KIND_CATEGORIES = {"icons": ("132",), "cursors": ("107",), "gtk": ("135", "134"),
                   "shell": ("134", "135")}
SORT_KEYS = [sort_key for sort_key, _ in core.SORT_MODES]

# What "Apply" can do with a theme, depending on what kind it is.
ROLE_ORDER = ("icons", "cursors", "gtk", "gtk4", "shell")
ROLE_LABELS = {
    "icons": "Use as Icon Theme",
    "cursors": "Use as Cursor Theme",
    "gtk": "Use for GTK 3 Apps",
    "gtk4": "Use for GTK 3 + 4 Apps…",
    "shell": "Use as Shell Theme",
    "gdm": "Use for Login Screen…",
}
ROLE_DONE = {"icons": "Icon theme", "cursors": "Cursor theme",
             "gtk": "GTK theme", "shell": "Shell theme"}
ROLE_SHORT = {"icons": "icons", "cursors": "cursor", "gtk": "GTK 3",
              "gtk4": "GTK 4", "shell": "Shell", "gdm": "login screen"}
APPLY_TIPS = {("icons",): "Use as your icon theme",
              ("cursors",): "Use as your cursor theme",
              ("gtk",): "Use for GTK 3 apps",
              ("gtk", "shell"): "Use for GTK 3 apps and the Shell",
              ("gtk", "gtk4"): "Use for all apps: GTK 3, GTK 4, Electron and Flatpak",
              ("gtk", "gtk4", "shell"): "Use for all apps (GTK 3, GTK 4, Electron and "
                                        "Flatpak) and the Shell",
              ("shell",): "Use as your Shell theme"}
ROLE_TITLE = {"icons": "Icons", "cursors": "Cursor", "gtk": "GTK 3 apps",
              "gtk4": "GTK 4 apps", "shell": "Shell"}

# Login screen theming is left to a tool built for it (see README).
GDM_SETTINGS_ID = "io.github.realmazharhussain.GdmSettings"
GDM_SETTINGS_URL = "https://flathub.org/apps/" + GDM_SETTINGS_ID

CARD_W, CARD_H = 264, 160        # gallery thumbnail, 33:20
HERO_H = 380                     # detail-page screenshot height
STRIP_W, STRIP_H = 152, 92       # detail-page screenshot strip

CSS = """
.pack-card { padding: 0; }
.pack-card .pack-title { margin: 10px 12px 0 12px; }
.pack-card .pack-meta  { margin: 2px 12px 12px 12px; }
.thumbnail { background-color: alpha(currentColor, 0.06); }
.pack-card .thumbnail { border-radius: 12px 12px 0 0; }
.hero { border-radius: 12px; }
.installed-badge {
  margin: 8px;
  padding: 2px 10px;
  border-radius: 999px;
  background-color: var(--accent-bg-color);
  color: var(--accent-fg-color);
  font-size: smaller;
  font-weight: bold;
  box-shadow: 0 1px 3px rgba(0, 0, 0, 0.3);
}
.in-use-badge {
  padding: 2px 10px;
  border-radius: 999px;
  background-color: alpha(var(--success-color), 0.15);
  color: var(--success-color);
  font-size: smaller;
  font-weight: bold;
}
.strip-thumb { padding: 0; border-radius: 8px; }
.strip-thumb .thumbnail { border-radius: 8px; }
.update-badge {
  padding: 2px 10px;
  border-radius: 999px;
  background-color: alpha(var(--accent-color), 0.15);
  color: var(--accent-color);
  font-size: smaller;
  font-weight: bold;
}
button.apply-pill, menubutton.apply-pill > button {
  min-height: 0;
  padding: 4px 16px;
  border-radius: 999px;
  background-color: alpha(var(--accent-bg-color), 0.14);
  color: var(--accent-color);
  font-weight: bold;
}
menubutton.apply-pill > button { padding: 4px 10px 4px 16px; }
button.apply-pill:hover, menubutton.apply-pill > button:hover {
  background-color: alpha(var(--accent-bg-color), 0.22);
}
button.apply-pill:active, menubutton.apply-pill > button:active,
menubutton.apply-pill > button:checked {
  background-color: alpha(var(--accent-bg-color), 0.30);
}
.in-use-badge image { -gtk-icon-size: 12px; }
.variant-list { min-width: 240px; }
.sample-strip { margin: 4px 0; }
.favorite-star { font-size: 1.4em; padding: 0; min-width: 34px; min-height: 34px; }
"""


class Thumbnail(Gtk.Widget):
    """Draws a texture into a fixed-size box without distorting it.

    ``mode`` is ``"cover"`` (fill and crop), ``"contain"`` (letterbox),
    or ``"auto"``: cover when the image's shape is close to the box's
    (so only a sliver gets cropped), otherwise contain — wide banners
    and square logos stay whole instead of being blown up and cropped.
    Images are never enlarged past 1.5× their real size.
    """

    __gtype_name__ = "LookyThumbnail"

    _BLUR_RADIUS = 24
    _DIM = Gdk.RGBA(red=0, green=0, blue=0, alpha=0.35)

    def __init__(self, width: int, height: int, *, mode: str = "auto",
                 flexible_width: bool = False) -> None:
        super().__init__()
        self._width = width
        self._height = height
        self._mode = mode
        self._flexible = flexible_width
        self._texture: Gdk.Texture | None = None
        self._density = 2.0          # texture pixels per logical pixel
        self.set_overflow(Gtk.Overflow.HIDDEN)
        self.add_css_class("thumbnail")

    def set_texture(self, texture: Gdk.Texture | None, density: float = 2.0) -> None:
        self._texture = texture
        self._density = max(density, 0.01)
        self.queue_draw()

    def do_measure(self, orientation, for_size):
        if orientation == Gtk.Orientation.HORIZONTAL:
            minimum = 1 if self._flexible else self._width
            return minimum, self._width, -1, -1
        return self._height, self._height, -1, -1

    def do_snapshot(self, snapshot: Gtk.Snapshot) -> None:
        texture = self._texture
        width, height = self.get_width(), self.get_height()
        if texture is None or width <= 0 or height <= 0:
            return
        # textures are usually loaded at 2× for HiDPI, but sources that
        # were smaller than that keep their real density — work in
        # logical pixels either way
        tex_w = texture.get_width() / self._density
        tex_h = texture.get_height() / self._density
        if tex_w <= 0 or tex_h <= 0:
            return

        cover_scale = max(width / tex_w, height / tex_h)
        contain_scale = min(width / tex_w, height / tex_h)
        if self._mode == "cover":
            scale = cover_scale
        elif self._mode == "contain":
            scale = min(contain_scale, 1.5)
        else:
            shape = (tex_w / tex_h) / (width / height)
            if 0.72 <= shape <= 1.4 and cover_scale <= 1.5:
                scale = cover_scale
            else:
                scale = min(contain_scale, 1.5)

        draw_w, draw_h = tex_w * scale, tex_h * scale
        rect = Graphene.Rect().init(
            (width - draw_w) / 2, (height - draw_h) / 2, draw_w, draw_h
        )
        snapshot.push_clip(Graphene.Rect().init(0, 0, width, height))

        if draw_w < width - 1 or draw_h < height - 1:
            # Letterboxed: fill the bars with a blurred, dimmed copy of
            # the image instead of flat grey.  Oversize the backdrop by
            # the blur radius so its edges don't fade to transparent.
            pad = self._BLUR_RADIUS
            back_w, back_h = tex_w * cover_scale, tex_h * cover_scale
            backdrop = Graphene.Rect().init(
                (width - back_w) / 2 - pad, (height - back_h) / 2 - pad,
                back_w + 2 * pad, back_h + 2 * pad,
            )
            snapshot.push_blur(self._BLUR_RADIUS)
            snapshot.append_scaled_texture(texture, Gsk.ScalingFilter.LINEAR, backdrop)
            snapshot.pop()
            snapshot.append_color(
                self._DIM, Graphene.Rect().init(0, 0, width, height)
            )

        snapshot.append_scaled_texture(texture, Gsk.ScalingFilter.TRILINEAR, rect)
        snapshot.pop()


class LoadedImage(NamedTuple):
    """A decoded preview, and its texture pixels per logical pixel.

    Sources big enough are downscaled to exactly 2× the box (HiDPI);
    smaller ones are kept as they are — never upscaled — carrying their
    real density, so widgets draw them at their true size.
    """

    texture: Gdk.Texture | None
    density: float = 2.0


class ImageLoader:
    """Background image loader with an in-memory and disk cache.

    Decodes and downscales images off the UI thread and hands the
    result to the callback on the UI thread.  The in-memory cache is
    capped by decoded size; evicted entries reload from the disk cache
    if they are needed again.
    """

    _MAX_CACHE_BYTES = 96 << 20   # decoded textures, 4 bytes per pixel

    def __init__(self, workers: int = 4) -> None:
        self._queue: queue.Queue = queue.Queue()
        # ordered least → most recently used, for eviction
        self._cache: OrderedDict[tuple[str, tuple[int, int]], LoadedImage] = (
            OrderedDict()
        )
        self._cache_bytes = 0
        self._lock = threading.Lock()
        for _ in range(workers):
            threading.Thread(target=self._worker, daemon=True).start()

    def request(self, url: str, callback, box: tuple[int, int]) -> None:
        """Load ``url`` sized to fill ``box`` (logical px) at 2× density.

        callback(LoadedImage) is invoked exactly once, on the UI thread.
        """
        if not url:
            GLib.idle_add(self._deliver, callback, LoadedImage(None))
            return
        key = (url, box)
        with self._lock:
            image = self._cache.get(key)
            if image is not None:
                self._cache.move_to_end(key)
                GLib.idle_add(self._deliver, callback, image)
                return
        self._queue.put((url, box, callback))

    @staticmethod
    def _deliver(callback, image) -> bool:
        callback(image)
        return False

    @staticmethod
    def _texture_bytes(texture: Gdk.Texture | None) -> int:
        if texture is None:
            return 0
        return texture.get_width() * texture.get_height() * 4

    def _remember(self, key, image: LoadedImage) -> None:
        self._cache[key] = image
        self._cache_bytes += self._texture_bytes(image.texture)
        while self._cache_bytes > self._MAX_CACHE_BYTES and len(self._cache) > 1:
            _, oldest = self._cache.popitem(last=False)
            self._cache_bytes -= self._texture_bytes(oldest.texture)

    def _worker(self) -> None:
        while True:
            url, box, callback = self._queue.get()
            key = (url, box)
            with self._lock:
                image = self._cache.get(key)
                if image is not None:
                    self._cache.move_to_end(key)
            if image is None:
                try:
                    image = self._load(url, box)
                except Exception:  # noqa: BLE001 — never kill the loader thread
                    log.exception("image load failed")
                    image = LoadedImage(None)
                with self._lock:
                    if key in self._cache:   # another worker finished first
                        image = self._cache[key]
                    elif image.texture is not None:
                        # (A failure isn't remembered: after a network blip
                        # the next request tries again.)
                        self._remember(key, image)
            GLib.idle_add(self._deliver, callback, image)

    def _load(self, url: str, box: tuple[int, int]) -> LoadedImage:
        try:
            data = core.cached_image(url)
        except core.InstallError:
            return LoadedImage(None)
        try:
            loader = GdkPixbuf.PixbufLoader()
            loader.write(data)
            loader.close()
            pixbuf = loader.get_pixbuf()
        except GLib.Error:
            return LoadedImage(None)
        if pixbuf is None:
            return LoadedImage(None)
        pixbuf = pixbuf.apply_embedded_orientation() or pixbuf
        # Keep just enough pixels to *cover* the box at 2× (HiDPI);
        # never enlarge.  HYPER is slow but high quality, and this runs
        # off the UI thread.
        src_w, src_h = pixbuf.props.width, pixbuf.props.height
        scale = max(2 * box[0] / src_w, 2 * box[1] / src_h)
        if scale < 1.0:
            pixbuf = pixbuf.scale_simple(
                max(1, round(src_w * scale)), max(1, round(src_h * scale)),
                GdkPixbuf.InterpType.HYPER,
            )
            density = 2.0
        else:
            # the source is smaller than the 2× copy we would want; keep
            # it (never upscale) and remember its real density
            density = 2.0 / scale
        return LoadedImage(Gdk.Texture.new_for_pixbuf(pixbuf), density)


def _load_css() -> None:
    display = Gdk.Display.get_default()
    if display is None:
        return
    provider = Gtk.CssProvider()
    provider.load_from_string(CSS)
    Gtk.StyleContext.add_provider_for_display(
        display, provider, Gtk.STYLE_PROVIDER_PRIORITY_APPLICATION
    )


def _with_header(child: Gtk.Widget, title: str = "") -> Gtk.Widget:
    """Wrap a page so it gets a header bar (window controls) of its own."""
    view = Adw.ToolbarView()
    header = Adw.HeaderBar()
    if title:
        header.set_title_widget(Adw.WindowTitle.new(title, ""))
    view.add_top_bar(header)
    view.set_content(child)
    return view


def _writable(folder: Path) -> bool:
    """Whether ``folder`` (or, if missing, the folder it'd be made in) can be written."""
    while not folder.exists() and folder != folder.parent:
        folder = folder.parent
    return os.access(folder, os.W_OK)


def _share_with_flatpak() -> str | None:
    """Turn on the Flatpak Apps switch if it can and isn't on, so sandboxed
    apps (Electron ones like Slack too) see the GTK theme.  Runs in the
    background; returns a note for the toast, or None if nothing changed.
    Failing here never undoes the theme itself."""
    if not flatpak_apps.available() or flatpak_apps.enabled():
        return None
    try:
        flatpak_apps.set_enabled(True)
    except core.InstallError as exc:
        return f"Flatpak apps couldn't be included: {exc}"
    return "Flatpak apps included"


class MainWindow(Adw.ApplicationWindow):
    def __init__(self, app: Adw.Application):
        super().__init__(application=app, title="Looky")
        self.set_default_size(920, 720)
        self.set_size_request(360, 400)
        self.set_icon_name(APP_ID)
        _load_css()

        self._cancel: core.CancellationToken | None = None
        self._staging: Path | None = None
        self._themes: list[core.IconTheme] = []
        self._rows: list[tuple[core.IconTheme, Gtk.CheckButton]] = []
        self._done_rows: list[Adw.ActionRow] = []

        self._loader = ImageLoader()
        self._gallery_page = 0
        self._gallery_gen = 0
        self._gallery_loading_gen = -1   # which gallery view is loading

        # installed-theme management
        self._installed_ids: set[str] = set()       # gnome-look product ids
        self._badges: dict[str, list[Gtk.Widget]] = {}
        self._detail_updaters: dict[str, object] = {}
        self._pending_removals: set[core.Removal] = set()   # awaiting undo
        self._removals_in_flight = 0   # removals still being moved out of sight
        self._appearance = core.Appearance()
        self._just_installed: list[core.InstalledTheme] = []
        self._install_source: core.InstallSource | None = None
        self._apply_after = False      # "Install and Apply" was chosen
        self._apply_drop: Adw.ComboRow | None = None
        self._preview_gen = 0
        self._updates: dict[str, core.Product] = {}   # product id -> newer pack
        self._updates_checked = False
        self._installed_state: tuple | None = None   # last scan, to redraw
        self._favorite_ids: set[str] = library.favorite_ids()
        self._installed_gen = 0
        self._closing = False

        self._toast_overlay = Adw.ToastOverlay()
        self.set_content(self._toast_overlay)

        self._stack = Gtk.Stack(
            vexpand=True,
            transition_type=Gtk.StackTransitionType.CROSSFADE,
        )
        self._toast_overlay.set_child(self._stack)
        for page, name in (
            (self._build_gallery_page(), "gallery"),
            (_with_header(self._build_progress_page(), "Installing"), "progress"),
            (_with_header(self._build_review_page(), "Choose Themes"), "review"),
            (_with_header(self._build_done_page(), "Done"), "done"),
        ):
            self._stack.add_named(page, name)

        for gtype, handler in (
            (Gdk.FileList.__gtype__, self._on_drop_files),
            (GObject.TYPE_STRING, self._on_drop_text),
        ):
            controller = Gtk.DropTarget.new(gtype, Gdk.DragAction.COPY)
            controller.connect("drop", handler)
            self.add_controller(controller)

        # Window actions for the main menu ("win.*"). Gtk.Widget.install_action
        # is a class-init function: called here, after the window exists, it
        # never reaches this instance and the menu items stay greyed out.
        for name, handler in (
            ("from-link", self._on_menu_from_link),
            ("from-file", self._on_menu_from_file),
            ("import-look", self._on_import_look),
            ("about", self._on_about),
        ):
            action = Gio.SimpleAction.new(name, None)
            action.connect("activate", handler)
            self.add_action(action)

        self.connect("close-request", self._on_close_request)
        GLib.idle_add(self._reload_gallery)
        GLib.idle_add(self._refresh_installed)
        threading.Thread(target=self._check_access, daemon=True).start()

    def _check_access(self) -> None:
        """Fix, or at least explain, theme folders Looky can't write to.

        Looky 1.6.0–1.7.0's "Flatpak Apps" switch made them read-only for
        Looky itself; ``repair`` gives back its access, which a running
        sandbox only picks up on the next start.
        """
        try:
            if flatpak_apps.available():
                flatpak_apps.repair()
        except core.InstallError:
            log.warning("couldn't repair Looky's Flatpak override", exc_info=True)
        if not core.in_flatpak():
            return
        blocked = [d for d in (core.themes_dir(), core.icons_dir()) if not _writable(d)]
        if blocked:
            log.warning("theme folders not writable: %s", blocked)
            GLib.idle_add(lambda: self._access_banner.set_revealed(True) or False)

    # ------------------------------------------------------------------ pages

    def _build_gallery_page(self) -> Gtk.Widget:
        self._nav = Adw.NavigationView()

        root = Adw.NavigationPage(title="Looky", tag="root")
        toolbar = Adw.ToolbarView()

        self._views = Adw.ViewStack(vexpand=True)
        self._views.connect("notify::visible-child-name", self._on_view_changed)

        header = Adw.HeaderBar()
        switcher = Adw.ViewSwitcher(
            stack=self._views, policy=Adw.ViewSwitcherPolicy.WIDE
        )
        header.set_title_widget(switcher)
        menu_button = Gtk.MenuButton(icon_name="open-menu-symbolic")
        menu = Gio.Menu()
        menu.append("Install from link…", "win.from-link")
        menu.append("Install from file…", "win.from-file")
        menu.append("Import a shared look…", "win.import-look")
        about_section = Gio.Menu()
        about_section.append("About Looky", "win.about")
        menu.append_section(None, about_section)
        menu_button.set_menu_model(menu)
        header.pack_start(menu_button)
        toolbar.add_top_bar(header)
        self._access_banner = Adw.Banner(
            title="Looky can't write to its theme folders. Close and reopen Looky to fix it.",
            revealed=False,
        )
        toolbar.add_top_bar(self._access_banner)

        browse = self._build_browse_view()
        self._views.add_titled_with_icon(
            browse, "browse", "Browse", "system-search-symbolic"
        )
        self._views.add_titled_with_icon(
            self._build_installed_view(), "installed", "Installed",
            "folder-download-symbolic",
        )
        toolbar.set_content(self._views)
        root.set_child(toolbar)
        self._nav.push(root)
        return self._nav

    def _build_browse_view(self) -> Gtk.Widget:
        content = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=12)

        controls = Gtk.Box(spacing=12)
        controls.set_margin_top(12)
        controls.set_margin_start(18)
        controls.set_margin_end(18)
        self._search = Gtk.SearchEntry(placeholder_text="Search")
        self._search.set_hexpand(True)
        self._search.connect("activate", self._on_search)
        self._search.connect("stop-search", self._on_search_stopped)
        controls.append(self._search)

        self._category_drop = Gtk.DropDown.new_from_strings(CATEGORY_LABELS)
        self._category_drop.connect("notify::selected", self._on_controls_changed)
        controls.append(self._category_drop)

        self._sort_drop = Gtk.DropDown.new_from_strings(
            [label for _, label in core.SORT_MODES]
        )
        self._sort_drop.connect("notify::selected", self._on_controls_changed)
        controls.append(self._sort_drop)
        content.append(controls)

        self._gallery_scroll = Gtk.ScrolledWindow(vexpand=True)
        gallery_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=18)
        gallery_box.set_margin_bottom(18)
        gallery_box.set_margin_start(18)
        gallery_box.set_margin_end(18)

        self._empty_label = Gtk.Label(label="No themes found.")
        self._empty_label.add_css_class("dim-label")
        self._empty_label.set_margin_top(48)
        self._empty_label.set_wrap(True)
        self._empty_label.set_visible(False)
        gallery_box.append(self._empty_label)

        self._flow = Gtk.FlowBox(
            homogeneous=True,
            selection_mode=Gtk.SelectionMode.NONE,
            min_children_per_line=1,
            max_children_per_line=8,
            column_spacing=18,
            row_spacing=18,
            valign=Gtk.Align.START,
        )
        self._flow.set_margin_top(6)
        gallery_box.append(self._flow)

        load_box = Gtk.Box(spacing=12, halign=Gtk.Align.CENTER)
        self._load_more = Gtk.Button(label="Load More")
        self._load_more.add_css_class("pill")
        self._load_more.connect("clicked", self._on_load_more)
        self._load_more.set_visible(False)
        load_box.append(self._load_more)
        self._gallery_spinner = Gtk.Spinner()
        load_box.append(self._gallery_spinner)
        gallery_box.append(load_box)

        self._gallery_scroll.set_child(gallery_box)
        content.append(self._gallery_scroll)
        return content

    def _build_installed_view(self) -> Gtk.Widget:
        self._installed_stack = Gtk.Stack(
            transition_type=Gtk.StackTransitionType.CROSSFADE
        )

        self._installed_page = Adw.PreferencesPage()
        self._installed_groups: list[Adw.PreferencesGroup] = []
        self._installed_stack.add_named(self._installed_page, "list")

        empty = Adw.StatusPage(
            icon_name="folder-download-symbolic",
            title="No Themes Installed",
            description="Themes you install show up here, ready to apply or remove.",
        )
        browse_button = Gtk.Button(label="Browse Icon Packs", halign=Gtk.Align.CENTER)
        browse_button.add_css_class("pill")
        browse_button.add_css_class("suggested-action")
        browse_button.connect(
            "clicked", lambda *_: self._views.set_visible_child_name("browse")
        )
        empty.set_child(browse_button)
        self._installed_stack.add_named(empty, "empty")

        loading = Adw.Spinner()
        loading.set_size_request(32, 32)
        loading.set_halign(Gtk.Align.CENTER)
        loading.set_valign(Gtk.Align.CENTER)
        self._installed_stack.add_named(loading, "loading")
        self._installed_stack.set_visible_child_name("loading")
        return self._installed_stack

    def _build_progress_page(self) -> Gtk.Widget:
        box = Gtk.Box(
            orientation=Gtk.Orientation.VERTICAL, spacing=24, valign=Gtk.Align.CENTER
        )
        box.set_margin_top(36)
        box.set_margin_bottom(36)
        box.set_margin_start(24)
        box.set_margin_end(24)

        self._progress_label = Gtk.Label(label="Working…")
        self._progress_label.set_ellipsize(Pango.EllipsizeMode.END)
        box.append(self._progress_label)

        self._progress_bar = Gtk.ProgressBar()
        self._progress_bar.set_size_request(360, -1)
        box.append(self._progress_bar)

        cancel_button = Gtk.Button(label="Cancel")
        cancel_button.set_halign(Gtk.Align.CENTER)
        cancel_button.connect("clicked", self._on_cancel)
        box.append(cancel_button)
        return box

    def _build_review_page(self) -> Gtk.Widget:
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=18)
        box.set_margin_top(24)
        box.set_margin_bottom(24)
        box.set_margin_start(24)
        box.set_margin_end(24)

        self._review_title = Gtk.Label()
        self._review_title.add_css_class("title-3")
        self._review_title.set_halign(Gtk.Align.START)
        box.append(self._review_title)

        scrolled = Gtk.ScrolledWindow(vexpand=True)
        scrolled.set_policy(Gtk.PolicyType.NEVER, Gtk.PolicyType.AUTOMATIC)
        self._theme_list = Gtk.ListBox(selection_mode=Gtk.SelectionMode.NONE)
        self._theme_list.add_css_class("boxed-list")
        scrolled.set_child(self._theme_list)
        box.append(scrolled)

        apply_group = Adw.PreferencesGroup()
        self._apply_drop = Adw.ComboRow(
            title="After installing", subtitle="Apply one of these right away")
        apply_group.add(self._apply_drop)
        self._all_users_row = Adw.SwitchRow(
            title="Install for All Users",
            subtitle="Into /usr/share instead of your home folder (asks for an "
                     "administrator password)")
        self._all_users_row.set_visible(False)
        apply_group.add(self._all_users_row)
        box.append(apply_group)

        button_box = Gtk.Box(spacing=12, halign=Gtk.Align.END)
        start_over = Gtk.Button(label="Start Over")
        start_over.connect("clicked", lambda *_: self._show_home())
        button_box.append(start_over)
        install_button = Gtk.Button(label="Install")
        install_button.add_css_class("suggested-action")
        install_button.add_css_class("pill")
        install_button.connect("clicked", self._on_install)
        button_box.append(install_button)
        box.append(button_box)
        return box

    def _build_done_page(self) -> Gtk.Widget:
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=18)
        box.set_valign(Gtk.Align.CENTER)
        box.set_margin_top(36)
        box.set_margin_bottom(36)
        box.set_margin_start(24)
        box.set_margin_end(24)

        image = Gtk.Image.new_from_icon_name("object-select-symbolic")
        image.set_pixel_size(64)
        box.append(image)

        title = Gtk.Label(label="Installed!")
        title.add_css_class("title-1")
        box.append(title)

        subtitle = Gtk.Label(
            label="Apply it right here, or later from the Installed tab or GNOME Tweaks.\n"
            "If GNOME Tweaks is already open, close and reopen it to see new themes."
        )
        subtitle.add_css_class("dim-label")
        subtitle.set_wrap(True)
        box.append(subtitle)

        self._done_group = Adw.PreferencesGroup()
        box.append(self._done_group)

        button_box = Gtk.Box(spacing=12, halign=Gtk.Align.CENTER)
        tweaks_button = Gtk.Button(label="Open GNOME Tweaks")
        tweaks_button.connect("clicked", self._on_open_tweaks)
        button_box.append(tweaks_button)
        manage_button = Gtk.Button(label="Manage Installed")
        manage_button.connect("clicked", lambda *_: self._show_installed())
        button_box.append(manage_button)
        again_button = Gtk.Button(label="Install Another Pack")
        again_button.add_css_class("suggested-action")
        again_button.connect("clicked", lambda *_: self._show_home())
        button_box.append(again_button)
        box.append(button_box)
        return box

    # ------------------------------------------------------------- navigation

    def _show_home(self) -> None:
        self._discard_staging()
        self._themes = []
        self._rows = []
        self._stack.set_visible_child_name("gallery")

    def _show_installed(self) -> None:
        self._show_home()
        self._nav.pop_to_tag("root")   # leave any open detail page
        self._views.set_visible_child_name("installed")

    def _discard_staging(self) -> None:
        if self._staging is not None:
            import shutil

            shutil.rmtree(self._staging, ignore_errors=True)
            self._staging = None

    def _ensure_staging(self) -> Path:
        if self._staging is None:
            self._staging = core.new_staging_dir()
        return self._staging

    def _staging_part(self, name: str) -> Path:
        """A subfolder of the staging folder: downloads and the unpacked
        archive are kept apart, so a downloaded archive never ends up
        inside a theme whose files sit at the top of it."""
        part = self._ensure_staging() / name
        part.mkdir(exist_ok=True)
        return part

    def _set_status(self, text: str) -> None:
        self._progress_label.set_text(text)
        self._progress_bar.set_fraction(0.0)
        self._stack.set_visible_child_name("progress")

    def _toast(self, text: str) -> None:
        self._toast_overlay.add_toast(Adw.Toast.new(text))

    def _alert(self, title: str, message: str) -> None:
        dialog = Adw.AlertDialog.new(title, message)
        dialog.add_response("ok", "_OK")
        dialog.present(self)

    def _show_error(self, message: str) -> None:
        dialog = Adw.AlertDialog.new("Couldn't install", message)
        dialog.add_response("ok", "_OK")
        dialog.choose(self, None, None)
        if self._stack.get_visible_child_name() in ("progress", "review"):
            self._show_home()

    # ---------------------------------------------------------------- workers

    def _run(self, status: str, work, done, pulse: bool = False) -> None:
        """Run ``work(cancel)`` in a thread, then ``done(result)`` on the UI thread.

        ``pulse`` animates the progress bar for work that reports no
        progress (steps run as root)."""
        self._cancel = core.CancellationToken()
        token = self._cancel
        self._set_status(status)
        if pulse:
            def tick() -> bool:
                if self._cancel is not token or self._stack.get_visible_child_name() != "progress":
                    return False
                self._progress_bar.pulse()
                return True
            GLib.timeout_add(150, tick)

        def wrapper():
            try:
                result = work(token)
            except core.Cancelled:
                GLib.idle_add(self._show_home)
                return
            except core.InstallError as exc:
                # bind the text now: Python deletes ``exc`` when this
                # block ends, before the idle callback runs
                message = str(exc)
                GLib.idle_add(lambda: self._show_error(message) or False)
                return
            except Exception:
                # Cancelling deletes the staging folder while the worker
                # may still be writing into it; an error then is expected
                # and not something to bother the user with.
                if token.cancelled:
                    GLib.idle_add(self._show_home)
                    return
                log.exception("unexpected error")
                summary = "".join(traceback.format_exception_only(*sys.exc_info()[:2])).strip()
                message = f"Something went wrong: {summary}"
                GLib.idle_add(lambda: self._show_error(message))
                return
            # Cancelled after the work's last check: go home rather than
            # carry on to the next step.
            if token.cancelled:
                GLib.idle_add(self._show_home)
                return
            GLib.idle_add(lambda: done(result) or False)

        threading.Thread(target=wrapper, daemon=True).start()

    def _run_bg(self, work, done, on_error=None) -> None:
        """Like _run but without switching pages; errors become toasts
        (or go to ``on_error(message)``)."""
        report = on_error or self._toast

        def wrapper():
            try:
                result = work()
            except core.InstallError as exc:
                message = str(exc)
                GLib.idle_add(lambda: report(message) or False)
                return
            except Exception:
                log.exception("unexpected error")
                GLib.idle_add(lambda: self._toast("Something went wrong."))
                return
            GLib.idle_add(lambda: done(result) or False)

        threading.Thread(target=wrapper, daemon=True).start()

    def _progress_cb(self):
        """Throttled progress callback usable from the worker thread."""
        last_pct = [-1]

        def cb(done: int, total: int | None) -> None:
            pct = int(done * 100 / total) if total else -1
            if pct != last_pct[0]:
                last_pct[0] = pct
                GLib.idle_add(self._update_progress, done, total)

        return cb

    def _update_progress(self, done: int, total: int | None) -> bool:
        if total:
            self._progress_bar.set_fraction(min(done / total, 1.0))
        else:
            self._progress_bar.pulse()
        return False

    def _on_cancel(self, *_args) -> None:
        if self._cancel:
            self._cancel.cancel()

    def _on_close_request(self, *_args) -> bool:
        if self._cancel:
            self._cancel.cancel()
        self._discard_staging()
        if (self._pending_removals or self._removals_in_flight) and not self._closing:
            # Removals still in their undo window (or still being staged):
            # finish deleting them, with the window already gone, then
            # close for real.
            self._closing = True
            self.set_visible(False)

            waited = [0]

            def finish() -> bool:
                waited[0] += 1
                if self._removals_in_flight and waited[0] < 200:
                    return True   # a removal is still being staged: wait (10 s at most)
                removals = list(self._pending_removals)
                self._pending_removals.clear()

                def purge() -> None:
                    for removal in removals:
                        core.purge_removal(removal)
                    GLib.idle_add(self.destroy)

                threading.Thread(target=purge).start()
                return False

            GLib.timeout_add(50, finish)
            return True   # keep the window object alive until purged
        return False  # let the window close

    # ----------------------------------------------------------------- gallery

    def _on_search(self, *_args) -> None:
        self._reload_gallery()

    def _on_search_stopped(self, entry) -> None:
        if entry.get_text():
            entry.set_text("")
            self._reload_gallery()

    def _on_controls_changed(self, *_args) -> None:
        self._reload_gallery()

    def _on_load_more(self, *_args) -> None:
        self._load_gallery_page()

    def _reload_gallery(self, *_args) -> bool:
        self._gallery_gen += 1
        self._gallery_page = 0
        self._badges.clear()
        while child := self._flow.get_first_child():
            self._flow.remove(child)
        self._empty_label.set_visible(False)
        self._load_more.set_visible(False)
        self._load_gallery_page()
        return False

    def _load_gallery_page(self) -> None:
        # Only one load per view (no double "Load More"), but a new search
        # or category is a new view and always loads; stale replies are
        # dropped by generation in _on_gallery_page.
        if self._gallery_loading_gen == self._gallery_gen:
            return
        self._gallery_loading_gen = self._gallery_gen
        self._load_more.set_sensitive(False)
        self._load_more.set_label("Load More")
        self._empty_label.set_visible(False)
        self._gallery_spinner.start()

        category = CATEGORY_IDS[self._category_drop.get_selected()]
        sort = SORT_KEYS[self._sort_drop.get_selected()]
        search = self._search.get_text().strip() or None
        page = self._gallery_page
        generation = self._gallery_gen

        if category == FAVORITES:
            items = self._favorite_items(sort, search)
            self._on_gallery_page(items, generation)
            self._load_more.set_visible(False)
            if not items:
                self._empty_label.set_text(
                    "No favorites match." if search else
                    "No favorites yet — star a pack on its page to keep it here.")
                self._empty_label.set_visible(True)
            return

        def work():
            try:
                return core.list_products(category, sort, page, search=search)
            except core.InstallError:
                raise
            except Exception as exc:
                # Any failure ends in the error state with Try Again, never
                # a spinner that turns forever.
                log.exception("loading the gallery")
                raise core.InstallError(f"Couldn't load themes: {exc or type(exc).__name__}") from exc

        self._run_bg(work, lambda items: self._on_gallery_page(items, generation),
                     on_error=lambda msg: self._on_gallery_error(msg, generation))

    def _favorite_items(self, sort: str, search: str | None) -> list[core.ProductSummary]:
        items = library.load_favorites()   # most recently starred first
        if search:
            words = search.lower().split()
            items = [i for i in items
                     if all(w in f"{i.name} {i.author} {i.summary}".lower() for w in words)]
        if sort == "high":
            items.sort(key=lambda i: -i.score)
        elif sort == "new":
            items.sort(key=lambda i: i.changed, reverse=True)
        elif sort == "alpha":
            items.sort(key=lambda i: i.name.lower())
        return items

    def _on_gallery_error(self, message: str, generation: int) -> None:
        if generation != self._gallery_gen:
            return
        self._gallery_loading_gen = -1
        self._gallery_spinner.stop()
        if self._gallery_page == 0:
            self._empty_label.set_text(message)
            self._empty_label.set_visible(True)
        else:
            self._toast(message)
        self._load_more.set_label("Try Again")
        self._load_more.set_sensitive(True)
        self._load_more.set_visible(True)

    def _on_gallery_page(
        self, items: list[core.ProductSummary], generation: int
    ) -> None:
        if generation != self._gallery_gen:
            return  # a newer search/filter superseded this response
        self._gallery_loading_gen = -1
        self._gallery_spinner.stop()
        self._load_more.set_sensitive(True)
        if not items:
            self._empty_label.set_text("Nothing found.")
            self._empty_label.set_visible(self._gallery_page == 0)
            self._load_more.set_visible(False)
            return
        self._gallery_page += 1
        for item in items:
            self._flow.append(self._make_card(item))
        self._load_more.set_visible(len(items) >= core.PAGE_SIZE)

    def _make_card(self, item: core.ProductSummary) -> Gtk.Widget:
        content = Gtk.Box(orientation=Gtk.Orientation.VERTICAL)

        thumb = Thumbnail(CARD_W, CARD_H)
        overlay = Gtk.Overlay(child=thumb)
        badge = Gtk.Label(label="Installed", halign=Gtk.Align.END,
                          valign=Gtk.Align.START)
        badge.add_css_class("installed-badge")
        self._badges.setdefault(item.id, []).append(badge)
        self._set_badge(badge, item.id)
        overlay.add_overlay(badge)
        content.append(overlay)

        # max_width_chars=1 stops long names from widening the card; the
        # label still fills the card's width and ellipsizes.
        name = Gtk.Label(
            label=item.name, ellipsize=Pango.EllipsizeMode.END, xalign=0,
            max_width_chars=1, tooltip_text=item.name,
        )
        name.add_css_class("heading")
        name.add_css_class("pack-title")
        content.append(name)

        caption = Gtk.Label(
            label=f"★ {item.score}  ·  {core.human_count(item.downloads)} downloads",
            xalign=0, ellipsize=Pango.EllipsizeMode.END, max_width_chars=1,
        )
        caption.add_css_class("caption")
        caption.add_css_class("dim-label")
        caption.add_css_class("pack-meta")
        content.append(caption)

        button = Gtk.Button(child=content)
        button.add_css_class("card")
        button.add_css_class("pack-card")
        button.set_overflow(Gtk.Overflow.HIDDEN)
        button.set_halign(Gtk.Align.CENTER)
        button.set_valign(Gtk.Align.START)
        button.connect("clicked", lambda *_: self._show_product(item))
        self._loader.request(
            item.preview,
            lambda img: thumb.set_texture(img.texture, img.density),
            box=(CARD_W, CARD_H),
        )
        return button

    # -------------------------------------------------------- installed themes

    def _on_view_changed(self, *_args) -> None:
        if self._views.get_visible_child_name() == "installed":
            self._refresh_installed()

    def _refresh_installed(self, *_args) -> bool:
        """Re-scan installed themes in the background and update every view."""
        self._installed_gen += 1
        generation = self._installed_gen

        def work():
            records = core.load_records()
            ids = core.installed_product_ids(records)
            if SYSTEM_OK:
                ids |= system.product_ids()
            return (core.list_installed(), records, ids, core.current_appearance(),
                    self._read_system_state())

        def done(result) -> None:
            if generation != self._installed_gen:
                return
            themes, records, product_ids, appearance, system_state = result
            self._installed_ids = product_ids
            self._appearance = appearance
            self._installed_state = (themes, records, appearance, system_state)
            # packs no longer installed can't have updates
            self._updates = {k: v for k, v in self._updates.items() if k in product_ids}
            self._populate_installed(themes, records, appearance, system_state)
            self._update_badges()
            self._build_done()
            for updater in list(self._detail_updaters.values()):
                updater()
            if not self._updates_checked:
                self._check_updates()

        self._run_bg(work, done)
        return False

    def _check_updates(self) -> None:
        """Look for newer versions of installed packs (once per session,
        in the background; offline just means no badges)."""
        self._updates_checked = True

        def done(updates: dict) -> None:
            self._updates = {k: v for k, v in updates.items() if k in self._installed_ids}
            if self._updates and self._installed_state:
                self._populate_installed(*self._installed_state)
            self._update_badges()
            for updater in list(self._detail_updaters.values()):
                updater()

        self._run_bg(core.check_updates, done, on_error=lambda _msg: None)

    def _clear_installed_groups(self) -> None:
        for group in self._installed_groups:
            self._installed_page.remove(group)
        self._installed_groups = []

    def _add_installed_group(self, group: Adw.PreferencesGroup) -> None:
        self._installed_page.add(group)
        self._installed_groups.append(group)

    def _populate_installed(self, themes: list[core.InstalledTheme],
                            records: dict, appearance: core.Appearance,
                            system_state: dict | None = None) -> None:
        self._clear_installed_groups()
        self._add_installed_group(self._make_appearance_group(appearance, themes))
        self._add_installed_group(self._make_looks_group(appearance))
        if self._updates:
            self._add_installed_group(self._make_updates_group(records))

        sections = (
            ("Icon Themes", "~/.local/share/icons",
             [t for t in themes if "icons" in t.kinds]),
            ("Cursor Themes", "~/.local/share/icons",
             [t for t in themes if t.kinds == {"cursors"}]),
            ("GTK and Shell Themes", "~/.local/share/themes and ~/.themes",
             [t for t in themes if t.area == "themes"]),
        )
        for title, where, members in sections:
            if not members:
                continue
            group = Adw.PreferencesGroup(
                title=f"{title} ({len(members)})",
                description=f"In {where}. Themes that came with the system "
                            "can't be removed here.",
            )
            for family in core.group_families(members, records):
                group.add(self._make_family_row(family, appearance))
            self._add_installed_group(group)

        if not themes:
            group = Adw.PreferencesGroup(title="No Themes Installed Yet")
            row = Adw.ActionRow(use_markup=False, title="Find icons, cursors, GTK and Shell themes",
                                subtitle="Installed themes show up here, ready "
                                         "to apply or remove.")
            browse = Gtk.Button(label="Browse", valign=Gtk.Align.CENTER)
            browse.add_css_class("suggested-action")
            browse.connect("clicked",
                           lambda *_: self._views.set_visible_child_name("browse"))
            row.add_suffix(browse)
            group.add(row)
            self._add_installed_group(group)

        # whole-computer things come after your own themes
        if system_state is not None:
            self._add_installed_group(self._make_system_group(system_state, themes))
            if system_state.get("all_users"):
                self._add_installed_group(
                    self._make_all_users_group(system_state["all_users"], appearance))
        self._installed_stack.set_visible_child_name("list")

    # --- current appearance ---

    def _make_appearance_group(self, a: core.Appearance,
                               themes: list[core.InstalledTheme]) -> Adw.PreferencesGroup:
        group = Adw.PreferencesGroup(
            title="Current Appearance",
            description="Pick a theme for each part, or use Apply on any theme below.")

        def row(title: str, value: str) -> Adw.ActionRow:
            r = Adw.ActionRow(use_markup=False, title=title, subtitle=value)
            r.add_css_class("property")
            group.add(r)
            return r

        def choices(role: str) -> list[core.InstalledTheme]:
            if role == "icons":
                fits = [t for t in themes if "icons" in t.kinds]
            elif role == "cursors":
                fits = [t for t in themes if "cursors" in t.kinds]
            elif role == "gtk4":
                fits = [t for t in themes if "gtk" in t.kinds and core.theme_has_gtk4(t.path)]
            else:
                fits = [t for t in themes if role in t.kinds]
            unique = {t.dir_name: t for t in reversed(fits)}   # (~/.local wins)
            return sorted(unique.values(), key=lambda t: t.dir_name.casefold())

        self._add_mismatch_row(group, a, themes)
        self._add_chooser(group, "icons", "Icons", a.icons, choices("icons"))
        self._add_chooser(group, "cursors", "Cursor", a.cursors, choices("cursors"))
        self._add_chooser(group, "gtk", "GTK 3 Apps", a.gtk, choices("gtk"))
        self._add_chooser(group, "gtk4", "GTK 4 Apps", a.gtk4, choices("gtk4"),
                          default="Default (libadwaita)")

        if a.shell_status == "active":
            self._add_chooser(group, "shell", "Shell", a.shell, choices("shell"),
                              default="Default")
        elif a.shell_status in ("disabled", "error"):
            r = row("Shell", "Needs the User Themes extension, which is turned off"
                    if a.shell_status == "disabled" else
                    "The User Themes extension isn't working (error or out of date)")
            if a.shell_status == "disabled":
                b = Gtk.Button(label="Turn On", valign=Gtk.Align.CENTER)
                b.add_css_class("suggested-action")
                b.connect("clicked", lambda *_: self._run_bg(
                    core.enable_user_theme,
                    lambda _r: (self._toast("User Themes turned on"),
                                self._refresh_installed())))
                r.add_suffix(b)
        elif a.shell_status == "missing":
            r = row("Shell", "Shell themes need the User Themes extension")
            b = Gtk.Button(label="Get Extension", valign=Gtk.Align.CENTER)
            b.connect("clicked", lambda *_: self._open_uri(core.USER_THEME_URL))
            r.add_suffix(b)
        else:
            row("Shell", "Unavailable (GNOME Shell not reachable)")

        if flatpak_apps.available():
            group.add(self._make_flatpak_row())

        if not SYSTEM_OK:   # (outside the Flatpak, Boot and Login Screen does this)
            r = row("Login Screen", "Customize it with Login Manager Settings")
            b = Gtk.Button(label="Get App", valign=Gtk.Align.CENTER)
            b.set_tooltip_text("A Flathub app made for safely theming the GNOME login "
                               "screen (GDM)")
            b.connect("clicked", lambda *_: self._open_uri(
                "appstream:" + GDM_SETTINGS_ID, fallback=GDM_SETTINGS_URL))
            r.add_suffix(b)
        return group

    def _add_mismatch_row(self, group: Adw.PreferencesGroup, a: core.Appearance,
                          themes: list[core.InstalledTheme]) -> None:
        """A warning when apps won't all look alike (GTK 3 and GTK 4 on
        different themes, GTK 4 styles that don't load, Flatpak apps left
        out), with one Fix that applies the GTK theme everywhere."""
        shared = flatpak_apps.enabled() if flatpak_apps.available() else None
        problems = core.appearance_mismatches(a, themes, shared)
        if not problems:
            return
        gtk = "" if a.gtk in ("", "Adwaita") else a.gtk
        target = (next((t for t in themes if t.dir_name == gtk and "gtk" in t.kinds), None)
                  or next((t for t in themes if t.dir_name == a.gtk4 and "gtk" in t.kinds),
                          None))
        r = Adw.ActionRow(use_markup=False, title="Your Apps Don't All Match",
                          subtitle="\n".join("• " + p for p in problems))
        r.add_prefix(Gtk.Image(icon_name="dialog-warning-symbolic"))
        r.add_css_class("property")
        if target is not None:
            b = Gtk.Button(label="Fix", valign=Gtk.Align.CENTER)
            b.add_css_class("suggested-action")
            b.set_tooltip_text(f"Use “{target.dir_name}” for every app")
            b.connect("clicked", lambda *_: self._apply_everywhere(target))
            r.add_suffix(b)
        elif shared is False:
            b = Gtk.Button(label="Fix", valign=Gtk.Align.CENTER)
            b.add_css_class("suggested-action")
            b.connect("clicked", lambda *_: self._run_bg(
                _share_with_flatpak,
                lambda note: (self._toast((note or "Done") + " — restart them to see it"),
                              self._refresh_installed()),
                on_error=lambda msg: self._alert("Couldn't change Flatpak's settings", msg)))
            r.add_suffix(b)
        group.add(r)

    def _add_chooser(self, group: Adw.PreferencesGroup, role: str, title: str,
                     current: str, options: list[core.InstalledTheme],
                     default: str = "Adwaita (Default)") -> None:
        """A dropdown row that switches one part of the appearance: picking
        a theme applies it right away (with Undo)."""
        if role in ("icons", "cursors", "gtk") and current == "Adwaita":
            current = ""
        names = [t.dir_name for t in options]
        if role in ("icons", "cursors", "gtk"):
            names = [n for n in names if n != "Adwaita"]
        if current and current not in names:   # e.g. one that came with the system
            names.append(current)
        by_name = {t.dir_name: t for t in options}
        labels = [default] + names
        values = [""] + names

        r = Adw.ComboRow(use_markup=False, title=title,
                         model=Gtk.StringList.new(labels),
                         enable_search=len(labels) > 8)
        r.set_expression(Gtk.PropertyExpression.new(Gtk.StringObject, None, "string"))
        r.set_selected(values.index(current))
        if not names:
            r.set_subtitle("Install one from Browse to pick it here")

        def put_back() -> None:
            r.handler_block(handler)
            r.set_selected(values.index(current))
            r.handler_unblock(handler)

        def on_selected(*_args) -> None:
            value = values[r.get_selected()]
            if value == current:
                return
            if role == "gtk4" and value:
                self._confirm_gtk4(by_name[value], on_cancel=put_back)
                return
            def done(previous: dict) -> None:
                self._undo_toast(f"{ROLE_DONE[role]} set to “{value}”" if value else
                                 f"{ROLE_TITLE[role]} back to default"
                                 + (" — restart apps to see it" if role == "gtk4" else ""),
                                 previous)
                self._refresh_installed()

            def failed(message: str) -> None:
                put_back()
                self._alert("Couldn't apply the theme", message)

            self._run_bg(lambda: core.apply_roles({role: value}), done, on_error=failed)

        handler = r.connect("notify::selected", on_selected)
        group.add(r)

    def _undo_toast(self, text: str, previous: dict) -> None:
        """A toast with Undo, which puts back the appearance in ``previous``
        (what :func:`core.apply_roles` returned)."""
        toast = Adw.Toast.new(text)
        toast.set_use_markup(False)
        if previous:
            toast.set_button_label("_Undo")
            toast.set_timeout(10)

            def undo(*_args) -> None:
                def done(_result) -> None:
                    self._toast("Undone" + (" — restart apps to see it"
                                            if "gtk4" in previous else ""))
                    self._refresh_installed()

                self._run_bg(lambda: core.apply_roles(previous), done,
                             on_error=lambda msg: self._alert("Couldn't undo", msg))

            toast.connect("button-clicked", undo)
        self._toast_overlay.add_toast(toast)

    # --- Flatpak apps ---

    def _make_flatpak_row(self) -> Adw.SwitchRow:
        row = Adw.SwitchRow(
            title="Flatpak Apps",
            subtitle="Let Flatpak apps use your GTK theme and GTK 4 styles too "
                     "(they already get icons and cursors). Restart them to see it.",
        )
        row.set_active(flatpak_apps.enabled())
        busy = [False]

        def on_active(*_args) -> None:
            if busy[0]:
                return
            on = row.get_active()

            def failed(message: str) -> None:
                busy[0] = True
                row.set_active(not on)
                busy[0] = False
                self._alert("Couldn't change Flatpak's settings", message)

            self._run_bg(
                lambda: flatpak_apps.set_enabled(on),
                lambda _r: self._toast("Flatpak apps can now use your GTK theme — restart them"
                                       if on else "Flatpak apps are back to their own theme"),
                on_error=failed)

        row.connect("notify::active", on_active)
        return row

    # --- updates ---

    def _make_updates_group(self, records: dict) -> Adw.PreferencesGroup:
        n = len(self._updates)
        group = Adw.PreferencesGroup(
            title=f"Updates Available ({n})",
            description="These packs changed on gnome-look.org since you installed "
                        "them. Updating downloads them again and replaces the same "
                        "themes.",
        )
        if n > 1:
            all_button = Gtk.Button(label="Update All", valign=Gtk.Align.CENTER)
            all_button.add_css_class("suggested-action")
            all_button.connect("clicked", lambda *_: self._update_products(
                list(self._updates.values())))
            group.set_header_suffix(all_button)
        for product in sorted(self._updates.values(), key=lambda p: p.name.lower()):
            row = Adw.ActionRow(use_markup=False, title=product.name,
                                subtitle=f"Updated {product.changed[:10]}"
                                if product.changed else "")
            details = Gtk.Button(label="Details", valign=Gtk.Align.CENTER)
            details.add_css_class("flat")
            details.connect("clicked", lambda *_b, p=product:
                            self._show_product(core.summary_of(p)))
            row.add_suffix(details)
            update = Gtk.Button(label="Update", valign=Gtk.Align.CENTER)
            update.add_css_class("suggested-action")
            update.connect("clicked", lambda *_b, p=product: self._update_products([p]))
            row.add_suffix(update)
            group.add(row)
        return group

    def _update_products(self, products: list[core.Product]) -> None:
        """Download packs again and replace the themes installed from them."""
        if self._busy():
            return
        progress = self._progress_cb()

        def work(cancel):
            updated, missing = [], []
            for product in products:
                names = [core.path_for_key(k).name for k in core.themes_for_product(product.id)]
                if not names:
                    continue
                record = core.record_for_product(product.id)
                installed, gone = library.install_named_themes(
                    product.id, record.get("file", ""), names,
                    progress=progress, cancel=cancel)
                updated += installed
                missing += gone
            return updated, missing

        def done(result) -> None:
            updated, missing = result
            for product in products:
                self._updates.pop(product.id, None)
            self._show_installed()
            self._refresh_installed()
            text = f"Updated {len(updated)} theme{'s' if len(updated) != 1 else ''}"
            if missing:
                self._alert(text, "Not in the new version (left as they were): "
                            + ", ".join(missing))
            else:
                self._toast(text)

        label = products[0].name if len(products) == 1 else f"{len(products)} packs"
        self._run(f"Updating {label}…", work, done)

    # --- saved looks ---

    def _look_in_use(self, look: library.Look, a: core.Appearance) -> bool:
        current = {"icons": a.icons, "cursors": a.cursors, "gtk": a.gtk,
                   "gtk4": a.gtk4, "shell": a.shell}
        defaults = {"icons": "Adwaita", "cursors": "Adwaita", "gtk": "Adwaita"}
        return all((current[r] or defaults.get(r, "")) == (v or defaults.get(r, ""))
                   for r, v in look.roles.items()
                   if r != "shell" or a.shell_status == "active")

    def _make_looks_group(self, appearance: core.Appearance) -> Adw.PreferencesGroup:
        group = Adw.PreferencesGroup(
            title="Saved Looks",
            description="Switch your whole appearance in one click, or share it.",
        )
        buttons = Gtk.Box(spacing=6)
        save = Gtk.Button(label="Save Current…", valign=Gtk.Align.CENTER)
        save.add_css_class("flat")
        save.connect("clicked", lambda *_: self._save_look_dialog())
        buttons.append(save)
        import_button = Gtk.Button(label="Import…", valign=Gtk.Align.CENTER)
        import_button.add_css_class("flat")
        import_button.set_tooltip_text("Paste a look someone shared with you")
        import_button.connect("clicked", self._on_import_look)
        buttons.append(import_button)
        group.set_header_suffix(buttons)

        looks = library.load_looks()
        if not looks:
            group.add(Adw.ActionRow(
                use_markup=False, title="No saved looks yet",
                subtitle="Save what you're using now to come back to it later."))
        for look in looks:
            row = Adw.ActionRow(use_markup=False, title=look.name, subtitle=look.summary())
            if self._look_in_use(look, appearance):
                row.add_suffix(self._in_use_badge())
            else:
                apply_button = self._apply_pill()
                apply_button.connect("clicked", lambda *_b, x=look: self._apply_look(x))
                row.add_suffix(apply_button)
                row.set_activatable_widget(apply_button)
            row.add_suffix(self._menu_button([
                ("Copy Sharing Code", lambda x=look: self._share_look(x)),
                ("Delete", lambda x=look: self._delete_look(x)),
            ]))
            group.add(row)
        return group

    def _menu_button(self, items: list) -> Gtk.MenuButton:
        """A ⋮ button with a popover of plain actions.

        Each item is ``(label, callback)``, or ``(label, callback, style)``
        where style is "destructive"; a ``None`` callback shows the item
        greyed out, and a ``None`` item is a separator.
        """
        popover = Gtk.Popover()
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL)
        for entry in items:
            if entry is None:
                if box.get_first_child() is not None:
                    box.append(Gtk.Separator(margin_top=3, margin_bottom=3))
                continue
            label, callback, *style = entry
            item = Gtk.Button(label=label)
            item.add_css_class("flat")
            item.get_child().set_xalign(0)
            if "destructive" in style:
                item.add_css_class("error")
            if callback is None:
                item.set_sensitive(False)
            else:
                item.connect("clicked", lambda *_b, c=callback: (popover.popdown(), c()))
            box.append(item)
        popover.set_child(box)
        button = Gtk.MenuButton(icon_name="view-more-symbolic", popover=popover,
                                valign=Gtk.Align.CENTER)
        button.add_css_class("flat")
        button.set_tooltip_text("More")
        return button

    def _save_look_dialog(self) -> None:
        a = self._appearance
        suggestion = library.unique_look_name(
            " + ".join(dict.fromkeys(n for n in (a.gtk, a.icons) if n)) or "My Look")
        dialog = Adw.AlertDialog.new(
            "Save Current Look",
            "Saves the icon, cursor, GTK and Shell themes you're using now. "
            "A look with the same name is replaced.")
        group = Adw.PreferencesGroup()
        entry = Adw.EntryRow(title="Name")
        entry.set_text(suggestion)
        group.add(entry)
        dialog.set_extra_child(group)
        dialog.add_response("cancel", "_Cancel")
        dialog.add_response("save", "_Save")
        dialog.set_response_appearance("save", Adw.ResponseAppearance.SUGGESTED)
        dialog.set_default_response("save")
        dialog.set_close_response("cancel")
        entry.connect("entry-activated", lambda *_: (dialog.close(), on_response(dialog, "save")))

        def on_response(_dialog, response: str) -> None:
            if response != "save":
                return
            name = entry.get_text().strip()[:100] or suggestion

            def work():
                library.save_look(library.look_from_appearance(name, core.current_appearance()))

            self._run_bg(work, lambda _r: (self._toast(f"Saved “{name}”"),
                                           self._refresh_installed()))

        dialog.connect("response", on_response)
        dialog.present(self)

    def _delete_look(self, look: library.Look) -> None:
        library.delete_look(look.name)
        self._refresh_installed()
        toast = Adw.Toast.new(f"Deleted “{look.name}”")
        toast.set_use_markup(False)
        toast.set_button_label("_Undo")
        toast.connect("button-clicked", lambda *_: (library.save_look(look),
                                                    self._refresh_installed()))
        self._toast_overlay.add_toast(toast)

    def _share_look(self, look: library.Look) -> None:
        code = library.encode_look(look)
        self.get_clipboard().set(code)
        unknown = sorted({look.roles[r] for r, k in look.theme_keys().items()
                          if k not in look.sources
                          and look.roles[r] not in library._BUILTIN.get(r, ())})
        body = ("The sharing code is on the clipboard. Whoever imports it (menu ▸ "
                "Import a shared look…) gets the same themes, downloaded from "
                "gnome-look.org.\n\n" + code)
        if unknown:
            body += ("\n\nNot from gnome-look.org, so they'll need these already: "
                     + ", ".join(unknown))
        dialog = Adw.AlertDialog.new(f"Share “{look.name}”", body)
        dialog.set_body_use_markup(False)
        dialog.add_response("ok", "_OK")
        dialog.present(self)

    def _on_import_look(self, *_args) -> None:
        dialog = Adw.AlertDialog.new("Import a Look",
                                     "Paste a sharing code (it starts with “looky1-”).")
        group = Adw.PreferencesGroup()
        entry = Adw.EntryRow(title="Sharing code")
        group.add(entry)
        dialog.set_extra_child(group)
        dialog.add_response("cancel", "_Cancel")
        dialog.add_response("import", "_Continue")
        dialog.set_response_appearance("import", Adw.ResponseAppearance.SUGGESTED)
        dialog.set_default_response("import")
        dialog.set_close_response("cancel")
        entry.connect("entry-activated",
                      lambda *_: (dialog.close(), self._import_code(entry.get_text())))
        dialog.connect("response", lambda _d, r: r == "import"
                       and self._import_code(entry.get_text()))
        dialog.present(self)

    def _import_code(self, code: str) -> None:
        try:
            look = library.decode_look(code)
        except core.InstallError as exc:
            self._alert("Couldn't import", str(exc))
            return
        self._run_bg(lambda: library.look_needs(look),
                     lambda needs: self._confirm_import(look, needs))

    def _confirm_import(self, look: library.Look, needs: library.LookNeeds) -> None:
        body = look.summary()
        if needs.downloads:
            n = needs.theme_count
            body += (f"\n\n{n} theme{'s' if n != 1 else ''} will be downloaded from "
                     "gnome-look.org: " + ", ".join(
                         d[1] or f"pack {d[0]}" for d in needs.downloads) + ".")
        if needs.unknown:
            body += ("\n\nNot installed, and not from gnome-look.org (install them "
                     "yourself): " + ", ".join(needs.unknown) + ".")
        dialog = Adw.AlertDialog.new(f"Import “{look.name}”?", body)
        dialog.set_body_use_markup(False)
        dialog.add_response("cancel", "_Cancel")
        dialog.add_response("save", "_Save Only")
        dialog.add_response("apply", "Save and _Apply")
        dialog.set_response_appearance("apply", Adw.ResponseAppearance.SUGGESTED)
        dialog.set_default_response("apply")
        dialog.set_close_response("cancel")

        def on_response(_dialog, response: str) -> None:
            if response not in ("save", "apply"):
                return
            saved = dataclasses.replace(look, name=library.unique_look_name(look.name))
            library.save_look(saved)
            self._refresh_installed()
            if response == "apply":
                self._apply_look(saved, needs)
            else:
                self._toast(f"Saved “{saved.name}”")

        dialog.connect("response", on_response)
        dialog.present(self)

    def _apply_look(self, look: library.Look, needs: library.LookNeeds | None = None) -> None:
        if needs is None:
            self._run_bg(lambda: library.look_needs(look),
                         lambda n: self._apply_look(look, n))
            return

        def applied(previous: dict) -> None:
            text = f"Switched to “{look.name}”"
            if needs.unknown:
                text += " (missing: " + ", ".join(needs.unknown) + ")"
            self._undo_toast(text, previous)
            self._refresh_installed()

        if not needs.downloads:
            self._run_bg(lambda: core.apply_roles(library.applicable_roles(look)), applied,
                         on_error=lambda msg: self._alert("Couldn't apply the look", msg))
            return
        if self._busy():
            return
        progress = self._progress_cb()

        def work(cancel):
            missing = []
            for product_id, _name, file_name, names in needs.downloads:
                _installed, gone = library.install_named_themes(
                    product_id, file_name, names, progress=progress, cancel=cancel)
                missing += gone
            try:
                return core.apply_roles(library.applicable_roles(look)), missing, None
            except core.InstallError as exc:
                return {}, missing, str(exc)

        def done(result) -> None:
            previous, missing, error = result
            self._show_installed()
            if error:
                self._alert("Installed, but couldn't apply the look", error)
            elif missing:
                self._alert(f"Switched to “{look.name}”",
                            "These weren't in their packs any more: " + ", ".join(missing))
                self._refresh_installed()
            else:
                applied(previous)

        self._run(f"Getting the themes for “{look.name}”…", work, done)

    # --- boot menu, boot splash, login screen, all users (need root) ---

    def _read_system_state(self) -> dict:
        """What's in use for boot and login (read without root).  Runs in
        a worker thread."""
        if not SYSTEM_OK:
            return {}
        return {
            "grub": system.grub_current(), "grub_restore": system.grub_restorable(),
            "grub_themes": system.grub_themes(),
            "plymouth": system.plymouth_current(), "plymouth_themes": system.plymouth_themes(),
            "plymouth_restore": system.plymouth_restorable(),
            "gdm": system.gdm_state(), "all_users": system.all_users_themes(),
            "missing": system.missing_tools(),
        }

    def _system_action(self, ops: list[dict], status: str, done_text: str,
                       after=None) -> None:
        """Run steps as root (password prompt), on the progress page;
        then ``after()`` if they all worked."""
        if self._busy():
            return

        def done(_result) -> None:
            if after is not None:
                after()
            self._show_installed()
            self._toast(done_text)
            self._refresh_installed()

        self._run(status, lambda cancel: system.run_plan(ops), done, pulse=True)

    def _browse_category(self, category_id: str) -> None:
        self._category_drop.set_selected(CATEGORY_IDS.index(category_id))
        self._views.set_visible_child_name("browse")

    def _make_system_group(self, state: dict,
                           themes: list[core.InstalledTheme]) -> Adw.PreferencesGroup:
        group = Adw.PreferencesGroup(
            title="Boot and Login Screen",
            description="For the whole computer: changes ask for an administrator "
                        "password, and each can be restored.")
        if not SYSTEM_OK:
            row = Adw.ActionRow(
                use_markup=False, title="Boot menu, boot splash and login screen themes",
                subtitle="These need an administrator password, which an app in the "
                         "Flatpak sandbox can't ask for. Install Looky's .rpm or .deb "
                         "package (or run it from source) to use them.")
            button = Gtk.Button(label="How", valign=Gtk.Align.CENTER)
            button.connect("clicked", lambda *_: self._open_uri(
                "https://github.com/brent-holden/looky#boot-and-login-screen-themes"))
            row.add_suffix(button)
            group.add(row)
            return group

        if state.get("missing"):
            group.add(Adw.ActionRow(use_markup=False, title="Some tools are missing",
                                    subtitle="Not installed: " + ", ".join(state["missing"])))

        def badge() -> Gtk.Widget:
            label = Gtk.Label(label="In Use", valign=Gtk.Align.CENTER)
            label.add_css_class("in-use-badge")
            return label

        def flat(label: str, callback, tooltip: str = "") -> Gtk.Button:
            button = Gtk.Button(label=label, valign=Gtk.Align.CENTER)
            button.add_css_class("flat")
            if tooltip:
                button.set_tooltip_text(tooltip)
            button.connect("clicked", lambda *_: callback())
            return button

        def trash(callback, tooltip: str, sensitive: bool = True) -> Gtk.Button:
            button = Gtk.Button(icon_name="user-trash-symbolic", valign=Gtk.Align.CENTER)
            button.add_css_class("flat")
            button.set_tooltip_text(tooltip)
            button.set_sensitive(sensitive)
            button.connect("clicked", lambda *_: callback())
            return button

        def browse_row(text: str, category: str) -> Adw.ActionRow:
            row = Adw.ActionRow(use_markup=False, title=text)
            row.add_suffix(flat("Browse", lambda: self._browse_category(category)))
            return row

        # GRUB
        grub = Adw.ExpanderRow(use_markup=False, title="Boot Menu (GRUB)",
                               subtitle=state["grub"] or "No theme")
        if state["grub_restore"]:
            grub.add_suffix(flat("Restore", lambda: self._system_action(
                [{"op": "grub-restore"}], "Restoring the boot menu settings…",
                "Boot menu settings restored"),
                "Put back the GRUB settings from before Looky changed them"))
        for name in state["grub_themes"]:
            row = Adw.ActionRow(use_markup=False, title=name)
            in_use = name == state["grub"]
            if in_use:
                row.add_suffix(badge())
            else:
                row.add_suffix(flat("Apply", lambda n=name: self._confirm_grub(n)))
            row.add_suffix(trash(lambda n=name: self._system_action(
                [{"op": "remove", "kind": "grub", "name": n}], f"Removing {n}…",
                f"Removed {n}", after=lambda: system.forget(f"grub/{n}")),
                "In use — restore the default first" if in_use else f"Remove {name}",
                not in_use))
            grub.add_row(row)
        grub.add_row(browse_row("Find GRUB themes on gnome-look.org", "109"))
        group.add(grub)

        # Plymouth
        splash = Adw.ExpanderRow(use_markup=False, title="Boot Splash (Plymouth)",
                                 subtitle=state["plymouth"] or "Unknown")
        if state["plymouth_restore"]:
            splash.add_suffix(flat("Restore", lambda: self._system_action(
                [{"op": "plymouth-restore"}],
                "Restoring the boot splash… (rebuilding the boot files can take a minute)",
                "Boot splash restored"), "Go back to the splash from before Looky"))
        for name, ours in state["plymouth_themes"]:
            row = Adw.ActionRow(use_markup=False, title=name,
                                subtitle="installed by Looky" if ours else "")
            in_use = name == state["plymouth"]
            if in_use:
                row.add_suffix(badge())
            else:
                row.add_suffix(flat("Apply", lambda n=name: self._system_action(
                    [{"op": "plymouth-apply", "name": n}],
                    f"Setting the boot splash to {n}… (rebuilding the boot files can take "
                    "a minute)", f"Boot splash set to {n} — you'll see it next boot")))
            if ours:
                row.add_suffix(trash(lambda n=name: self._system_action(
                    [{"op": "remove", "kind": "plymouth", "name": n}], f"Removing {n}…",
                    f"Removed {n}"), "In use — switch first" if in_use else f"Remove {name}",
                    not in_use))
            splash.add_row(row)
        splash.add_row(browse_row("Find boot splash themes on gnome-look.org", "108"))
        group.add(splash)

        # GDM
        gdm_state: system.GdmState = state["gdm"]
        if gdm_state.theme and gdm_state.replaced:
            subtitle = f"GNOME's own (a GNOME update replaced “{gdm_state.theme}”)"
        else:
            subtitle = gdm_state.theme or "GNOME's own"
        gdm = Adw.ExpanderRow(use_markup=False, title="Login Screen (GDM)", subtitle=subtitle)
        if gdm_state.theme:
            gdm.add_suffix(flat("Restore", lambda: self._system_action(
                [{"op": "gdm-restore"}], "Restoring the login screen…",
                "Login screen restored — you'll see it after logging out"),
                "Back to GNOME's own login screen"))
        gdm.add_row(Adw.ActionRow(
            use_markup=False, title="Uses a Shell theme",
            subtitle="This also becomes the default Shell look for anyone who hasn't "
                     "picked a Shell theme. Shows after logging out; a GNOME update "
                     "puts GNOME's own back (apply it again then)."))
        shells = [t for t in themes if "shell" in t.kinds] + [
            t for t in state.get("all_users", []) if "shell" in t.kinds]
        for theme in shells:
            row = Adw.ActionRow(use_markup=False, title=theme.dir_name)
            if gdm_state.theme == theme.dir_name and not gdm_state.replaced:
                row.add_suffix(badge())
            else:
                row.add_suffix(flat("Use", lambda t=theme: self._confirm_gdm(t)))
            gdm.add_row(row)
        if not shells:
            gdm.add_row(browse_row("No Shell themes installed yet", "134"))
        group.add(gdm)
        return group

    def _confirm_grub(self, name: str) -> None:
        dialog = Adw.AlertDialog.new(
            f"Use “{name}” for the Boot Menu?",
            "Looky saves your GRUB settings first, then sets the theme, switches the "
            "boot menu to graphics mode, makes sure the menu is shown at startup, "
            "and regenerates GRUB's configuration. Restore puts everything back.")
        dialog.add_response("cancel", "_Cancel")
        dialog.add_response("apply", "_Apply")
        dialog.set_response_appearance("apply", Adw.ResponseAppearance.SUGGESTED)
        dialog.set_close_response("cancel")
        dialog.connect("response", lambda _d, r: r == "apply" and self._system_action(
            [{"op": "grub-apply", "name": name}], f"Setting the boot menu theme to {name}…",
            f"Boot menu theme set to {name} — you'll see it next boot"))
        dialog.present(self)

    def _confirm_gdm(self, theme: core.InstalledTheme) -> None:
        dialog = Adw.AlertDialog.new(
            f"Use “{theme.dir_name}” for the Login Screen?",
            "Looky keeps a copy of GNOME's login screen theme and builds a new one "
            f"from “{theme.dir_name}”. It also becomes the default Shell look for anyone "
            "who hasn't chosen a Shell theme.\n\nYou'll see it after logging out. A "
            "theme made for an older GNOME may look wrong — Restore puts GNOME's own "
            "back. A GNOME update also puts GNOME's own back.")
        dialog.add_response("cancel", "_Cancel")
        dialog.add_response("apply", "_Use for Login Screen")
        dialog.set_response_appearance("apply", Adw.ResponseAppearance.SUGGESTED)
        dialog.set_close_response("cancel")
        dialog.connect("response", lambda _d, r: r == "apply" and self._system_action(
            [{"op": "gdm-apply", "src": str(theme.path), "name": theme.dir_name}],
            "Building the login screen theme…",
            f"Login screen uses “{theme.dir_name}” — you'll see it after logging out"))
        dialog.present(self)

    def _make_all_users_group(self, themes: list[core.InstalledTheme],
                              appearance: core.Appearance) -> Adw.PreferencesGroup:
        group = Adw.PreferencesGroup(
            title=f"Installed for All Users ({len(themes)})",
            description="In /usr/share, installed by Looky. Removing asks for an "
                        "administrator password.")
        for theme in themes:
            used = appearance.uses(theme)
            row = Adw.ActionRow(use_markup=False, title=theme.dir_name,
                                subtitle=" + ".join(core.KIND_LABELS[k] for k in core.KIND_ORDER
                                                    if k in theme.kinds))
            remove = (("Remove (In Use)", None, "destructive") if used else
                      ("Remove for All Users…", lambda t=theme: self._system_action(
                          [{"op": "remove", "kind": t.area, "name": t.dir_name}],
                          f"Removing {t.dir_name}…", f"Removed {t.dir_name}",
                          after=lambda: system.forget(f"{t.area}/{t.dir_name}")),
                       "destructive"))
            self._add_theme_actions(row, theme, used, [remove])
            group.add(row)
        return group

    # --- linking themes installed some other way to their pack ---

    def _open_product_id(self, product_id: str) -> None:
        self._run_bg(lambda: core.fetch_product(product_id),
                     lambda product: self._show_product(core.summary_of(product)))

    def _family_items(self, family: core.ThemeFamily) -> list:
        """The pack-related ⋮ menu items for a family."""
        keys = [t.key for t in family.themes if not t.legacy]
        items = []
        if family.product_id:
            items.append(("Show Pack", lambda: self._open_product_id(family.product_id)))
            if family.product_id in self._updates:
                items.append(("Update", lambda: self._update_products(
                    [self._updates[family.product_id]])))
            items.append(("Unlink from Pack", lambda: self._run_bg(
                lambda: core.unlink_themes([t.key for t in family.themes]),
                lambda _r: self._refresh_installed())))
        elif keys:
            items.append(("Find Its Pack on gnome-look.org…",
                          lambda: self._link_dialog(family)))
        return items

    def _link_dialog(self, family: core.ThemeFamily) -> None:
        keys = [t.key for t in family.themes if not t.legacy]
        kinds = set().union(*(t.kinds for t in family.themes))
        categories = list(dict.fromkeys(c for k in ("icons", "cursors", "gtk", "shell")
                                        if k in kinds for c in KIND_CATEGORIES[k]))
        dialog = Adw.Dialog(title=f"Find the Pack for {family.title}",
                            content_width=520, content_height=560)
        view = Adw.ToolbarView()
        view.add_top_bar(Adw.HeaderBar())
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=12)
        box.set_margin_top(6)
        box.set_margin_bottom(18)
        box.set_margin_start(18)
        box.set_margin_end(18)
        hint = Gtk.Label(
            label="Linking lets Looky show the pack's page and tell you about updates.",
            wrap=True, xalign=0)
        hint.add_css_class("dim-label")
        box.append(hint)
        search = Gtk.SearchEntry(text=family.title)
        box.append(search)
        results = Gtk.ListBox(selection_mode=Gtk.SelectionMode.NONE, valign=Gtk.Align.START)
        results.add_css_class("boxed-list")
        status = Gtk.Label(label="Searching…")
        status.add_css_class("dim-label")
        box.append(status)
        scrolled = Gtk.ScrolledWindow(vexpand=True, child=results)
        scrolled.set_policy(Gtk.PolicyType.NEVER, Gtk.PolicyType.AUTOMATIC)
        box.append(scrolled)
        view.set_content(box)
        dialog.set_child(view)
        generation = [0]

        def link(item: core.ProductSummary) -> None:
            def done(_r) -> None:
                dialog.close()
                self._toast(f"Linked {family.title} to “{item.name}”")
                self._updates_checked = False   # look for its updates too
                self._refresh_installed()

            self._run_bg(lambda: core.link_themes(keys, item.id, item.name), done,
                         on_error=lambda msg: self._alert("Couldn't link", msg))

        def show(items: list[core.ProductSummary], gen: int) -> None:
            if gen != generation[0]:
                return
            while row := results.get_first_child():
                results.remove(row)
            status.set_visible(not items)
            status.set_text("Nothing found — try fewer or other words.")
            for item in items:
                row = Adw.ActionRow(
                    use_markup=False, title=item.name,
                    subtitle=f"★ {item.score} · {core.human_count(item.downloads)} downloads")
                thumb = Thumbnail(72, 44, mode="cover")
                thumb.set_valign(Gtk.Align.CENTER)
                row.add_prefix(thumb)
                self._loader.request(item.preview, lambda img, t=thumb:
                                     t.set_texture(img.texture, img.density), box=(72, 44))
                button = Gtk.Button(label="Link", valign=Gtk.Align.CENTER)
                button.connect("clicked", lambda *_b, i=item: link(i))
                row.add_suffix(button)
                results.append(row)

        def run_search(*_args) -> None:
            query = search.get_text().strip()
            if not query:
                return
            generation[0] += 1
            gen = generation[0]
            status.set_text("Searching…")
            status.set_visible(True)

            def work():
                seen, items = set(), []
                for category in categories:
                    for item in core.list_products(category, "high", 0, pagesize=12,
                                                   search=query):
                        if item.id not in seen:
                            seen.add(item.id)
                            items.append(item)
                return items

            def failed(message: str) -> None:
                if gen == generation[0]:
                    status.set_text(message)

            self._run_bg(work, lambda items: show(items, gen), on_error=failed)

        search.connect("activate", run_search)
        dialog.present(self)
        run_search()

    def _open_uri(self, uri: str, fallback: str | None = None) -> None:
        def finished(launcher, result) -> None:
            try:
                launcher.launch_finish(result)
            except GLib.Error:
                if fallback:
                    self._open_uri(fallback)
                else:
                    self._toast("Couldn't open the link")

        Gtk.UriLauncher.new(uri).launch(self, None, finished)

    # --- theme rows ---

    def _apply_pill(self, label: str = "Apply") -> Gtk.Button:
        button = Gtk.Button(label=label, valign=Gtk.Align.CENTER)
        button.add_css_class("apply-pill")
        return button

    def _in_use_badge(self) -> Gtk.Widget:
        box = Gtk.Box(spacing=4, valign=Gtk.Align.CENTER)
        box.add_css_class("in-use-badge")
        box.append(Gtk.Image(icon_name="object-select-symbolic"))
        box.append(Gtk.Label(label="In Use"))
        return box

    def _primary_roles(self, theme: core.InstalledTheme) -> list[str]:
        """What Apply does for a theme, by the section it's listed in:
        icon themes become the icon theme, cursor themes the cursor, and
        GTK/Shell themes take over both GTK 3 apps and the Shell."""
        if "icons" in theme.kinds:
            return ["icons"]
        if theme.kinds == {"cursors"}:
            return ["cursors"]
        roles = []
        if "gtk" in theme.kinds:
            roles.append("gtk")
            if core.theme_has_gtk4(theme.path):
                roles.append("gtk4")
        if "shell" in theme.kinds and self._appearance.shell_status == "active":
            roles.append("shell")
        return roles

    def _fully_in_use(self, theme: core.InstalledTheme, used: set[str]) -> bool:
        primary = self._primary_roles(theme)
        return bool(used) and all(r in used for r in primary)

    def _apply_primary(self, theme: core.InstalledTheme) -> None:
        roles = self._primary_roles(theme)
        if "gtk" in theme.kinds:
            self._apply_everywhere(theme)
            return
        if len(roles) == 1:
            self._apply_role(roles[0], theme)
            return
        names = [ROLE_SHORT[r] for r in roles]

        def done(previous: dict) -> None:
            self._undo_toast(f"{' and '.join(names)} now use “{theme.dir_name}”", previous)
            self._refresh_installed()

        self._run_bg(lambda: core.apply_roles({r: theme.dir_name for r in roles}), done,
                     on_error=lambda msg: self._alert("Couldn't apply the theme", msg))

    def _apply_everywhere(self, theme: core.InstalledTheme) -> None:
        """A GTK theme on every app: GTK 3 and Electron apps, GTK 4 apps,
        the Shell (if the theme has one), the matching light/dark
        preference, and Flatpak apps.  One Undo puts the settings back."""
        shell_active = self._appearance.shell_status == "active"

        def work():
            previous = core.apply_roles(core.everywhere_roles(theme, shell_active))
            return previous, _share_with_flatpak()

        def done(result) -> None:
            previous, flatpak_note = result
            text = f"“{theme.dir_name}” is now used everywhere — restart open apps to see it"
            if flatpak_note:
                text += f" ({flatpak_note})"
            self._undo_toast(text, previous)
            self._refresh_installed()

        self._run_bg(work, done,
                     on_error=lambda msg: self._alert("Couldn't apply the theme", msg))

    def _remove_items(self, removable: list[core.InstalledTheme],
                      used: list[core.InstalledTheme], title: str) -> list:
        if not removable:
            return [("Remove (In Use)", None, "destructive")]
        if len(removable) == 1 and not used:
            theme = removable[0]
            return [("Remove", lambda: self._remove_themes([theme.path], theme.dir_name),
                     "destructive")]
        label = (f"Remove All {len(removable)}…" if not used
                 else f"Remove {len(removable)} Unused…")
        return [(label, lambda: self._confirm_remove(
            [t.path for t in removable], title, keep=[t.dir_name for t in used]),
            "destructive")]

    def _make_family_row(self, family: core.ThemeFamily,
                         appearance: core.Appearance) -> Gtk.Widget:
        if len(family.themes) == 1:
            return self._make_theme_row(family.themes[0], appearance,
                                        title=family.title, family=family)
        used = [t for t in family.themes if appearance.uses(t) or appearance.needed_by(t)]
        expander = Adw.ExpanderRow(use_markup=False, title=family.title)
        subtitle = f"{len(family.themes)} variants"
        if used:
            subtitle += " · in use: " + ", ".join(t.dir_name for t in used)
        expander.set_subtitle(subtitle)

        # (Not the ones the theme in use inherits from or links into.)
        removable = [t for t in family.themes if not appearance.uses(t) and not appearance.needed_by(t)]
        items = self._family_items(family) + [None] + self._remove_items(
            removable, used, family.title)
        # (an expander row shows suffixes in reverse order: the menu goes
        # first so it ends up last, like on the other rows)
        expander.add_suffix(self._menu_button(items))
        picker = self._variant_picker(family, appearance)
        if picker is not None:
            expander.add_suffix(picker)
        if family.product_id in self._updates:
            expander.add_suffix(self._update_badge())
        for theme in family.themes:
            expander.add_row(self._make_theme_row(theme, appearance))
        return expander

    def _variant_picker(self, family: core.ThemeFamily,
                        appearance: core.Appearance) -> Gtk.Widget | None:
        """Apply ▾ on a family: pick which variant to use, without having
        to open the family first."""
        variants = [t for t in family.themes if self._primary_roles(t)]
        if not variants:
            return None
        popover = Gtk.Popover()
        popover.add_css_class("menu")
        listbox = Gtk.ListBox(selection_mode=Gtk.SelectionMode.NONE)
        listbox.add_css_class("navigation-sidebar")
        listbox.add_css_class("variant-list")
        for theme in variants:
            box = Gtk.Box(spacing=12)
            box.append(Gtk.Label(label=theme.dir_name, xalign=0, hexpand=True))
            check = Gtk.Image(icon_name="object-select-symbolic")
            check.set_opacity(1 if self._fully_in_use(theme, appearance.uses(theme)) else 0)
            box.append(check)
            row = Gtk.ListBoxRow(child=box)
            row.theme = theme
            listbox.append(row)

        def on_activated(_listbox, row) -> None:
            popover.popdown()
            if not self._fully_in_use(row.theme, self._appearance.uses(row.theme)):
                self._apply_primary(row.theme)

        listbox.connect("row-activated", on_activated)
        scroller = Gtk.ScrolledWindow(child=listbox, propagate_natural_height=True,
                                      max_content_height=360,
                                      hscrollbar_policy=Gtk.PolicyType.NEVER)
        popover.set_child(scroller)
        button = Gtk.MenuButton(popover=popover, valign=Gtk.Align.CENTER,
                                always_show_arrow=True, label="Apply")
        button.add_css_class("apply-pill")
        button.set_tooltip_text("Choose a variant to use")
        return button

    def _update_badge(self) -> Gtk.Widget:
        badge = Gtk.Label(label="Update", valign=Gtk.Align.CENTER)
        badge.add_css_class("update-badge")
        badge.set_tooltip_text("A newer version is on gnome-look.org")
        return badge

    def _make_theme_row(self, theme: core.InstalledTheme, appearance: core.Appearance,
                        title: str | None = None,
                        family: core.ThemeFamily | None = None) -> Adw.ActionRow:
        row = Adw.ActionRow(use_markup=False, title=title or theme.dir_name)
        used = appearance.uses(theme)
        details = []
        if theme.display_name not in (title or theme.dir_name, theme.dir_name):
            details.append(theme.display_name)
        if theme.kinds != {"icons"}:
            details.append(" + ".join(core.KIND_LABELS[k] for k in
                                      ("icons", "cursors", "gtk", "shell")
                                      if k in theme.kinds))
        if theme.legacy:
            details.append("in ~/.themes")
        if used:
            details.append("used for " + ", ".join(ROLE_SHORT[r] for r in ROLE_ORDER
                                                   if r in used))
        row.set_subtitle(" · ".join(details))

        if family is not None and family.product_id in self._updates:
            row.add_suffix(self._update_badge())
        extra = self._family_items(family) if family is not None else []
        needed = used or appearance.needed_by(theme)
        extra += [None] + self._remove_items([] if needed else [theme],
                                             [theme] if needed else [], theme.dir_name)
        self._add_theme_actions(row, theme, used, extra)
        return row

    def _add_theme_actions(self, row: Adw.ActionRow, theme: core.InstalledTheme,
                           used: set[str], extra: list | None = None,
                           suggested: bool = False) -> None:
        """One obvious Apply (or In Use) on the row — clicking the row does
        it too — and a ⋮ menu with everything else the theme can do."""
        primary = self._primary_roles(theme)
        if self._fully_in_use(theme, used):
            row.add_suffix(self._in_use_badge())
        elif primary:
            if suggested:
                apply_button = Gtk.Button(label="Apply", valign=Gtk.Align.CENTER)
                apply_button.add_css_class("suggested-action")
            else:
                apply_button = self._apply_pill()
            apply_button.set_tooltip_text(APPLY_TIPS.get(tuple(primary), ""))
            apply_button.connect("clicked", lambda *_: self._apply_primary(theme))
            row.add_suffix(apply_button)
            row.set_activatable_widget(apply_button)
        items = [(ROLE_LABELS[r], lambda r=r: self._apply_role(r, theme))
                 for r in self._roles_for(theme) if r not in primary and r not in used]
        items += [None] + (extra or [])
        if any(item is not None for item in items):
            row.add_suffix(self._menu_button(items))

    # --- applying ---

    def _roles_for(self, theme: core.InstalledTheme) -> list[str]:
        roles = [k for k in ("icons", "cursors", "gtk") if k in theme.kinds]
        if "gtk" in theme.kinds and core.theme_has_gtk4(theme.path):
            roles.append("gtk4")
        if "shell" in theme.kinds:
            roles.append("shell")
            if SYSTEM_OK:
                roles.append("gdm")
        return roles

    def _apply_role(self, role: str, theme: core.InstalledTheme) -> None:
        if role == "gtk4":
            self._confirm_gtk4(theme)
            return
        if role == "gdm":
            self._confirm_gdm(theme)
            return

        def done(previous: dict) -> None:
            self._undo_toast(f"{ROLE_DONE[role]} set to “{theme.dir_name}”", previous)
            self._refresh_installed()

        self._run_bg(lambda: core.apply_roles({role: theme.dir_name}), done,
                     on_error=lambda msg: self._alert("Couldn't apply the theme", msg))

    def _confirm_gtk4(self, theme: core.InstalledTheme, on_cancel=None) -> None:
        body = (
            "Modern GNOME apps (libadwaita) ignore the GTK theme setting. This "
            f"copies “{theme.dir_name}”’s GTK 4 styles into ~/.config/gtk-4.0 "
            "so they follow it too.\n\n"
            "• Anything already there is backed up — put it back any time "
            "with Current Appearance ▸ GTK 4 Apps ▸ Default.\n"
            "• Some apps may look broken; that's the theme, not the app.\n"
            "• Restart open apps to see it. Flatpak apps follow it once "
            "Current Appearance ▸ Flatpak Apps is on."
        )
        dialog = Adw.AlertDialog.new("Use for GTK 4 Apps Too?", body)
        dialog.add_response("cancel", "_Cancel")
        dialog.add_response("apply", "_Apply")
        dialog.set_response_appearance("apply", Adw.ResponseAppearance.SUGGESTED)
        dialog.set_default_response("apply")
        dialog.set_close_response("cancel")

        def work():
            return core.apply_roles({"gtk": theme.dir_name, "gtk4": theme.dir_name})

        def done(previous: dict) -> None:
            self._undo_toast(f"GTK 3 + 4 apps now use “{theme.dir_name}” — "
                             "restart apps to see it", previous)
            self._refresh_installed()

        def on_response(_dialog, response: str) -> None:
            if response == "apply":
                self._run_bg(work, done, on_error=lambda msg: (
                    on_cancel and on_cancel(), self._alert("Couldn't apply the theme", msg)))
            elif on_cancel is not None:
                on_cancel()

        dialog.connect("response", on_response)
        dialog.present(self)

    # --- removing ---

    def _confirm_remove(self, paths: list[Path], title: str,
                        keep: list[str] | None = None) -> None:
        """Ask before removing several themes at once."""
        if len(paths) == 1:
            self._remove_themes(paths, paths[0].name)
            return
        body = f"{len(paths)} {title} themes will be removed."
        if keep:
            body += "\n\nKept because in use: " + ", ".join(keep)
        dialog = Adw.AlertDialog.new(f"Remove {title}?", body)
        dialog.add_response("cancel", "_Cancel")
        dialog.add_response("remove", "_Remove")
        dialog.set_response_appearance("remove", Adw.ResponseAppearance.DESTRUCTIVE)
        dialog.set_default_response("cancel")
        dialog.set_close_response("cancel")

        def on_response(_dialog, response: str) -> None:
            if response == "remove":
                self._remove_themes(paths, f"{len(paths)} {title} themes")

        dialog.connect("response", on_response)
        dialog.present(self)

    def _remove_themes(self, paths: list[Path], label: str) -> None:
        """Hide themes immediately; delete for good unless undone."""

        def done(removal: core.Removal) -> None:
            self._removals_in_flight -= 1
            self._pending_removals.add(removal)
            self._refresh_installed()
            toast = Adw.Toast.new(f"Removed {label}")
            toast.set_button_label("_Undo")
            toast.set_use_markup(False)
            toast.set_timeout(10)
            toast.connect("button-clicked", lambda *_: self._undo_removal(removal, label))
            toast.connect("dismissed", lambda *_: self._finish_removal(removal))
            self._toast_overlay.add_toast(toast)

        def failed(message: str) -> None:
            self._removals_in_flight -= 1
            self._toast(message)

        # Counted until it lands in _pending_removals, so closing the window
        # meanwhile waits for it instead of losing it.
        def stage() -> core.Removal:
            try:
                return core.stage_removal(paths)
            except core.InstallError:
                raise
            except Exception as exc:   # still ends the count (via `failed`)
                log.exception("unexpected error staging a removal")
                raise core.InstallError("Something went wrong.") from exc

        self._removals_in_flight += 1
        self._run_bg(stage, done, on_error=failed)

    def _undo_removal(self, removal: core.Removal, label: str) -> None:
        if removal not in self._pending_removals:
            return
        self._pending_removals.discard(removal)

        def done(restored: list[str]) -> None:
            self._refresh_installed()
            self._toast(f"Restored {label}" if restored else "Nothing to restore")

        self._run_bg(lambda: core.restore_removal(removal), done)

    def _finish_removal(self, removal: core.Removal) -> None:
        # "dismissed" also fires after Undo; only purge if still pending
        if removal not in self._pending_removals:
            return
        self._pending_removals.discard(removal)
        # Not a daemon thread: quitting right after must still finish it.
        threading.Thread(target=core.purge_removal, args=(removal,)).start()

    def _remove_product(self, product_id: str, title: str) -> None:
        def work():
            keys = core.themes_for_product(product_id)
            installed = {t.path: t for t in core.list_installed()}
            appearance = core.current_appearance()
            paths, keep = [], []
            for key in keys:
                path = core.path_for_key(key)
                theme = installed.get(path)
                (keep if theme and (appearance.uses(theme) or appearance.needed_by(theme)) else paths).append(path)
            return paths, [p.name for p in keep]

        def done(result) -> None:
            paths, keep = result
            if not paths:
                self._toast("This pack's theme is in use — apply another one first."
                            if keep else "Nothing left to remove.")
                return
            self._confirm_remove(paths, title, keep=keep)

        self._run_bg(work, done)

    def _set_badge(self, badge: Gtk.Label, product_id: str) -> None:
        badge.set_visible(product_id in self._installed_ids)
        badge.set_label("Update" if product_id in self._updates else "Installed")

    def _update_badges(self) -> None:
        for product_id, badges in self._badges.items():
            for badge in badges:
                self._set_badge(badge, product_id)

    # ------------------------------------------------------------- detail page

    def _show_product(self, item: core.ProductSummary) -> None:
        page = Adw.NavigationPage(title=item.name)
        toolbar = Adw.ToolbarView()
        toolbar.add_top_bar(Adw.HeaderBar())

        body = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=18)
        body.set_margin_top(18)
        body.set_margin_bottom(24)
        body.set_margin_start(24)
        body.set_margin_end(24)

        # --- header: name + facts on the left, the main action on the right
        header = Gtk.Box(spacing=18)
        titles = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=4,
                         hexpand=True, valign=Gtk.Align.CENTER)
        name_label = Gtk.Label(label=item.name, xalign=0, wrap=True,
                               wrap_mode=Pango.WrapMode.WORD_CHAR)
        name_label.add_css_class("title-2")
        titles.append(name_label)
        facts = [f"by {item.author}" if item.author else "",
                 f"★ {item.score}", f"{core.human_count(item.downloads)} downloads",
                 f"updated {item.changed[:10]}" if item.changed else ""]
        facts_label = Gtk.Label(label="  ·  ".join(f for f in facts if f),
                                xalign=0, wrap=True)
        facts_label.add_css_class("dim-label")
        titles.append(facts_label)
        header.append(titles)

        product_holder: list[core.Product | None] = [None]
        actions = Gtk.Box(spacing=6, valign=Gtk.Align.CENTER)

        # a text star: not every icon theme has the star icons
        star = Gtk.ToggleButton(valign=Gtk.Align.CENTER)
        star.add_css_class("circular")
        star.add_css_class("flat")
        star.add_css_class("favorite-star")

        def show_star() -> None:
            starred = item.id in self._favorite_ids
            star.set_label("★" if starred else "☆")
            star.set_tooltip_text("Remove from Favorites" if starred else "Add to Favorites")

        star.set_active(item.id in self._favorite_ids)
        show_star()

        def on_star(*_args) -> None:
            starred = star.get_active()
            try:
                library.set_favorite(item, starred)
            except OSError as exc:
                self._toast(f"Couldn't save favorites: {exc}")
                return
            self._favorite_ids = library.favorite_ids()
            show_star()
            if CATEGORY_IDS[self._category_drop.get_selected()] == FAVORITES:
                self._reload_gallery()

        star.connect("toggled", on_star)
        actions.append(star)

        # Install, with "Install and Apply" in its menu
        install_button = Adw.SplitButton(label="Loading…", valign=Gtk.Align.CENTER)
        install_button.add_css_class("suggested-action")
        install_button.set_sensitive(False)
        install_button.connect(
            "clicked", lambda *_: self._install_product(page, product_holder[0])
        )
        apply_popover = Gtk.Popover()
        apply_item = Gtk.Button(label="Install and Apply")
        apply_item.add_css_class("flat")
        apply_item.connect("clicked", lambda *_: (
            apply_popover.popdown(),
            self._install_product(page, product_holder[0], apply_after=True)))
        apply_popover.set_child(apply_item)
        install_button.set_popover(apply_popover)
        install_button.set_dropdown_tooltip("More ways to install")
        actions.append(install_button)

        update_button = Gtk.Button(label="Update")
        update_button.add_css_class("suggested-action")
        update_button.add_css_class("pill")
        update_button.set_visible(False)
        update_button.connect("clicked", lambda *_: item.id in self._updates
                              and self._update_products([self._updates[item.id]]))
        actions.append(update_button)

        remove_button = Gtk.Button(label="Remove")
        remove_button.add_css_class("destructive-action")
        remove_button.add_css_class("pill")
        remove_button.set_visible(False)
        remove_button.connect(
            "clicked", lambda *_: self._remove_product(item.id, item.name)
        )
        actions.append(remove_button)

        # installed: reinstall / another variant of the same pack, tucked away
        more_popover = Gtk.Popover()
        reinstall_item = Gtk.Button(label="Reinstall")
        reinstall_item.add_css_class("flat")
        reinstall_item.connect("clicked", lambda *_: (
            more_popover.popdown(), self._install_product(page, product_holder[0])))
        more_popover.set_child(reinstall_item)
        more_button = Gtk.MenuButton(icon_name="view-more-symbolic",
                                     popover=more_popover, valign=Gtk.Align.CENTER)
        more_button.add_css_class("circular")
        more_button.set_tooltip_text("More")
        more_button.set_visible(False)
        actions.append(more_button)
        header.append(actions)
        body.append(header)

        def update_state() -> None:
            installed = item.id in self._installed_ids
            product = product_holder[0]
            ready = product is not None and bool(product.files or product.github)
            install_button.set_visible(not installed)
            update_button.set_visible(installed and item.id in self._updates)
            remove_button.set_visible(installed)
            more_button.set_visible(installed and ready)
            if product is not None:
                install_button.set_label("Install" if product.files or not product.github
                                         else "Get from GitHub")
                reinstall_item.set_label(
                    "Install Another Variant…" if len(product.files) > 1 else "Reinstall")

        self._detail_updaters[item.id] = update_state
        page.connect("hidden", lambda *_: self._detail_updaters.pop(item.id, None))
        update_state()

        hero = Thumbnail(860, HERO_H, mode="contain", flexible_width=True)
        hero.add_css_class("hero")
        hero.set_hexpand(True)
        body.append(hero)

        def show_hero(url: str) -> None:
            # the API's URLs are 770px wide; ask the CDN for a sharper copy
            big = core.preview_url_at(url, 1720, 2 * HERO_H)
            self._loader.request(
                big, lambda img: hero.set_texture(img.texture, img.density),
                box=(860, HERO_H),
            )

        if item.previews:
            show_hero(item.previews[0])

        if len(item.previews) > 1:
            strip_scroll = Gtk.ScrolledWindow(
                hscrollbar_policy=Gtk.PolicyType.AUTOMATIC,
                vscrollbar_policy=Gtk.PolicyType.NEVER,
            )
            strip_scroll.set_propagate_natural_width(True)
            strip_scroll.set_propagate_natural_height(True)
            strip_scroll.set_halign(Gtk.Align.CENTER)
            strip = Gtk.Box(spacing=10)
            for url in item.previews:
                thumb = Thumbnail(STRIP_W, STRIP_H)
                thumb_button = Gtk.Button(child=thumb)
                thumb_button.add_css_class("flat")
                thumb_button.add_css_class("strip-thumb")
                thumb_button.set_overflow(Gtk.Overflow.HIDDEN)
                thumb_button.connect("clicked", lambda *_b, u=url: show_hero(u))
                strip.append(thumb_button)
                self._loader.request(
                    url, lambda img: thumb.set_texture(img.texture, img.density),
                    box=(STRIP_W, STRIP_H),
                )
            strip_scroll.set_child(strip)
            body.append(strip_scroll)

        if item.summary:
            summary_label = Gtk.Label(
                label=item.summary, wrap=True, halign=Gtk.Align.START
            )
            body.append(summary_label)

        description = Gtk.Label(wrap=True, halign=Gtk.Align.START, valign=Gtk.Align.START)
        description.add_css_class("dim-label")
        body.append(description)

        link = Gtk.LinkButton.new_with_label(
            f"https://www.gnome-look.org/p/{item.id}", "View on gnome-look.org"
        )
        link.set_halign(Gtk.Align.CENTER)
        body.append(link)

        clamp = Adw.Clamp(maximum_size=900, tightening_threshold=600)
        clamp.set_child(body)
        scrolled = Gtk.ScrolledWindow(vexpand=True)
        scrolled.set_child(clamp)
        toolbar.set_content(scrolled)
        page.set_child(toolbar)
        self._nav.push(page)

        def fill(product: core.Product) -> None:
            product_holder[0] = product
            text = core.strip_html(product.description)
            if text:
                description.set_text(text)
            if not product.files and not product.github:
                install_button.set_label("Can't Install")
                install_button.set_tooltip_text(
                    "This pack only links to another website")
            else:
                install_button.set_sensitive(True)
                if not product.files:
                    install_button.set_tooltip_text(
                        f"The files are on GitHub ({product.github[0]}): Looky offers "
                        "its latest release, and never runs anything from it")
            update_state()

        self._run_bg(lambda: core.fetch_product(item.id), fill)

    def _install_product(self, page, product, apply_after: bool = False) -> None:
        if product is None or self._busy():
            return
        self._install_source = core.InstallSource(product.id, product.name,
                                                  changed=product.changed)
        self._apply_after = apply_after
        if not product.files and product.github:
            self._install_github(product.github[0])
        elif len(product.files) == 1:
            self._download_remote(product.files[0])
        else:
            self._choose_product_file(
                product, preselect=core.record_for_product(product.id).get("file", ""))

    def _install_github(self, repo: str) -> None:
        def got(files: list[core.RemoteFile]) -> None:
            if not files:
                self._show_error(f"{repo} has nothing to download.")
            elif len(files) == 1:
                self._download_remote(files[0])
            else:
                self._choose_product_file(core.Product(id="", name=repo, files=files))

        self._run("Contacting GitHub…", lambda cancel: github_files(repo), got)

    # -------------------------------------------------- manual install (link/file)

    def _on_about(self, *_args) -> None:
        Adw.AboutDialog(
            application_name="Looky",
            application_icon=APP_ID,
            version=__version__,
            developers=["Brent Holden <brent.holden@gmail.com>"],
            copyright="© 2026 Brent Holden",
            comments="Browse and install themes from gnome-look.org.",
            website="https://github.com/brent-holden/looky",
            issue_url="https://github.com/brent-holden/looky/issues",
            license_type=Gtk.License.GPL_3_0,
        ).present(self)

    def _on_menu_from_link(self, *_args) -> None:
        dialog = Adw.Dialog.new()
        dialog.set_title("Install from link")
        dialog.set_content_width(440)

        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=18)
        box.set_margin_top(24)
        box.set_margin_bottom(18)
        box.set_margin_start(18)
        box.set_margin_end(18)

        group = Adw.PreferencesGroup()
        entry = Adw.EntryRow(title="Paste a gnome-look.org or GitHub link")

        def go(*_args) -> None:
            url = entry.get_text().strip()
            if not url:
                return
            dialog.close()
            self._fetch_url(url)

        entry.connect("entry-activated", go)
        fetch_button = Gtk.Button(label="Fetch")
        fetch_button.add_css_class("suggested-action")
        fetch_button.set_valign(Gtk.Align.CENTER)
        fetch_button.connect("clicked", go)
        entry.add_suffix(fetch_button)
        group.add(entry)
        box.append(group)

        hint = Gtk.Label(label="You can also drop a file or a link onto the main window.")
        hint.add_css_class("caption")
        hint.add_css_class("dim-label")
        hint.set_wrap(True)
        box.append(hint)

        dialog.set_child(box)
        dialog.present(self)

    def _on_menu_from_file(self, *_args) -> None:
        self._on_choose_file()

    def _fetch_url(self, url: str) -> None:
        if url.strip().lower().startswith(library.CODE_PREFIX):
            self._import_code(url)   # a shared look, pasted as a "link"
            return
        if self._busy():
            return
        try:
            kind = core.classify_url(url)
        except core.InstallError as exc:
            self._show_error(str(exc))
            return
        self._apply_after = False
        if kind[0] == "github":
            self._install_source = None
            self._install_github(kind[1])
        elif kind[0] == "direct":
            self._install_source = None
            self._download_remote(
                core.RemoteFile(name="the file", url=kind[1], size_bytes=None)
            )
        else:
            self._run(
                "Contacting gnome-look.org…",
                lambda cancel: core.fetch_product(kind[1]),
                self._after_product,
            )

    def _after_product(self, product: core.Product) -> None:
        if not product.files and not product.github:
            self._show_error(
                "That page has no downloadable pack files.\n"
                "(Some entries just link to other websites.)"
            )
            return
        self._install_source = core.InstallSource(product.id, product.name,
                                                  changed=product.changed)
        if not product.files:
            self._install_github(product.github[0])
        elif len(product.files) == 1:
            self._download_remote(product.files[0])
        else:
            self._choose_product_file(
                product, preselect=core.record_for_product(product.id).get("file", ""))

    def _choose_product_file(self, product: core.Product, preselect: str = "") -> None:
        dialog = Adw.Dialog.new()
        dialog.set_title(f"{product.name} — choose a file")
        dialog.set_content_width(460)

        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=18)
        box.set_margin_top(24)
        box.set_margin_bottom(18)
        box.set_margin_start(18)
        box.set_margin_end(18)

        listbox = Gtk.ListBox(selection_mode=Gtk.SelectionMode.NONE)
        listbox.add_css_class("boxed-list")
        first: Gtk.CheckButton | None = None
        chosen: list[core.RemoteFile] = []
        # the file installed last time, if it's still offered
        default = next((f for f in product.files if preselect and f.name == preselect),
                       product.files[0])

        def on_toggled(button: Gtk.CheckButton, rfile: core.RemoteFile) -> None:
            if button.get_active():
                chosen.clear()
                chosen.append(rfile)

        for rfile in product.files:
            button = Gtk.CheckButton()
            if first is not None:
                button.set_group(first)
            else:
                first = button
            button.set_active(rfile is default)
            button.connect("toggled", on_toggled, rfile)
            subtitle = core.human_size(rfile.size_bytes)
            if rfile is default and preselect == rfile.name:
                subtitle = (subtitle + " · " if subtitle else "") + "installed last time"
            if not rfile.name.lower().endswith(core.ARCHIVE_EXTENSIONS):
                subtitle = (subtitle + " · " if subtitle else "") + \
                    "probably a link to a website, not a theme"
            row = Adw.ActionRow(
                use_markup=False, title=rfile.name, subtitle=subtitle
            )
            row.add_prefix(button)
            row.set_activatable_widget(button)
            listbox.append(row)

        chosen.append(default)
        scrolled = Gtk.ScrolledWindow(
            max_content_height=360, propagate_natural_height=True
        )
        scrolled.set_child(listbox)
        box.append(scrolled)

        buttons = Gtk.Box(spacing=12, halign=Gtk.Align.END)
        cancel_button = Gtk.Button(label="Cancel")
        cancel_button.connect("clicked", lambda *_: dialog.close())
        buttons.append(cancel_button)
        download_button = Gtk.Button(label="Download")
        download_button.add_css_class("suggested-action")
        downloading = [False]

        def download(*_args) -> None:
            downloading[0] = True
            dialog.close()
            self._download_remote(chosen[0])

        download_button.connect("clicked", download)

        # Dismissed without choosing: leave the "Contacting…" page.
        def on_closed(*_args) -> None:
            if not downloading[0] and self._stack.get_visible_child_name() == "progress":
                self._show_home()

        dialog.connect("closed", on_closed)
        buttons.append(download_button)
        box.append(buttons)

        dialog.set_child(box)
        dialog.present(self)

    def _download_remote(self, rfile: core.RemoteFile) -> None:
        if self._install_source is not None:   # remembered for update checks
            self._install_source = dataclasses.replace(
                self._install_source, file_name=rfile.name, md5=rfile.md5)

        def work(cancel):
            return core.download_file(
                rfile.url,
                self._staging_part("download"),
                progress=self._progress_cb(),
                cancel=cancel,
            )

        self._run(
            f"Downloading {rfile.name}…",
            work,
            lambda archive: self._extract_and_scan(rfile.name, archive),
        )

    def _on_choose_file(self, *_args) -> None:
        dialog = Gtk.FileDialog()
        file_filter = Gtk.FileFilter()
        file_filter.set_name("Theme archives")
        for pattern in (
            "*.tar.gz", "*.tgz", "*.tar.xz", "*.txz",
            "*.tar.bz2", "*.tar", "*.zip", "*.7z", "*.rar",
        ):
            file_filter.add_pattern(pattern)
        filters = Gio.ListStore.new(Gtk.FileFilter)
        filters.append(file_filter)
        dialog.set_filters(filters)
        dialog.open(self, None, self._on_file_dialog_response)

    def _on_file_dialog_response(self, dialog: Gtk.FileDialog, result) -> None:
        try:
            file = dialog.open_finish(result)
        except GLib.Error:
            return  # user cancelled
        if file is None or file.get_path() is None:
            return
        self._process_local_file(file.get_path())

    def _process_local_file(self, path: str) -> None:
        if self._busy():
            return
        if not os.path.isfile(path):
            self._show_error("That doesn't look like a file I can read.")
            return
        self._install_source = None
        self._apply_after = False
        self._extract_and_scan(os.path.basename(path), Path(path))

    def _extract_and_scan(self, name: str, archive: Path) -> None:
        fallback = (self._install_source.product_name if self._install_source
                    else re.sub(r"(\.tar)?\.[A-Za-z0-9]+$", "", name))

        def work(cancel):
            extracted = self._staging_part("extracted")
            skipped = core.extract_archive(
                archive,
                extracted,
                progress=self._progress_cb(),
                cancel=cancel,
            )
            themes = core.find_themes(extracted, fallback_name=fallback)
            return (themes, not themes and core.looks_like_source(extracted),
                    skipped)

        self._run(
            f"Extracting {name}…",
            work,
            self._after_scan,
        )

    def _after_scan(self, result) -> None:
        themes, is_source, skipped = result
        if skipped:
            log.info("left out %d unsafe archive entries", skipped)
            self._toast(f"Left out {skipped} unsafe "
                        f"{'entry' if skipped == 1 else 'entries'} from this pack "
                        "(links pointing outside it)")
        if not themes:
            if is_source:
                self._show_error(
                    "This file is the theme's source code — it needs the "
                    "author's build script, which this app never runs.\n"
                    "Pick a ready-made file instead (usually named like "
                    "“Theme-Dark.tar.xz”)."
                )
            else:
                self._show_error(
                    "No themes found in that pack.\n"
                    "(Looked for icon, cursor, GTK and GNOME Shell themes.)"
                )
            return
        self._themes = themes
        self._build_review()
        self._stack.set_visible_child_name("review")

    # ----------------------------------------------------------------- review

    def _build_review(self) -> None:
        while row := self._theme_list.get_first_child():
            self._theme_list.remove(row)
        self._rows = []
        strips: list[tuple[core.IconTheme, Gtk.Box]] = []

        existing: dict[Path, set[str]] = {}
        for root in (core.icons_dir(), core.themes_dir()):
            try:
                existing[root] = {e.name for e in root.iterdir()}
            except OSError:
                existing[root] = set()

        for theme in self._themes:
            button = Gtk.CheckButton()
            kinds = " + ".join(core.KIND_LABELS[k] for k in core.KIND_ORDER
                               if k in theme.kinds)
            if theme.system_only:
                subtitle = kinds + (" · for the whole computer (asks for an administrator "
                                    "password)" if SYSTEM_OK else
                                    " · needs Looky's .rpm/.deb package (see README)")
                # (boot and login themes replace what's in use: opt in)
                button.set_active(False)
                button.set_sensitive(SYSTEM_OK)
            else:
                button.set_active(True)
                subtitle = f"{kinds} · installs as “{theme.install_name}”"
                if theme.install_name in existing[core.target_dir(theme)]:
                    subtitle += " · replaces the existing copy"
            row = Adw.ActionRow(use_markup=False, title=theme.display_name, subtitle=subtitle)
            row.add_prefix(button)
            row.set_activatable_widget(button)
            samples = Gtk.Box(spacing=4, valign=Gtk.Align.CENTER)
            samples.add_css_class("sample-strip")
            row.add_suffix(samples)
            self._theme_list.append(row)
            self._rows.append((theme, button))
            strips.append((theme, samples))

        n = len(self._themes)
        self._review_title.set_text(
            f"Found {n} theme{'s' if n != 1 else ''} in this pack"
        )
        names = ["Nothing"] + [
            t.display_name if t.display_name == t.install_name
            else f"{t.display_name} ({t.install_name})" for t in self._themes]
        self._apply_drop.set_model(Gtk.StringList.new(names))
        first = next((i for i, t in enumerate(self._themes)
                      if not t.system_only or SYSTEM_OK), None)
        self._apply_drop.set_selected(first + 1 if self._apply_after and first is not None
                                      else 0)
        self._all_users_row.set_active(False)
        self._all_users_row.set_visible(SYSTEM_OK and any(not t.system_only
                                                          for t in self._themes))
        self._load_samples(strips)

    def _load_samples(self, strips: list) -> None:
        """Show a few of each theme's icons or cursors on its review row,
        loaded off the UI thread (packs can hold dozens of variants)."""
        self._preview_gen += 1
        generation = self._preview_gen

        def textures(theme: core.IconTheme) -> list:
            out = []
            if "icons" in theme.kinds:
                for path in previews.sample_icons(theme.source_dir, limit=5):
                    try:
                        pixbuf = GdkPixbuf.Pixbuf.new_from_file_at_scale(str(path), 48, 48, True)
                        out.append(Gdk.Texture.new_for_pixbuf(pixbuf))
                    except GLib.Error:
                        continue
            elif "cursors" in theme.kinds:
                for path in previews.sample_cursor_files(theme.source_dir):
                    image = previews.read_xcursor(path, 48)
                    if image is None:
                        continue
                    width, height, pixels = image
                    out.append(Gdk.MemoryTexture.new(
                        width, height, Gdk.MemoryFormat.B8G8R8A8_PREMULTIPLIED,
                        GLib.Bytes.new(pixels), width * 4))
            return out

        def show(box: Gtk.Box, found: list) -> bool:
            if generation == self._preview_gen:
                for texture in found:
                    image = Gtk.Image.new_from_paintable(texture)
                    image.set_pixel_size(24)
                    box.append(image)
            return False

        def work() -> None:
            for theme, box in strips[:80]:
                if generation != self._preview_gen:
                    return
                try:
                    found = textures(theme)
                except Exception:  # noqa: BLE001 — a preview is never worth an error
                    log.debug("preview failed", exc_info=True)
                    continue
                if found:
                    GLib.idle_add(show, box, found)

        threading.Thread(target=work, daemon=True).start()

    def _on_install(self, *_args) -> None:
        selected = [theme for theme, button in self._rows if button.get_active()]
        choice = self._apply_drop.get_selected() if self._apply_drop else 0
        to_apply = self._themes[choice - 1] if 0 < choice <= len(self._themes) else None
        if to_apply is not None and to_apply not in selected:
            selected.append(to_apply)   # applying it means installing it
        if to_apply is not None and to_apply.system_only and not SYSTEM_OK:
            to_apply = None
        selected = [t for t in selected if not t.system_only or SYSTEM_OK]
        if not selected:
            self._toast("Pick at least one theme to install.")
            return
        source = self._install_source
        all_users = self._all_users_row.get_active()
        system_themes = [t for t in selected if t.system_only or all_users]
        user_themes = [t for t in selected if t not in system_themes]

        def work(cancel):
            installed = []
            done_system = []
            if system_themes:
                ops = []
                for theme in system_themes:
                    ops += system.install_ops(theme, all_users=True,
                                              product_id=source.product_id if source else "")
                if to_apply is not None and to_apply.target in ("grub", "plymouth"):
                    ops.append({"op": f"{to_apply.target}-apply", "name": to_apply.install_name})
                system.run_plan(ops)   # one password prompt for all of it
                system.record([f"{t.target}/{t.install_name}" for t in system_themes], source)
                for theme in system_themes:
                    if theme.system_only:
                        done_system.append(theme)
                    else:   # all users: applied like any other theme
                        root = Path("/usr/share") / theme.target
                        installed.append(core.InstalledTheme(
                            theme.install_name, theme.display_name, theme.kinds,
                            root, theme.target))
            try:
                for theme in user_themes:
                    root = core.target_dir(theme)
                    core.install_theme(theme, root, cancel=cancel)
                    installed.append(core.InstalledTheme(
                        theme.install_name, theme.display_name, theme.kinds,
                        root, theme.target))
            finally:
                # Even when cancelled or failed partway: what did get
                # installed belongs to this pack.
                if installed and source:
                    core.record_installed(
                        [t.key for t in installed], source.product_id, source.product_name,
                        file_name=source.file_name, md5=source.md5, changed=source.changed)
                elif installed:
                    core.record_installed([t.key for t in installed], None, None)
            applied = None
            if to_apply is not None and to_apply.system_only:
                applied = (to_apply.install_name, {}, None)   # done by the helper
            elif to_apply is not None:
                roles = {k: to_apply.install_name for k in ("icons", "cursors")
                         if k in to_apply.kinds}
                shell_active = core.user_theme_status() == "active"
                just = next((t for t in installed if t.dir_name == to_apply.install_name
                             and t.kinds == to_apply.kinds), None)
                if just is not None and "gtk" in just.kinds:
                    roles.update(core.everywhere_roles(just, shell_active))
                elif "shell" in to_apply.kinds and shell_active:
                    roles["shell"] = to_apply.install_name
                try:
                    applied = (to_apply.install_name, core.apply_roles(roles), None)
                    if "gtk" in to_apply.kinds:
                        _share_with_flatpak()
                except core.InstallError as exc:
                    applied = (to_apply.install_name, {}, str(exc))
            return installed, applied, done_system

        slow = any(t.target == "plymouth" for t in system_themes) or (
            to_apply is not None and to_apply.system_only)
        self._run("Installing… (this can take a minute: the boot files are being rebuilt)"
                  if slow else "Installing…", work, self._after_install, pulse=bool(system_themes))

    def _after_install(self, result) -> None:
        installed, applied, done_system = result
        self._discard_staging()
        self._just_installed = installed
        if self._install_source is not None:
            self._updates.pop(self._install_source.product_id, None)
        self._apply_after = False
        self._build_done()
        self._stack.set_visible_child_name("done")
        self._refresh_installed()
        count = len(installed) + len(done_system)
        text = f"Installed {count} theme{'s' if count != 1 else ''}"
        if done_system:
            self._show_installed()   # boot and login themes are managed there
            self._views.set_visible_child_name("installed")
        if applied is None:
            self._toast(text)
        elif applied[2]:
            self._alert("Installed, but couldn't apply it", applied[2])
        else:
            self._undo_toast(f"{text} and applied “{applied[0]}”", applied[1])

    def _build_done(self) -> None:
        # NB: AdwPreferencesGroup's first child is an internal GtkBox —
        # track added rows explicitly instead of walking children.
        for row in self._done_rows:
            self._done_group.remove(row)
        self._done_rows = []

        for theme in self._just_installed:
            used = self._appearance.uses(theme)
            row = Adw.ActionRow(use_markup=False, title=theme.display_name)
            row.set_subtitle(" + ".join(core.KIND_LABELS[k] for k in
                                        ("icons", "cursors", "gtk", "shell")
                                        if k in theme.kinds)
                             + (" · in use" if used else ""))
            self._add_theme_actions(row, theme, used, suggested=True)
            self._done_group.add(row)
            self._done_rows.append(row)

    def _on_open_tweaks(self, *_args) -> None:
        # GNOME Tweaks is D-Bus activatable, which also works from inside
        # the Flatpak sandbox (--talk-name=org.gnome.tweaks) without being
        # able to launch arbitrary host programs.
        def on_reply(bus, result) -> None:
            try:
                bus.call_finish(result)
            except GLib.Error as exc:
                log.info("D-Bus activation of Tweaks failed: %s", exc.message)
                self._open_tweaks_fallback()

        try:
            bus = Gio.bus_get_sync(Gio.BusType.SESSION, None)
        except GLib.Error:
            self._open_tweaks_fallback()
            return
        bus.call(
            "org.gnome.tweaks", "/org/gnome/tweaks",
            "org.freedesktop.Application", "Activate",
            GLib.Variant("(a{sv})", ({},)), None,
            Gio.DBusCallFlags.NONE, 10000, None, on_reply,
        )

    def _open_tweaks_fallback(self) -> None:
        if core.in_flatpak():
            self._toast("Couldn't open GNOME Tweaks — is it installed?")
            return
        try:
            subprocess.Popen(["gnome-tweaks"], start_new_session=True)
        except OSError:
            self._toast("Couldn't open GNOME Tweaks — is it installed?")

    # ------------------------------------------------------------ drag & drop

    def _busy(self) -> bool:
        """An install is under way (progress or review page): a dropped
        file or link would mix with it."""
        if self._stack.get_visible_child_name() in ("progress", "review"):
            self._toast("Finish or cancel the current install first.")
            return True
        return False

    def _on_drop_files(self, _target, value: Gdk.FileList, _x, _y) -> bool:
        files = value.get_files()
        if not files:
            return False
        path = files[0].get_path()
        if path is None:
            return False
        if os.path.isdir(path):
            self._toast("That's a folder — drop the archive file itself.")
            return True
        self._process_local_file(path)
        return True

    def _on_drop_text(self, _target, value, _x, _y) -> bool:
        text = (value or "").strip().splitlines()
        if text and text[0].strip().lower().startswith(library.CODE_PREFIX):
            self._import_code(text[0])
            return True
        if not text or not text[0].startswith(("http://", "https://")):
            return False
        self._fetch_url(text[0].strip())
        return True


def main() -> None:
    logging.basicConfig(
        level=logging.INFO, format="%(levelname)s %(name)s: %(message)s"
    )
    core.cleanup_staging()
    core.cleanup_previews()
    # finish removals interrupted by a crash (can be slow for big themes)
    threading.Thread(target=core.purge_stale_removals, daemon=True).start()

    app = Adw.Application(application_id=APP_ID)

    def on_activate(application: Adw.Application) -> None:
        window = application.props.active_window
        if window is None:
            window = MainWindow(application)
        window.present()

    app.connect("activate", on_activate)
    raise SystemExit(app.run(sys.argv[1:]))
