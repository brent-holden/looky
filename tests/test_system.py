"""Tests for boot menu, boot splash, login screen and all-users themes.

Run with:  python3 -I tests/test_system.py

Runs the root helper *without* root against a fake system folder
(LOOKY_HELPER_ROOT); GRUB, Plymouth and initramfs commands are logged
instead of run.  Nothing outside the temporary folder is touched.
"""

import os
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

FAKE = Path(tempfile.mkdtemp(prefix="looky-test-system-"))
ROOT = FAKE / "root"
HOME = FAKE / "home"
os.environ.update(
    XDG_DATA_HOME=str(HOME / ".local/share"), XDG_CACHE_HOME=str(HOME / ".cache"),
    XDG_CONFIG_HOME=str(HOME / ".config"), HOME=str(HOME), LOOKY_NO_SETTINGS_WRITES="1",
    LOOKY_HELPER_DIRECT="1", LOOKY_HELPER_ROOT=str(ROOT),
    LOOKY_HELPER_FAKE="grub2-mkconfig,grub2-editenv,plymouth-set-default-theme,"
                      "update-alternatives,update-initramfs,gtk-update-icon-cache",
    LOOKY_HELPER_TOOLS="grub2-mkconfig,grub2-editenv,plymouth-set-default-theme,"
                       "glib-compile-resources",
    LOOKY_HELPER_FAKE_OUTPUT_grub2_editenv="menu_auto_hide=1\nsaved_entry=x\n",
)

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO / "src"))

from looky import core, system  # noqa: E402

failures: list[str] = []


def check(name, condition, detail=""):
    ok = bool(condition)
    print(f"[{'ok' if ok else 'FAIL'}] {name}" + (f" — {detail}" if detail and not ok else ""))
    if not ok:
        failures.append(name)


def expect_error(name, fn, needle=""):
    try:
        fn()
    except core.InstallError as exc:
        check(name, not needle or needle in str(exc), f"got: {exc}")
        return
    check(name, False, "no error")


def make(path: Path, text="x"):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text)
    return path


def commands() -> list[str]:
    log = ROOT / "var/lib/looky/commands.log"
    return log.read_text().splitlines() if log.exists() else []


