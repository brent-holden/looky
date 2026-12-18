"""GUI test for boot menu / boot splash / login screen themes.

Run with:  python3 -I tests/test_gui_system.py

The root helper runs without root against a fake system folder; GRUB and
Plymouth commands are only logged.  Offline.
"""

import os
import sys
import tempfile
from pathlib import Path

if os.geteuid() == 0:
    print("SKIP: run as a normal user (as root the helper would use the real system)")
    raise SystemExit(0)

FAKE = Path(tempfile.mkdtemp(prefix="looky-test-gui-system-"))
ROOT = FAKE / "root"
os.environ.update(
    XDG_DATA_HOME=str(FAKE / "share"), XDG_CACHE_HOME=str(FAKE / "cache"),
    XDG_CONFIG_HOME=str(FAKE / "config"), HOME=str(FAKE), LOOKY_NO_SETTINGS_WRITES="1",
    LOOKY_HELPER_DIRECT="1", LOOKY_HELPER_ROOT=str(ROOT),
    LOOKY_HELPER_FAKE="grub2-mkconfig,grub2-editenv,plymouth-set-default-theme",
    LOOKY_HELPER_TOOLS="grub2-mkconfig,grub2-editenv,plymouth-set-default-theme",
)

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO / "src"))

import gi  # noqa: E402

gi.require_version("Gtk", "4.0")
gi.require_version("Adw", "1")
from gi.repository import Adw, GLib  # noqa: E402

from looky import core, system  # noqa: E402
from looky.main import APP_ID, CATEGORY_IDS, MainWindow, SYSTEM_OK  # noqa: E402


def make(path: Path, text="x"):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text)


make(ROOT / "etc/default/grub", 'GRUB_TIMEOUT=5\nGRUB_TERMINAL_OUTPUT="console"\n')
(ROOT / "boot/grub2").mkdir(parents=True)
make(ROOT / "etc/plymouth/plymouthd.conf", "[Daemon]\nTheme=bgrt\n")
make(ROOT / "usr/share/plymouth/themes/bgrt/bgrt.plymouth", "[Plymouth Theme]\nName=BGRT\n")
PACK = FAKE / "pack"
make(PACK / "Vimix/theme.txt", "+ boot_menu {\n}\n")
make(PACK / "MyIcons/index.theme", "[Icon Theme]\nName=MyIcons\nDirectories=16\n[16]\nSize=16\n")

core.list_products = lambda *a, **k: []
core.check_updates = lambda *a, **k: {}
core.current_appearance = lambda: core.Appearance()

app = Adw.Application(application_id=APP_ID + ".SystemTest")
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


def rows(window):
    return {w.get_title(): w for g in window._installed_groups for w in descendants(g)
            if isinstance(w, (Adw.ExpanderRow, Adw.ActionRow)) and w.get_title()}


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
        check("root features on (test mode)", SYSTEM_OK)
        check("boot and login categories offered", "109" in CATEGORY_IDS and "131" in CATEGORY_IDS)
        found = rows(window)
        check("boot menu row", found.get("Boot Menu (GRUB)")
              and found["Boot Menu (GRUB)"].get_subtitle() == "No theme")
        check("boot splash row shows the current one",
              found.get("Boot Splash (Plymouth)")
              and found["Boot Splash (Plymouth)"].get_subtitle() == "bgrt")
        check("login screen row", found.get("Login Screen (GDM)")
              and found["Login Screen (GDM)"].get_subtitle() == "GNOME's own")
        window._after_scan((core.find_themes(PACK), False, 0))

    @step(600)
    def review():
        boxes = {t.install_name: b for t, b in window._rows}
        check("boot theme not ticked by default, icons are",
              not boxes["Vimix"].get_active() and boxes["MyIcons"].get_active())
        check("all-users switch offered", window._all_users_row.get_visible())
        names = [t.install_name for t in window._themes]
        window._apply_drop.set_selected(names.index("Vimix") + 1)   # apply the GRUB theme
        window._on_install()

    @step(2500)
    def installed():
        check("GRUB theme installed in the fake system",
              (ROOT / "boot/grub2/themes/Vimix/theme.txt").is_file())
        check("and applied", system.grub_current() == "Vimix")
        check("icons installed for the user as usual", (core.icons_dir() / "MyIcons").is_dir())
        check("Installed tab shown", window._views.get_visible_child_name() == "installed")

    @step(1200)
    def shows_in_use():
        found = rows(window)
        check("boot menu row shows the theme", found["Boot Menu (GRUB)"].get_subtitle() == "Vimix")
        check("installed GRUB theme listed", "Vimix" in found)
        window._system_action([{"op": "grub-restore"}], "Restoring…", "Restored")

    @step(2000)
    def restored():
        check("restore puts the settings back",
              system.grub_current() == "" and not system.grub_restorable())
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
    GLib.timeout_add(20000, application.quit)


app.connect("activate", on_activate)
app.run(None)

failed = [n for n, ok in results if not ok]
for name, ok in results:
    print(f"[{'ok' if ok else 'FAIL'}] {name}")
print("\nall GUI system tests passed" if not failed else f"\n{len(failed)} FAILED")
if not failed:
    core._force_rmtree(FAKE)
raise SystemExit(1 if failed or not results else 0)
