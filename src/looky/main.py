# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Brent Holden
"""GTK4/libadwaita front end for the icon pack installer."""

from __future__ import annotations

import logging
import os
import queue
import re
import subprocess
import sys
import threading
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

from . import __version__, core  # noqa: E402

APP_ID = "io.github.brent_holden.Looky"
log = logging.getLogger("looky")

CATEGORY_IDS = [cat_id for cat_id, _ in core.PRODUCT_CATEGORIES]
SORT_KEYS = [sort_key for sort_key, _ in core.SORT_MODES]

# What "Apply" can do with a theme, depending on what kind it is.
ROLE_ORDER = ("icons", "cursors", "gtk", "gtk4", "shell")
ROLE_LABELS = {
    "icons": "Use as Icon Theme",
    "cursors": "Use as Cursor Theme",
    "gtk": "Use for GTK 3 Apps",
    "gtk4": "Use for GTK 3 + 4 Apps…",
    "shell": "Use as Shell Theme",
}
ROLE_DONE = {"icons": "Icon theme", "cursors": "Cursor theme",
             "gtk": "GTK theme", "shell": "Shell theme"}
ROLE_SHORT = {"icons": "icons", "cursors": "cursor", "gtk": "GTK 3",
              "gtk4": "GTK 4", "shell": "Shell"}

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
        self._install_source: tuple[str, str] | None = None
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
            ("about", self._on_about),
        ):
            action = Gio.SimpleAction.new(name, None)
            action.connect("activate", handler)
            self.add_action(action)

        self.connect("close-request", self._on_close_request)
        GLib.idle_add(self._reload_gallery)
        GLib.idle_add(self._refresh_installed)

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
        about_section = Gio.Menu()
        about_section.append("About Looky", "win.about")
        menu.append_section(None, about_section)
        menu_button.set_menu_model(menu)
        header.pack_start(menu_button)
        toolbar.add_top_bar(header)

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

        self._category_drop = Gtk.DropDown.new_from_strings(
            [label for _, label in core.PRODUCT_CATEGORIES]
        )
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

    def _run(self, status: str, work, done) -> None:
        """Run ``work(cancel)`` in a thread, then ``done(result)`` on the UI thread."""
        self._cancel = core.CancellationToken()
        token = self._cancel
        self._set_status(status)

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
                message = "Something went wrong — run from a terminal to see details."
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
        badge.set_visible(item.id in self._installed_ids)
        self._badges.setdefault(item.id, []).append(badge)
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
            return (core.list_installed(), records,
                    core.installed_product_ids(records), core.current_appearance())

        def done(result) -> None:
            if generation != self._installed_gen:
                return
            themes, records, product_ids, appearance = result
            self._installed_ids = product_ids
            self._appearance = appearance
            self._populate_installed(themes, records, appearance)
            self._update_badges()
            self._build_done()
            for updater in list(self._detail_updaters.values()):
                updater()

        self._run_bg(work, done)
        return False

    def _clear_installed_groups(self) -> None:
        for group in self._installed_groups:
            self._installed_page.remove(group)
        self._installed_groups = []

    def _add_installed_group(self, group: Adw.PreferencesGroup) -> None:
        self._installed_page.add(group)
        self._installed_groups.append(group)

    def _populate_installed(self, themes: list[core.InstalledTheme],
                            records: dict, appearance: core.Appearance) -> None:
        self._clear_installed_groups()
        self._add_installed_group(self._make_appearance_group(appearance))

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
        self._installed_stack.set_visible_child_name("list")

    # --- current appearance ---

    def _make_appearance_group(self, a: core.Appearance) -> Adw.PreferencesGroup:
        group = Adw.PreferencesGroup(title="Current Appearance")

        def row(title: str, value: str, reset_kind: str | None = None,
                reset_label: str = "Reset") -> Adw.ActionRow:
            r = Adw.ActionRow(use_markup=False, title=title, subtitle=value)
            r.add_css_class("property")
            if reset_kind:
                b = Gtk.Button(label=reset_label, valign=Gtk.Align.CENTER)
                b.add_css_class("flat")
                b.set_tooltip_text("Go back to the default")
                b.connect("clicked", lambda *_: self._reset_appearance(reset_kind))
                r.add_suffix(b)
            group.add(r)
            return r

        def is_custom(value: str) -> bool:
            return value not in ("", "Adwaita")

        row("Icons", a.icons or "Adwaita", "icons" if is_custom(a.icons) else None)
        row("Cursor", a.cursors or "Adwaita",
            "cursors" if is_custom(a.cursors) else None)
        row("GTK 3 Apps", a.gtk or "Adwaita", "gtk" if is_custom(a.gtk) else None)
        row("GTK 4 Apps", a.gtk4 or "Default (libadwaita)",
            "gtk4" if a.gtk4 else None, reset_label="Revert")

        if a.shell_status == "active":
            row("Shell", a.shell or "Default", "shell" if a.shell else None)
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

        r = row("Login Screen", "Customize it with Login Manager Settings")
        b = Gtk.Button(label="Get App", valign=Gtk.Align.CENTER)
        b.set_tooltip_text("A Flathub app made for safely theming the GNOME login "
                           "screen (GDM)")
        b.connect("clicked", lambda *_: self._open_uri(
            "appstream:" + GDM_SETTINGS_ID, fallback=GDM_SETTINGS_URL))
        r.add_suffix(b)
        return group

    def _reset_appearance(self, kind: str) -> None:
        label = {"icons": "Icons", "cursors": "Cursor", "gtk": "GTK 3 apps",
                 "gtk4": "GTK 4 apps", "shell": "Shell"}[kind]

        def done(_result) -> None:
            self._toast(f"{label} back to default"
                        + (" — restart apps to see it" if kind == "gtk4" else ""))
            self._refresh_installed()

        self._run_bg(lambda: core.reset_appearance(kind), done,
                     on_error=lambda msg: self._alert("Couldn't reset", msg))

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

    def _make_family_row(self, family: core.ThemeFamily,
                         appearance: core.Appearance) -> Gtk.Widget:
        if len(family.themes) == 1:
            return self._make_theme_row(family.themes[0], appearance,
                                        title=family.title)
        used = [t for t in family.themes if appearance.uses(t) or appearance.needed_by(t)]
        expander = Adw.ExpanderRow(use_markup=False, title=family.title)
        subtitle = f"{len(family.themes)} variants"
        if used:
            subtitle += " · in use: " + ", ".join(t.dir_name for t in used)
        expander.set_subtitle(subtitle)

        # (Not the ones the theme in use inherits from or links into.)
        removable = [t for t in family.themes if not appearance.uses(t) and not appearance.needed_by(t)]
        if removable:
            label = (f"Remove All {len(removable)}" if not used
                     else f"Remove {len(removable)} Unused")
            remove_all = Gtk.Button(
                child=Adw.ButtonContent(icon_name="user-trash-symbolic", label=label),
                valign=Gtk.Align.CENTER,
            )
            remove_all.add_css_class("flat")
            remove_all.connect(
                "clicked", lambda *_b: self._confirm_remove(
                    [t.path for t in removable], family.title,
                    keep=[t.dir_name for t in used]))
            expander.add_suffix(remove_all)
        for theme in family.themes:
            expander.add_row(self._make_theme_row(theme, appearance))
        return expander

    def _make_theme_row(self, theme: core.InstalledTheme, appearance: core.Appearance,
                        title: str | None = None) -> Adw.ActionRow:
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

        if used:
            badge = Gtk.Label(label="In Use", valign=Gtk.Align.CENTER)
            badge.add_css_class("in-use-badge")
            row.add_suffix(badge)
        apply_widget = self._make_apply_widget(theme, used)
        if apply_widget is not None:
            row.add_suffix(apply_widget)

        remove_button = Gtk.Button(icon_name="user-trash-symbolic",
                                   valign=Gtk.Align.CENTER)
        remove_button.add_css_class("flat")
        if used:
            remove_button.set_sensitive(False)
            remove_button.set_tooltip_text("In use — apply another theme first")
        else:
            remove_button.set_tooltip_text(f"Remove {theme.dir_name}")
            remove_button.connect(
                "clicked", lambda *_b: self._remove_themes([theme.path], theme.dir_name))
        row.add_suffix(remove_button)
        return row

    # --- applying ---

    def _roles_for(self, theme: core.InstalledTheme) -> list[str]:
        roles = [k for k in ("icons", "cursors", "gtk") if k in theme.kinds]
        if "gtk" in theme.kinds and core.theme_has_gtk4(theme.path):
            roles.append("gtk4")
        if "shell" in theme.kinds:
            roles.append("shell")
        return roles

    def _make_apply_widget(self, theme: core.InstalledTheme,
                           used: set[str]) -> Gtk.Widget | None:
        """An Apply button, or an Apply menu when a theme can do several things."""
        roles = [r for r in self._roles_for(theme) if r not in used]
        if not roles:
            return None
        if len(roles) == 1:
            button = Gtk.Button(label="Apply", valign=Gtk.Align.CENTER)
            button.add_css_class("flat")
            button.set_tooltip_text(ROLE_LABELS[roles[0]])
            button.connect("clicked", lambda *_: self._apply_role(roles[0], theme))
            return button

        popover = Gtk.Popover()
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL)
        for role in roles:
            item = Gtk.Button(label=ROLE_LABELS[role])
            item.add_css_class("flat")
            item.get_child().set_xalign(0)
            item.connect("clicked", lambda *_b, r=role: (popover.popdown(),
                                                         self._apply_role(r, theme)))
            box.append(item)
        popover.set_child(box)
        menu = Gtk.MenuButton(label="Apply", popover=popover, valign=Gtk.Align.CENTER)
        menu.add_css_class("flat")
        return menu

    def _apply_role(self, role: str, theme: core.InstalledTheme) -> None:
        if role == "gtk4":
            self._confirm_gtk4(theme)
            return
        setter = {"icons": core.set_icon_theme, "cursors": core.set_cursor_theme,
                  "gtk": core.set_gtk_theme, "shell": core.set_shell_theme}[role]

        def done(_result) -> None:
            self._toast(f"{ROLE_DONE[role]} set to “{theme.dir_name}”")
            self._refresh_installed()

        self._run_bg(lambda: setter(theme.dir_name), done,
                     on_error=lambda msg: self._alert("Couldn't apply the theme", msg))

    def _confirm_gtk4(self, theme: core.InstalledTheme) -> None:
        body = (
            "Modern GNOME apps (libadwaita) ignore the GTK theme setting. This "
            f"copies “{theme.dir_name}”’s GTK 4 styles into ~/.config/gtk-4.0 "
            "so they follow it too.\n\n"
            "• Anything already there is backed up — revert any time from "
            "Current Appearance.\n"
            "• Some apps may look broken; that's the theme, not the app.\n"
            "• Restart open apps to see it. Flatpak apps aren't affected."
        )
        dialog = Adw.AlertDialog.new("Use for GTK 4 Apps Too?", body)
        dialog.add_response("cancel", "_Cancel")
        dialog.add_response("apply", "_Apply")
        dialog.set_response_appearance("apply", Adw.ResponseAppearance.SUGGESTED)
        dialog.set_default_response("apply")
        dialog.set_close_response("cancel")

        def work():
            core.set_gtk_theme(theme.dir_name)
            core.apply_gtk4(theme)

        def done(_result) -> None:
            toast = Adw.Toast.new(f"GTK 3 + 4 apps now use “{theme.dir_name}” — "
                                  "restart apps to see it")
            toast.set_button_label("_Revert")
            toast.set_timeout(10)
            toast.connect("button-clicked",
                          lambda *_: self._reset_appearance("gtk4"))
            self._toast_overlay.add_toast(toast)
            self._refresh_installed()

        def on_response(_dialog, response: str) -> None:
            if response == "apply":
                self._run_bg(work, done, on_error=lambda msg: self._alert(
                    "Couldn't apply the theme", msg))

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

    def _update_badges(self) -> None:
        for product_id, badges in self._badges.items():
            for badge in badges:
                badge.set_visible(product_id in self._installed_ids)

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

        install_button = Gtk.Button(label="Loading…")
        install_button.add_css_class("suggested-action")
        install_button.add_css_class("pill")
        install_button.set_sensitive(False)
        install_button.connect(
            "clicked", lambda *_: self._install_product(page, product_holder[0])
        )
        actions.append(install_button)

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
            ready = product is not None and bool(product.files)
            install_button.set_visible(not installed)
            remove_button.set_visible(installed)
            more_button.set_visible(installed and ready)
            if product is not None:
                install_button.set_label("Install")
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
            if not product.files:
                install_button.set_label("Can't Install")
                install_button.set_tooltip_text(
                    "This pack only links to another website")
            else:
                install_button.set_sensitive(True)
            update_state()

        self._run_bg(lambda: core.fetch_product(item.id), fill)

    def _install_product(self, page, product) -> None:
        if product is None:
            return
        self._install_source = (product.id, product.name)
        if len(product.files) == 1:
            self._download_remote(product.files[0])
        else:
            self._choose_product_file(product)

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
        entry = Adw.EntryRow(title="Paste a gnome-look.org link")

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
        if self._busy():
            return
        try:
            kind = core.classify_url(url)
        except core.InstallError as exc:
            self._show_error(str(exc))
            return
        if kind[0] == "direct":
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
        if not product.files:
            self._show_error(
                "That page has no downloadable pack files.\n"
                "(Some entries just link to other websites.)"
            )
            return
        self._install_source = (product.id, product.name)
        if len(product.files) == 1:
            self._download_remote(product.files[0])
        else:
            self._choose_product_file(product)

    def _choose_product_file(self, product: core.Product) -> None:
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
            button.set_active(first is button)
            button.connect("toggled", on_toggled, rfile)
            subtitle = core.human_size(rfile.size_bytes)
            if not rfile.name.lower().endswith(core.ARCHIVE_EXTENSIONS):
                subtitle = (subtitle + " · " if subtitle else "") + \
                    "probably a link to a website, not a theme"
            row = Adw.ActionRow(
                use_markup=False, title=rfile.name, subtitle=subtitle
            )
            row.add_prefix(button)
            row.set_activatable_widget(button)
            listbox.append(row)

        chosen.append(product.files[0])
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
        self._extract_and_scan(os.path.basename(path), Path(path))

    def _extract_and_scan(self, name: str, archive: Path) -> None:
        fallback = (self._install_source[1] if self._install_source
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

        existing: dict[Path, set[str]] = {}
        for root in (core.icons_dir(), core.themes_dir()):
            try:
                existing[root] = {e.name for e in root.iterdir()}
            except OSError:
                existing[root] = set()

        for theme in self._themes:
            button = Gtk.CheckButton()
            button.set_active(True)
            kinds = " + ".join(core.KIND_LABELS[k] for k in
                               ("icons", "cursors", "gtk", "shell") if k in theme.kinds)
            subtitle = f"{kinds} · installs as “{theme.install_name}”"
            if theme.install_name in existing[core.target_dir(theme)]:
                subtitle += " · replaces the existing copy"
            row = Adw.ActionRow(use_markup=False, title=theme.display_name, subtitle=subtitle)
            row.add_prefix(button)
            row.set_activatable_widget(button)
            self._theme_list.append(row)
            self._rows.append((theme, button))

        n = len(self._themes)
        self._review_title.set_text(
            f"Found {n} theme{'s' if n != 1 else ''} in this pack"
        )

    def _on_install(self, *_args) -> None:
        selected = [theme for theme, button in self._rows if button.get_active()]
        if not selected:
            self._toast("Pick at least one theme to install.")
            return
        source = self._install_source

        def work(cancel):
            installed = []
            product_id, product_name = source or (None, None)
            try:
                for theme in selected:
                    root = core.target_dir(theme)
                    core.install_theme(theme, root, cancel=cancel)
                    installed.append(core.InstalledTheme(
                        theme.install_name, theme.display_name, theme.kinds,
                        root, theme.target))
            finally:
                # Even when cancelled or failed partway: what did get
                # installed belongs to this pack.
                if installed:
                    core.record_installed([t.key for t in installed], product_id, product_name)
            return installed

        self._run("Installing…", work, self._after_install)

    def _after_install(self, installed: list[core.InstalledTheme]) -> None:
        self._discard_staging()
        self._just_installed = installed
        self._build_done()
        self._stack.set_visible_child_name("done")
        self._refresh_installed()
        self._toast(
            f"Installed {len(installed)} theme{'s' if len(installed) != 1 else ''}"
        )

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
            widget = self._make_apply_widget(theme, used)
            if widget is not None:
                widget.remove_css_class("flat")
                widget.add_css_class("suggested-action")
                row.add_suffix(widget)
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
