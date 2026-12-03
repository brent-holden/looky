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
from gi.repository import Adw, GLib  # noqa: E402

from looky import core  # noqa: E402
from looky.main import APP_ID, MainWindow  # noqa: E402

ICONS = core.icons_dir()
assert str(ICONS).startswith(str(FAKE)), ICONS
for name in ("Demo", "Demo-dark", "Demo-light", "Other"):
    d = ICONS / name / "16x16"
    d.mkdir(parents=True)
    (ICONS / name / "index.theme").write_text(
        f"[Icon Theme]\nName={name}\nDirectories=16x16\n")
core.current_appearance = lambda: core.Appearance()   # not the host's settings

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
