"""GUI test for the Installed view: remove → undo → remove → purge.

Run with:  python3 -I tests/test_gui_manage.py

Points XDG_DATA_HOME at a throwaway folder with fake themes, so the real
~/.local/share/icons is never touched.
"""

import os
import sys
import tempfile
from pathlib import Path

FAKE = Path(tempfile.mkdtemp(prefix="looky-test-gui-manage-"))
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
from gi.repository import Adw, GLib, Gtk  # noqa: E402

from looky import core  # noqa: E402
from looky.main import APP_ID, MainWindow  # noqa: E402

ICONS = core.icons_dir()
assert str(ICONS).startswith(str(FAKE)), ICONS
for name in ("Demo", "Demo-dark", "Demo-light", "Other"):
    d = ICONS / name / "16x16"
    d.mkdir(parents=True)
    (ICONS / name / "index.theme").write_text(
        f"[Icon Theme]\nName={name}\nDirectories=16x16\n")
GTK_DIR = core.themes_dir() / "Gloss-Dark"
for sub in ("gtk-3.0", "gtk-4.0"):
    (GTK_DIR / sub).mkdir(parents=True)
    (GTK_DIR / sub / "gtk.css").write_text("/* gloss */")
# not the host's settings: GTK 3 on Gloss-Dark, GTK 4 left at the default
core.current_appearance = lambda: core.Appearance(gtk="Gloss-Dark")
applied: list[dict] = []
core.apply_roles = lambda roles: (applied.append(dict(roles)), {})[1]

app = Adw.Application(application_id=APP_ID + ".ManageTest")
results: list[tuple[str, bool]] = []


def check(name, ok):
    results.append((name, bool(ok)))


def exists(name):
    return (ICONS / name).exists()


def group_titles(window):
    titles, stack = [], [g.get_first_child() for g in window._installed_groups]
    while stack:
        w = stack.pop()
        if w is None:
            continue
        if isinstance(w, (Adw.ExpanderRow, Adw.ActionRow)) and w.get_title():
            titles.append(w.get_title())
        stack += [w.get_first_child(), w.get_next_sibling()]
    return titles


def widgets(window):
    stack = [g for g in window._installed_groups]
    while stack:
        w = stack.pop(0)
        yield w
        child = w.get_first_child()
        while child is not None:
            stack.append(child)
            child = child.get_next_sibling()


def row(window, title, kind=Adw.PreferencesRow):
    return next(w for w in widgets(window) if isinstance(w, kind)
                and getattr(w, "get_title", lambda: None)() == title)


def inside(widget, kind):
    found, stack = [], [widget.get_first_child()]
    while stack:
        w = stack.pop()
        if w is None:
            continue
        if isinstance(w, kind):
            found.append(w)
        stack += [w.get_first_child(), w.get_next_sibling()]
    return found