def main() -> int:
    if os.geteuid() == 0:
        print("SKIP: run as a normal user (the helper only redirects paths when not root)")
        return 0
    # --- a fake Fedora -------------------------------------------------------------
    make(ROOT / "etc/default/grub",
         'GRUB_TIMEOUT=5\nGRUB_DEFAULT=saved\nGRUB_TERMINAL_OUTPUT="console"\n'
         'GRUB_CMDLINE_LINUX="rhgb quiet"\n')
    (ROOT / "boot/grub2").mkdir(parents=True)
    make(ROOT / "etc/plymouth/plymouthd.conf", "[Daemon]\nTheme=bgrt\n")
    make(ROOT / "usr/share/plymouth/themes/bgrt/bgrt.plymouth", "[Plymouth Theme]\nName=BGRT\n")
    make(ROOT / "usr/share/themes/Adwaita/gtk-3.0/gtk.css")          # came with the system
    base = FAKE / "gs-src"
    make(base / "gnome-shell-dark.css", "/* gnome dark */")
    make(base / "gnome-shell-light.css", "/* gnome light */")
    make(base / "gnome-shell-high-contrast.css", "/* hc */")
    make(base / "workspace-placeholder.svg", "<svg/>")
    manifest = make(base / "r.xml", '<?xml version="1.0"?><gresources><gresource prefix='
                    '"/org/gnome/shell/theme"><file>gnome-shell-dark.css</file><file>'
                    'gnome-shell-light.css</file><file>gnome-shell-high-contrast.css</file>'
                    '<file>workspace-placeholder.svg</file></gresource></gresources>')
    gresource = ROOT / "usr/share/gnome-shell/gnome-shell-theme.gresource"
    gresource.parent.mkdir(parents=True)
    have_compiler = shutil.which("glib-compile-resources") is not None
    if have_compiler:
        subprocess.run(["glib-compile-resources", "--sourcedir", str(base), "--target",
                        str(gresource), str(manifest)], check=True)
    original_gdm = gresource.read_bytes() if have_compiler else b""

    check("available in test mode", system.available())

    # --- detecting boot themes in a pack ---------------------------------------------
    pack = FAKE / "pack"
    make(pack / "Vimix/theme.txt", 'desktop-image: "background.png"\n+ boot_menu {\n}\n')
    make(pack / "Vimix/background.png", "png")
    os.symlink("/etc/shadow", pack / "Vimix/evil")
    os.symlink("background.png", pack / "Vimix/bg-link.png")
    make(pack / "splash-dir/cool-splash.plymouth",
         "[Plymouth Theme]\nName=Cool Splash\nModuleName=script\n")
    make(pack / "splash-dir/cool-splash.script", "")
    make(pack / "NotGrub/theme.txt", "just a readme")
    found = {t.install_name: t for t in core.find_themes(pack)}
    check("GRUB theme detected", found.get("Vimix") and found["Vimix"].target == "grub")
    check("Plymouth theme installs under its .plymouth name",
          found.get("cool-splash") and found["cool-splash"].target == "plymouth"
          and found["cool-splash"].system_only)
    check("a random theme.txt isn't a GRUB theme", "NotGrub" not in found)

    # --- GRUB -----------------------------------------------------------------------
    ops = system.install_ops(found["Vimix"], product_id="123")
    system.run_plan(ops + [{"op": "grub-apply", "name": "Vimix"}])
    installed = ROOT / "boot/grub2/themes/Vimix"
    check("GRUB theme installed with marker", (installed / "theme.txt").is_file()
          and (installed / ".looky-installed").is_file())
    check("links leading outside dropped, inside kept",
          not os.path.lexists(installed / "evil") and (installed / "bg-link.png").is_symlink())
    text = (ROOT / "etc/default/grub").read_text()
    check("GRUB_THEME set", 'GRUB_THEME="/boot/grub2/themes/Vimix/theme.txt"' in text, text)
    check("console output switched to gfxterm", 'GRUB_TERMINAL_OUTPUT="gfxterm"' in text)
    check("other settings untouched", 'GRUB_CMDLINE_LINUX="rhgb quiet"' in text)
    check("config regenerated, hidden menu shown",
          "grub2-mkconfig -o /boot/grub2/grub.cfg" in commands()
          and "grub2-editenv - unset menu_auto_hide" in commands(), commands())
    check("current GRUB theme read without root", system.grub_current() == "Vimix")
    check("restorable", system.grub_restorable())
    expect_error("can't remove the GRUB theme in use",
                 lambda: system.run_plan([{"op": "remove", "kind": "grub", "name": "Vimix"}]),
                 "in use")
    system.run_plan([{"op": "grub-restore"}])
    check("GRUB settings restored exactly",
          (ROOT / "etc/default/grub").read_text().startswith('GRUB_TIMEOUT=5\nGRUB_DEFAULT=saved')
          and "GRUB_THEME" not in (ROOT / "etc/default/grub").read_text()
          and "grub2-editenv - set menu_auto_hide=1" in commands())
    check("nothing left to restore", not system.grub_restorable() and system.grub_current() == "")
    system.run_plan([{"op": "remove", "kind": "grub", "name": "Vimix"}])
    check("GRUB theme removed", not installed.exists())

    # failing regeneration leaves /etc/default/grub as it was
    system.run_plan(ops)
    before = (ROOT / "etc/default/grub").read_text()
    os.environ["LOOKY_HELPER_FAKE"] = os.environ["LOOKY_HELPER_FAKE"].replace("grub2-mkconfig,", "")
    os.environ["LOOKY_HELPER_TOOLS"] = "update-grub"     # "exists" but fails to run
    expect_error("regeneration failure reported",
                 lambda: system.run_plan([{"op": "grub-apply", "name": "Vimix"}]), "update-grub")
    check("…and the settings are put back", (ROOT / "etc/default/grub").read_text() == before)
    os.environ["LOOKY_HELPER_FAKE"] += ",grub2-mkconfig"
    os.environ["LOOKY_HELPER_TOOLS"] = ("grub2-mkconfig,grub2-editenv,"
                                        "plymouth-set-default-theme,glib-compile-resources")

    # --- Plymouth ----------------------------------------------------------------------
    system.run_plan(system.install_ops(found["cool-splash"])
                    + [{"op": "plymouth-apply", "name": "cool-splash"}])
    check("splash installed", (ROOT / "usr/share/plymouth/themes/cool-splash/"
                               "cool-splash.plymouth").is_file())
    check("splash set and initramfs rebuilt",
          "plymouth-set-default-theme -R cool-splash" in commands())
    names = dict(system.plymouth_themes())
    check("splash list marks Looky's", names == {"bgrt": False, "cool-splash": True}, names)
    check("restorable splash", system.plymouth_restorable())
    system.run_plan([{"op": "plymouth-restore"}])
    check("previous splash back", "plymouth-set-default-theme -R bgrt" in commands())
    expect_error("can't remove a system splash",
                 lambda: system.run_plan([{"op": "remove", "kind": "plymouth", "name": "bgrt"}]),
                 "didn't come from Looky")

    # --- all users ------------------------------------------------------------------------
    gtk = FAKE / "gtkpack/Nice"
    make(gtk / "gtk-3.0/gtk.css")
    make(gtk / "gnome-shell/gnome-shell.css", "#panel { background: red; }")
    make(gtk / "gnome-shell/assets/a.svg", "<svg/>")
    theme = core.find_themes(gtk.parent)[0]
    system.run_plan(system.install_ops(theme, all_users=True))
    check("installed for all users", [t.dir_name for t in system.all_users_themes()] == ["Nice"])
    check("not offered when not for all users", system.install_ops(theme) == [])
    expect_error("won't replace a theme that came with the system",
                 lambda: system.run_plan([{"op": "install", "kind": "themes",
                                           "src": str(gtk), "name": "Adwaita"}]),
                 "didn't come from Looky")
    expect_error("bad names refused",
                 lambda: system.run_plan([{"op": "install", "kind": "themes",
                                           "src": str(gtk), "name": "../../etc"}]),
                 "acceptable")
    expect_error("unknown steps refused",
                 lambda: system.run_plan([{"op": "rm-rf"}]), "Unknown")
    system.run_plan([{"op": "remove", "kind": "themes", "name": "Nice"}])
    check("removed for all users", system.all_users_themes() == [])

    # --- login screen -----------------------------------------------------------------------
    if have_compiler:
        system.run_plan([{"op": "gdm-apply", "src": str(gtk), "name": "Nice"}])
        from gi.repository import Gio
        res = Gio.Resource.load(str(gresource))

        def data(name):
            return res.lookup_data("/org/gnome/shell/theme/" + name, 0).get_data().decode()
        check("login screen uses the theme's CSS (dark and light)",
              "red" in data("gnome-shell-dark.css") and "red" in data("gnome-shell-light.css"))
        check("high contrast and other files kept, assets added",
              data("gnome-shell-high-contrast.css") == "/* hc */"
              and data("workspace-placeholder.svg") == "<svg/>" and data("assets/a.svg"))
        state = system.gdm_state()
        check("login screen state", state.theme == "Nice" and not state.replaced)
        # a gnome-shell update replaces the file: noticed, and restore keeps it
        gresource.write_bytes(original_gdm + b"")
        check("update noticed", system.gdm_state().replaced)
        system.run_plan([{"op": "gdm-apply", "src": str(gtk), "name": "Nice"}])
        system.run_plan([{"op": "gdm-restore"}])
        check("login screen restored", gresource.read_bytes() == original_gdm
              and system.gdm_state().theme == "")
        expect_error("nothing to restore",
                     lambda: system.run_plan([{"op": "gdm-restore"}]), "default")
        # a pack that ships a ready-made resource
        ready = FAKE / "gdmpack/Ready"
        ready.mkdir(parents=True)
        shutil.copy(gresource, ready / "gnome-shell-theme.gresource")
        gdm_theme = core.find_themes(ready.parent)[0]
        check("ready-made login resource detected", gdm_theme.target == "gdm")
        system.run_plan(system.install_ops(gdm_theme))
        check("ready-made resource applied", system.gdm_state().theme == "Ready")
        system.run_plan([{"op": "gdm-restore"}])
    else:
        print("[skip] login screen (no glib-compile-resources)")

    # --- records -------------------------------------------------------------------------------
    system.record(["grub/Vimix"], core.InstallSource("123", "Vimix Pack"))
    check("system records", system.grub_themes() == ["Vimix"] and system.product_ids() == {"123"})
    system.record(["plymouth/x"], None)
    check("installs from a file are recorded too", "plymouth/x" in system.load_records())
    system.forget("grub/Vimix")
    check("forgotten", system.grub_themes() == [])

    print()
    if failures:
        print(f"{len(failures)} FAILED: " + ", ".join(failures) + f"\nfiles kept in {FAKE}")
        return 1
    shutil.rmtree(FAKE, ignore_errors=True)
    print("all passed")
    return 0


if __name__ == "__main__":
    sys.exit(main())
