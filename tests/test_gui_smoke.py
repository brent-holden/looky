"""GUI smoke test: build the window, run the main loop briefly, quit.

Run with:  python3 -I tests/test_gui_smoke.py
"""

import sys
import tempfile
import time
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO / "src"))

import gi  # noqa: E402

gi.require_version("Gtk", "4.0")
gi.require_version("Adw", "1")
from gi.repository import Adw, GLib  # noqa: E402

from looky import core  # noqa: E402
from looky.main import APP_ID, MainWindow  # noqa: E402

app = Adw.Application(application_id=APP_ID + ".SmokeTest")
state = {"stage": "start", "errors": [], "cards": 0, "after_error": None}


def on_activate(application):
    try:
        window = MainWindow(application)
        window.present()

        # the main menu's actions must exist on the window and be enabled
        # (regression: they were registered with the class-only
        # install_action, so every menu item was greyed out)
        for name in ("from-link", "from-file", "about"):
            action = window.lookup_action(name)
            assert action is not None, f"win.{name} is not registered"
            assert action.get_enabled(), f"win.{name} is disabled"
        # About and Install from link open dialogs (Install from file opens
        # the portal file chooser, so it isn't activated here)
        for name in ("about", "from-link"):
            window.activate_action(f"win.{name}", None)
            dialog = window.get_visible_dialog()
            assert dialog is not None, f"win.{name} opened no dialog"
            dialog.force_close()
        state["stage"] = "menu-ok"

        # exercise the review/done pages with a fake theme
        staging = Path(core.new_staging_dir())
        (staging / "FakePack").mkdir()
        (staging / "FakePack" / "index.theme").write_text(
            "[Icon Theme]\nName=FakePack\n"
        )
        window._themes = core.find_themes(staging)
        window._build_review()
        window._stack.set_visible_child_name("review")
        assert window._stack.get_visible_child_name() == "review"
        window._build_done()
        window._stack.set_visible_child_name("gallery")
        core._force_rmtree(staging)   # don't leave test packs in the real cache
        state["stage"] = "built-all-pages"

        # an install step that fails must show an error and leave the
        # progress page (regression: the error dialog used to crash, so the
        # app sat on "Downloading…" forever)
        def failing_step(_cancel):
            raise core.InstallError("simulated failure")

        window._run("Testing…", failing_step, lambda _r: None)
    except Exception as exc:  # noqa: BLE001
        state["errors"].append(repr(exc))
        application.quit()
        return

    # let the gallery load from the network, then check + build a detail page
    def check_gallery():
        state["cards"] = len(list(window._flow))
        if state["errors"]:
            application.quit()
            return True
        if state["cards"] == 0:
            return True  # keep waiting
        state["after_error"] = window._stack.get_visible_child_name()
        try:
            items = core.list_products(page=0)
            window._show_product(items[0])
            state["stage"] = "detail-pushed"
        except Exception as exc:  # noqa: BLE001
            state["errors"].append(repr(exc))
        application.quit()
        return False

    GLib.timeout_add(3000, check_gallery)
    GLib.timeout_add(15000, application.quit)  # hard stop


app.connect("activate", on_activate)
app.run(None)

if state["errors"]:
    print("GUI SMOKE FAIL:", state["errors"])
    raise SystemExit(1)
if state["cards"] == 0:
    print("GUI SMOKE FAIL: gallery never populated")
    raise SystemExit(1)
if state["after_error"] != "gallery":
    print(f"GUI SMOKE FAIL: after a failed step the app is on "
          f"'{state['after_error']}', not back on the gallery")
    raise SystemExit(1)
print(f"GUI SMOKE OK: {state['cards']} cards loaded, detail page "
      f"{'pushed' if state['stage'] == 'detail-pushed' else 'NOT pushed'}, "
      "menu actions work, failed step handled, all pages built, main loop ran")
raise SystemExit(0 if state["stage"] == "detail-pushed" else 1)