def on_activate(application):
    window = MainWindow(application)
    window.present()
    steps = []

    def step(delay_ms):
        def deco(fn):
            steps.append((delay_ms, fn))
            return fn
        return deco

    @step(1500)
    def apply_controls():
        demo = row(window, "Demo", Adw.ExpanderRow)
        pickers = [b for b in inside(demo, Gtk.MenuButton) if b.has_css_class("apply-pill")]
        check("family row has Apply ▾ without expanding", len(pickers) == 1)
        variants = inside(pickers[0].get_popover(), Gtk.ListBoxRow)
        check("variant picker lists every variant",
              sorted(r.theme.dir_name for r in variants) == ["Demo", "Demo-dark", "Demo-light"])
        variants[1].activate()
        check("picking a variant applies it as the icon theme",
              applied[-1:] == [{"icons": variants[1].theme.dir_name}])
        other = row(window, "Other", Adw.ActionRow)
        buttons = [b for b in inside(other, Gtk.Button) if b.has_css_class("apply-pill")]
        check("single theme row has an Apply pill", len(buttons) == 1)
        check("the row itself activates Apply", other.get_activatable_widget() is buttons[0])
        check("no trash button on the row (Remove is in ⋮)",
              not any(b.get_icon_name() == "user-trash-symbolic"
                      for b in inside(other, Gtk.Button)))
        buttons[0].emit("clicked")
        check("Apply sets the icon theme", applied[-1:] == [{"icons": "Other"}])
        icons = row(window, "Icons", Adw.ComboRow)
        names = [icons.get_model().get_string(i) for i in range(icons.get_model().get_n_items())]
        check("Icons dropdown offers default + installed",
              names == ["Adwaita (Default)", "Demo", "Demo-dark", "Demo-light", "Other"])
        icons.set_selected(names.index("Demo-light"))
        check("choosing in the dropdown applies it", applied[-1:] == [{"icons": "Demo-light"}])

    @step(10)
    def mismatch():
        warn = row(window, "Your Apps Don't All Match", Adw.ActionRow)
        check("mismatch row explains GTK 4 differs",
              "GTK 4 apps use the default look" in warn.get_subtitle())
        fix = [b for b in inside(warn, Gtk.Button) if b.get_label() == "Fix"]
        check("mismatch row has a Fix button", len(fix) == 1)
        applied.clear()
        fix[0].emit("clicked")

    @step(600)
    def fixed():
        check("Fix applies the GTK theme everywhere",
              applied[-1:] == [{"gtk": "Gloss-Dark", "gtk4": "Gloss-Dark",
                                "scheme": "prefer-dark"}])
        gloss = row(window, "Gloss-Dark", Adw.ActionRow)
        pills = [b for b in inside(gloss, Gtk.Button) if b.has_css_class("apply-pill")]
        check("GTK theme only half in use still offers Apply", len(pills) == 1)
        check("Apply's tooltip says all apps", "all apps" in pills[0].get_tooltip_text())
        applied.clear()
        pills[0].emit("clicked")

    @step(600)
    def applied_everywhere():
        check("Apply on a GTK theme applies it everywhere",
              applied[-1:] == [{"gtk": "Gloss-Dark", "gtk4": "Gloss-Dark",
                                "scheme": "prefer-dark"}])

    @step(1500)
    def listed():
        titles = group_titles(window)
        check("Installed view groups Demo variants", "Demo" in titles)
        window._remove_themes([ICONS / "Demo-dark", ICONS / "Demo-light"], "2 Demo themes")

    @step(800)
    def staged():
        check("remove hides themes immediately",
              not exists("Demo-dark") and not exists("Demo-light"))
        check("one removal pending undo", len(window._pending_removals) == 1)
        window._undo_removal(next(iter(window._pending_removals)), "2 Demo themes")

    @step(800)
    def undone():
        check("undo restores themes", exists("Demo-dark") and exists("Demo-light"))
        check("nothing pending after undo", not window._pending_removals)
        window._remove_themes([ICONS / "Other"], "Other")

    @step(800)
    def removed_again():
        removal = next(iter(window._pending_removals))
        window._finish_removal(removal)   # what the toast's "dismissed" does
        steps.insert(0, (800, lambda: check(
            "dismissed toast deletes for good",
            not any(b.exists() for b in removal.batches) and not exists("Other"))))

    @step(800)
    def close_with_pending():
        window._remove_themes([ICONS / "Demo"], "Demo")
        steps.insert(0, (800, lambda: window.close()))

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

trash = ICONS / ".looky-trash"
leftover = list(trash.iterdir()) if trash.is_dir() else []
check("closing with a pending removal finishes the delete",
      not exists("Demo") and not leftover)
check("untouched theme survives", exists("Demo-dark"))

failed = [n for n, ok in results if not ok]
for name, ok in results:
    print(f"[{'ok' if ok else 'FAIL'}] {name}")
print("\nall GUI manage tests passed" if not failed else f"\n{len(failed)} FAILED")
if not failed:
    core._force_rmtree(FAKE)
else:
    print(f"test files kept in {FAKE}")
raise SystemExit(1 if failed else 0)
