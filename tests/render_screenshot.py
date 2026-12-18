"""Render the app window to a PNG so the card layout can be inspected.

Run with:  tests/headless.sh python3 -I tests/render_screenshot.py [output.png]
Presents the real window for a few seconds (gallery loads from the
network), snapshots it, saves the image, and quits.
"""

import sys
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO / "src"))

import gi  # noqa: E402

gi.require_version("Gtk", "4.0")
gi.require_version("Adw", "1")
gi.require_version("Gsk", "4.0")
from gi.repository import Adw, GLib, Gsk, Gtk  # noqa: E402

from looky.main import MainWindow  # noqa: E402

OUT = Path(sys.argv[1] if len(sys.argv) > 1 else "/tmp/looky-render.png")
WAIT_MS = int(sys.argv[2]) if len(sys.argv) > 2 else 6000

# a distinct id so we don't just activate a possibly-running real instance
app = Adw.Application(application_id="io.github.brent_holden.Looky.Screenshot")


def render_and_quit(window) -> bool:
    surface = window.get_surface()
    width, height = window.get_width(), window.get_height()
    try:
        paintable = Gtk.WidgetPaintable.new(window)
        image = paintable.get_current_image()
        if image is None:
            raise RuntimeError("widget paintable has no current image")
        snapshot = Gtk.Snapshot()
        image.snapshot(snapshot, width, height)
        node = snapshot.to_node()
        if node is None:
            raise RuntimeError("snapshot produced no render node")
        renderer = Gsk.Renderer.new_for_surface(surface)
        texture = renderer.render_texture(node, None)
        renderer.unrealize()
        texture.save_to_png(str(OUT))
        print(f"saved {OUT} ({width}x{height})", flush=True)
    except Exception as exc:  # noqa: BLE001
        print(f"RENDER FAILED: {exc!r}", flush=True)
    app.quit()
    return False


VIEW = sys.argv[3] if len(sys.argv) > 3 else "gallery"


def open_detail(window) -> bool:
    from looky import core

    items = core.list_products(page=0)
    # pick a pack with several screenshots so the strip shows up
    item = next((i for i in items if len(i.previews) > 2), items[0])
    window._show_product(item)
    return False


def expand_biggest(window) -> bool:
    rows = []
    stack = [g.get_first_child() for g in window._installed_groups]
    while stack:   # walk the widget tree for expander rows
        w = stack.pop()
        if w is None:
            continue
        if isinstance(w, Adw.ExpanderRow):
            rows.append(w)
        stack.append(w.get_first_child())
        stack.append(w.get_next_sibling())
    if rows:
        rows[-1].set_expanded(True)   # alphabetical: Tela… is near the end
    return False


def on_activate(application):
    # stock look for docs, whatever theme the desktop uses
    settings = Gtk.Settings.get_default()
    settings.props.gtk_icon_theme_name = "Adwaita"
    Adw.StyleManager.get_default().set_color_scheme(Adw.ColorScheme.FORCE_LIGHT)
    window = MainWindow(application)
    window.set_default_size(920, 720)
    window.present()
    if VIEW == "browse-gtk":   # third category: GTK Themes
        GLib.timeout_add(300, lambda: window._category_drop.set_selected(2) or False)
    if VIEW == "detail":
        GLib.timeout_add(1500, open_detail, window)
    elif VIEW.startswith("installed"):
        def show_installed():
            window._views.set_visible_child_name("installed")
            if VIEW == "installed-expanded":   # open the biggest family
                GLib.timeout_add(1500, expand_biggest, window)
            return False
        GLib.timeout_add(500, show_installed)
    GLib.timeout_add(WAIT_MS, render_and_quit, window)


app.connect("activate", on_activate)
app.run(None)
