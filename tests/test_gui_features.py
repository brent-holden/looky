"""GUI test for 1.6's features: update badges, saved looks, favorites,
review-page previews and "apply after installing".

Run with:  python3 -I tests/test_gui_features.py

Offline: the gnome-look.org API is replaced with fakes, and everything
lives in a throwaway home.
"""

import os
import struct
import sys
import tempfile
from pathlib import Path

FAKE = Path(tempfile.mkdtemp(prefix="looky-test-gui-features-"))
os.environ["XDG_DATA_HOME"] = str(FAKE / "share")
os.environ["XDG_CACHE_HOME"] = str(FAKE / "cache")
os.environ["XDG_CONFIG_HOME"] = str(FAKE / "config")
os.environ["HOME"] = str(FAKE)
os.environ["LOOKY_NO_SETTINGS_WRITES"] = "1"

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO / "src"))

import gi  # noqa: E402

gi.require_version("Gtk", "4.0")
gi.require_version("Adw", "1")
gi.require_version("GdkPixbuf", "2.0")
from gi.repository import Adw, GdkPixbuf, GLib, Gtk  # noqa: E402

from looky import core, library  # noqa: E402
from looky.main import APP_ID, CATEGORY_IDS, FAVORITES, MainWindow  # noqa: E402

ICONS = core.icons_dir()
assert str(ICONS).startswith(str(FAKE)), ICONS


def icon_theme(base: Path, name: str) -> Path:
    d = base / name
    (d / "48x48" / "places").mkdir(parents=True)
    (d / "index.theme").write_text(
        f"[Icon Theme]\nName={name}\nDirectories=48x48/places\n"
        "[48x48/places]\nSize=48\nType=Fixed\n")
    return d


for name in ("Tela", "Tela-dark"):
    icon_theme(ICONS, name)
core.record_installed(["icons/Tela", "icons/Tela-dark"], "111", "Tela Pack",
                      file_name="tela.tar.xz", md5="a" * 32)

NEWER = core.Product(id="111", name="Tela Pack", files=[core.RemoteFile(
    "tela.tar.xz", "https://files.pling.com/t.tar.xz", 1, "b" * 32)],
    changed="2026-12-01T00:00:00+00:00")
FAV = core.ProductSummary(id="42", name="Starred Pack", author="me", score=90,
                          downloads=1, summary="", changed="", preview="", previews=())

core.list_products = lambda *a, **k: []                 # no network
core.fetch_product = lambda pid: NEWER
core.check_updates = lambda *a, **k: {"111": NEWER}
core.current_appearance = lambda: core.Appearance(icons="Tela")
library.save_look(library.Look("Evening", {"icons": "Tela-dark", "gtk": "Adwaita"}))

# a pack to review: an icon theme with a PNG icon, and a cursor theme
PACK = FAKE / "pack"
theme = icon_theme(PACK, "Fresh")
pixbuf = GdkPixbuf.Pixbuf.new(GdkPixbuf.Colorspace.RGB, True, 8, 48, 48)
pixbuf.fill(0x3366FFFF)
pixbuf.savev(str(theme / "48x48" / "places" / "folder.png"), "png", [], [])
cursors = PACK / "Pointer" / "cursors"
cursors.mkdir(parents=True)
size = 32
cursor = struct.pack("<4sIII", b"Xcur", 16, 0x10000, 1)
cursor += struct.pack("<III", 0xFFFD0002, size, 28)
cursor += struct.pack("<IIIIIIIII", 36, 0xFFFD0002, size, 1, size, size, 0, 0, 0)
cursor += b"\xff" * (size * size * 4)
(cursors / "left_ptr").write_bytes(cursor)

app = Adw.Application(application_id=APP_ID + ".FeaturesTest")
results: list[tuple[str, bool]] = []


def check(name, ok):
    results.append((name, bool(ok)))


def descendants(widget):
    stack = [widget.get_first_child()] if widget else []
    while stack:
        w = stack.pop()
        if w is None:
            continue
        yield w
        stack += [w.get_first_child(), w.get_next_sibling()]


def row_titles(window):
    return [w.get_title() for g in window._installed_groups for w in descendants(g)
            if isinstance(w, (Adw.ExpanderRow, Adw.ActionRow)) and w.get_title()]


def labels(window):
    return [w.get_label() for g in window._installed_groups for w in descendants(g)
            if isinstance(w, Gtk.Label)]


def on_activate(application):
    window = MainWindow(application)
    window.present()
    steps = []
    applied = []

    def step(delay_ms):
        def deco(fn):
            steps.append((delay_ms, fn))
            return fn
        return deco

    @step(1500)
    def installed_tab():
        check("update found for the installed pack", set(window._updates) == {"111"})
        titles = row_titles(window)
        check("Updates group lists the pack", titles.count("Tela Pack") >= 2)
        check("saved look listed", "Evening" in titles)
        check("update badge on the family", "Update" in labels(window))
        check("Flatpak Apps row (flatpak available) or absent",
              "Flatpak Apps" in titles or not __import__("shutil").which("flatpak"))

    @step(300)
    def favorites():
        library.set_favorite(FAV, True)
        window._favorite_ids = library.favorite_ids()
        window._category_drop.set_selected(CATEGORY_IDS.index(FAVORITES))

    @step(500)
    def favorites_shown():
        cards = list(window._flow)
        check("favorites view shows the starred pack", len(cards) == 1)
        window._search.set_text("nomatch")
        window._reload_gallery()
        check("favorites search filters", len(list(window._flow)) == 0
              and window._empty_label.get_visible())
        window._search.set_text("")
        window._category_drop.set_selected(0)

    @step(300)
    def review():
        window._apply_after = True
        window._after_scan((core.find_themes(PACK), False, 0))

    @step(1200)
    def review_shown():
        check("review page shown", window._stack.get_visible_child_name() == "review")
        images = [w for w in descendants(window._theme_list) if isinstance(w, Gtk.Image)
                  and w.get_paintable() is not None]
        check("icon and cursor previews on the rows", len(images) >= 2)
        model = window._apply_drop.get_model()
        check("apply choices: nothing + each theme", model.get_n_items() == 3)
        check("Install and Apply preselects the first theme",
              window._apply_drop.get_selected() == 1)
        for _theme, button in window._rows:
            button.set_active(False)        # applying still installs it
        window._on_install()

    @step(1200)
    def installed():
        check("chosen theme installed even though unticked", (ICONS / "Fresh").is_dir())
        check("only that one", not (ICONS / "Pointer").exists())
        check("done page", window._stack.get_visible_child_name() == "done")
        core.apply_roles = lambda roles: applied.append(dict(roles)) or {}
        window._apply_look(library.load_looks()[0])

    @step(800)
    def look_applied():
        check("look applied with its roles",
              applied and applied[-1].get("icons") == "Tela-dark"
              and applied[-1].get("gtk") == "Adwaita")
        # the dialogs build without errors
        core.list_products = lambda *a, **k: [FAV]
        unlinked = core.ThemeFamily("name:fresh", "Fresh", (core.list_installed()[0],))
        window._link_dialog(unlinked)
        window._save_look_dialog()
        window._on_import_look()
        window._import_code(library.encode_look(library.load_looks()[0]))
        window._share_look(library.load_looks()[0])
        check("link / save / import / share dialogs built", True)

    @step(800)
    def dialogs_open():
        dialogs = []
        widget = window.get_visible_dialog()
        while widget is not None and len(dialogs) < 10:
            dialogs.append(widget)
            widget.force_close()
            widget = window.get_visible_dialog()
        check("dialogs presented", len(dialogs) >= 4)
        window.close()

    def run_next():
        if not steps:
            return False
        delay, fn = steps.pop(0)

        def fire():
            try:
                fn()
            except Exception as exc:  # noqa: BLE001
                check(f"step {fn.__name__} raised {exc!r}", False)
                application.quit()
                return False
            run_next()
            return False

        GLib.timeout_add(delay, fire)
        return False

    run_next()
    GLib.timeout_add(20000, application.quit)  # hard stop


app.connect("activate", on_activate)
app.run(None)

failed = [n for n, ok in results if not ok]
for name, ok in results:
    print(f"[{'ok' if ok else 'FAIL'}] {name}")
print("\nall GUI feature tests passed" if not failed else f"\n{len(failed)} FAILED")
if not failed:
    core._force_rmtree(FAKE)
else:
    print(f"test files kept in {FAKE}")
raise SystemExit(1 if failed or not results else 0)
