"""End-to-end tests for looky.core.

Run with:  python3 -I tests/test_core.py

Uses a fake XDG home so nothing touches the real ~/.local/share/icons.
"""

import io
import os
import sys
import tarfile
import tempfile
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO / "src"))

from looky import core  # noqa: E402

PAPYRUS_ID = "1166289"  # a well-known, multi-file product on gnome-look.org

failures: list[str] = []


def check(name: str, condition: bool, detail: str = "") -> None:
    status = "ok" if condition else "FAIL"
    print(f"[{status}] {name}" + (f" — {detail}" if detail and not condition else ""))
    if not condition:
        failures.append(name)


def expect_error(name: str, fn, needle: str = "") -> None:
    try:
        fn()
    except core.InstallError as exc:
        check(name, not needle or needle in str(exc), f"got: {exc}")
        return
    check(name, False, "no InstallError raised")


def main() -> int:
    fake = Path(tempfile.mkdtemp(prefix="looky-test-fakehome-"))
    os.environ["XDG_DATA_HOME"] = str(fake / ".local" / "share")
    os.environ["XDG_CACHE_HOME"] = str(fake / ".cache")
    os.environ["XDG_CONFIG_HOME"] = str(fake / ".config")
    os.environ["HOME"] = str(fake)                    # ~/.themes lives here too
    os.environ["LOOKY_NO_SETTINGS_WRITES"] = "1"   # never touch the desktop
    icons = core.icons_dir()
    if not str(icons).startswith(str(fake)):
        print(f"ABORT: icons_dir() is {icons}, not inside the fake home")
        return 2

    # --- detecting what kind of theme a folder is ------------------------
    import shutil

    def make(base, rel, text="x"):
        p = base / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(text)
        return p

    pack = Path(tempfile.mkdtemp(prefix="looky-test-kinds-"))
    make(pack, "MyIcons/index.theme", "[Icon Theme]\nName=My Icons\nDirectories=16x16\n")
    make(pack, "MyIcons/16x16/a.svg")
    make(pack, "MyCursor/cursors/left_ptr")                     # no index.theme at all
    make(pack, "Combo/index.theme", "[Desktop Entry]\nType=X-GNOME-Metatheme\nName=Combo\n")
    make(pack, "Combo/gtk-3.0/gtk.css")
    make(pack, "Combo/gtk-4.0/gtk.css")
    make(pack, "Combo/gnome-shell/gnome-shell.css")
    make(pack, "ShellOnly/index.theme", "[Desktop Entry]\nName=ShellOnly\n")
    make(pack, "ShellOnly/gnome-shell/gnome-shell.css")
    make(pack, "NotATheme/readme.txt")
    found = {t.install_name: t for t in core.find_themes(pack)}
    check("kinds: icon theme", found.get("MyIcons") and found["MyIcons"].kinds == {"icons"})
    check("kinds: cursor theme without index.theme",
          found.get("MyCursor") and found["MyCursor"].kinds == {"cursors"}
          and found["MyCursor"].target == "icons")
    check("kinds: one folder that is GTK + Shell",
          found.get("Combo") and found["Combo"].kinds == {"gtk", "shell"}
          and found["Combo"].target == "themes")
    check("kinds: [Desktop Entry] index.theme is not an icon theme",
          found.get("ShellOnly") and found["ShellOnly"].kinds == {"shell"})
    check("kinds: plain folders ignored", "NotATheme" not in found)

    flat = Path(tempfile.mkdtemp(prefix="looky-test-flat-"))
    make(flat, "gnome-shell/gnome-shell.css")                   # files at archive top
    loose = core.find_themes(flat, fallback_name="Cool Shell 2")
    check("kinds: top-level theme named from the pack",
          [t.install_name for t in loose] == ["Cool-Shell-2"], str(loose))

    src = Path(tempfile.mkdtemp(prefix="looky-test-src-"))
    make(src, "Some-theme/install.sh", "#!/bin/sh\n")
    make(src, "Some-theme/src/gtk/_colors.scss")
    check("source: build-script packs recognised",
          not core.find_themes(src) and core.looks_like_source(src))

    html = Path(tempfile.mkdtemp(prefix="looky-test-html-")) / "Mojave-gtk-theme"
    html.write_text("<!DOCTYPE html>\n<html><body>github</body></html>")
    expect_error("archive: web page instead of a theme", lambda: core.extract_archive(
        html, Path(tempfile.mkdtemp())), "web page")

    # --- 7z (via libarchive): same safety rules as tar -------------------
    import ctypes
    import subprocess

    def make_7z(path, entries):
        """Write a 7z with libarchive's own writer, so entries can be
        anything — including names and links real tools refuse to make."""
        la = core._load_libarchive()
        vp, cp = ctypes.c_void_p, ctypes.c_char_p
        for fn, res, args in (
            ("archive_write_new", vp, []), ("archive_write_set_format_7zip", ctypes.c_int, [vp]),
            ("archive_write_open_filename", ctypes.c_int, [vp, cp]),
            ("archive_entry_new", vp, []), ("archive_entry_free", None, [vp]),
            ("archive_entry_set_pathname", None, [vp, cp]),
            ("archive_entry_set_filetype", None, [vp, ctypes.c_uint]),
            ("archive_entry_set_perm", None, [vp, ctypes.c_uint]),
            ("archive_entry_set_size", None, [vp, ctypes.c_int64]),
            ("archive_entry_set_symlink", None, [vp, cp]),
            ("archive_write_header", ctypes.c_int, [vp, vp]),
            ("archive_write_data", ctypes.c_ssize_t, [vp, cp, ctypes.c_size_t]),
            ("archive_write_close", ctypes.c_int, [vp]), ("archive_write_free", ctypes.c_int, [vp]),
        ):
            f = getattr(la, fn)
            f.restype, f.argtypes = res, args
        a = la.archive_write_new()
        la.archive_write_set_format_7zip(a)
        assert la.archive_write_open_filename(a, os.fsencode(path)) == 0
        for name, kind, payload in entries:
            e = la.archive_entry_new()
            la.archive_entry_set_pathname(e, name.encode())
            if kind == "dir":
                la.archive_entry_set_filetype(e, 0o040000)
                la.archive_entry_set_perm(e, 0o755)
            elif kind == "link":
                la.archive_entry_set_filetype(e, 0o120000)
                la.archive_entry_set_perm(e, 0o777)
                la.archive_entry_set_symlink(e, payload.encode())
            else:
                data = payload.encode()
                la.archive_entry_set_filetype(e, 0o100000)
                la.archive_entry_set_perm(e, 0o4755 if kind == "setuid" else 0o644)
                la.archive_entry_set_size(e, len(data))
            la.archive_write_header(a, e)
            if kind in ("file", "setuid"):
                la.archive_write_data(a, data, len(data))
            la.archive_entry_free(e)
        la.archive_write_close(a)
        la.archive_write_free(a)
        return path

    sz_dir = Path(tempfile.mkdtemp(prefix="looky-test-7z-"))
    evil7 = make_7z(sz_dir / "evil.7z", [
        ("Pack/", "dir", None),
        ("Pack/index.theme", "file", "[Icon Theme]\nName=Pack\nDirectories=x\n"),
        ("Pack/run.sh", "setuid", "#!/bin/sh\necho owned\n"),
        ("../evil7.txt", "file", "boo"),
        ("Pack/link-abs", "link", "/etc/passwd"),
        ("Pack/link-home", "link", "/home/rain/.local/share/icons/Pack/32"),
        ("Pack/link-out", "link", "../../outside"),
        ("Pack/ok-link", "link", "index.theme"),
    ])
    dest7 = sz_dir / "extract"
    skipped7 = core.extract_archive(evil7, dest7)
    check("7z: unsafe entries skipped and counted", skipped7 == 4, f"skipped={skipped7}")
    check("7z: nothing written outside the target",
          not (sz_dir / "evil7.txt").exists()
          and all(str(p).startswith(str(dest7)) for p in dest7.rglob("*")))
    check("7z: unsafe links not created",
          not any(os.path.lexists(dest7 / "Pack" / n)
                  for n in ("link-abs", "link-home", "link-out")))
    check("7z: safe files and links extracted",
          (dest7 / "Pack" / "index.theme").is_file()
          and os.readlink(dest7 / "Pack" / "ok-link") == "index.theme"
          and core.find_themes(dest7) != [])
    mode = (dest7 / "Pack" / "run.sh").stat().st_mode & 0o7777
    check("7z: setuid/exec bits dropped", mode == 0o644, oct(mode))

    # Links can be followed only while they stay inside (as with tar's
    # filter): an inside link is fine, an escaping one is never created,
    # and an existing link is never replaced, so it can't be retargeted.
    through = make_7z(sz_dir / "through.7z", [
        ("Pack/", "dir", None),
        ("Pack/sub/", "dir", None),
        ("Pack/alias", "link", "sub"),
        ("Pack/alias/x.txt", "file", "via inside link"),
        ("Pack/alias", "link", "../../.."),          # try to retarget it
        ("Pack/alias/y.txt", "file", "would escape"),
    ])
    dest_t = sz_dir / "through"
    skipped_t = core.extract_archive(through, dest_t)
    check("7z: links can't be retargeted to escape",
          os.readlink(dest_t / "Pack" / "alias") == "sub"
          and (dest_t / "Pack" / "sub" / "x.txt").is_file()
          and (dest_t / "Pack" / "sub" / "y.txt").is_file()   # still inside
          and all(str(q.resolve()).startswith(str(dest_t.resolve()))
                  for q in dest_t.rglob("*") if q.is_file())
          and skipped_t == 1, f"skipped={skipped_t}")

    if shutil.which("7zz") or shutil.which("7z"):
        seven = shutil.which("7zz") or shutil.which("7z")
        src_dir = sz_dir / "plain"
        make(src_dir, "Plain/index.theme", "[Icon Theme]\nName=Plain\nDirectories=16\n")
        make(src_dir, "Plain/16/a.svg", "<svg/>")
        for label, extra in (("plain", []), ("password", ["-psecret"]),
                             ("password + hidden names", ["-psecret", "-mhe=on"])):
            out = sz_dir / f"{label.replace(' ', '_')}.7z"
            subprocess.run([seven, "a", "-bd", "-y", *extra, str(out), "Plain"],
                           cwd=src_dir, check=True, capture_output=True)
            target = sz_dir / f"x-{out.stem}"
            if label == "plain":
                core.extract_archive(out, target)
                check("7z: made by 7-Zip extracts",
                      [t.install_name for t in core.find_themes(target)] == ["Plain"])
            else:
                expect_error(f"7z: {label} refused clearly",
                             lambda o=out, t=target: core.extract_archive(o, t),
                             "password")
    else:
        print("     (7-Zip not installed: skipping 7-Zip-made archive checks)")

    # --- installed themes: list, group, remove, undo ---------------------
    themes_root = core.themes_dir()
    legacy_root = core.legacy_themes_dir()
    if not str(legacy_root).startswith(str(fake)):
        print(f"ABORT: ~/.themes resolves to {legacy_root}, not the fake home")
        return 2

    def fake_theme(name, *, cursors=False):
        d = icons / name
        (d / ("cursors" if cursors else "16x16/apps")).mkdir(parents=True)
        dirs = "" if cursors else "Directories=16x16/apps\n"
        (d / "index.theme").write_text(f"[Icon Theme]\nName={name}\n{dirs}")
        return d

    def fake_gtk(root, name, *, shell=True, gtk4=True):
        make(root, f"{name}/gtk-3.0/gtk.css", "/* gtk3 */")
        if gtk4:
            make(root, f"{name}/gtk-4.0/gtk.css", f"/* {name} gtk4 */")
            make(root, f"{name}/gtk-4.0/gtk-dark.css", "/* dark */")
            make(root, f"{name}/gtk-4.0/assets/check.svg", "<svg/>")
        if shell:
            make(root, f"{name}/gnome-shell/gnome-shell.css")
        return root / name

    for n in ("Tela-circle", "Tela-circle-dark", "Tela-circle-blue", "Fluent", "hicolor"):
        fake_theme(n)
    fake_theme("Bibata-Cursor", cursors=True)
    (icons / ".hidden-thing").mkdir()
    outside = Path(tempfile.mkdtemp(prefix="looky-test-outside-")) / "Linked"
    outside.mkdir()
    (outside / "index.theme").write_text("[Icon Theme]\nName=Linked\nDirectories=x\n")
    (icons / "Linked").symlink_to(outside)
    ro = fake_theme("ReadOnly")
    os.chmod(ro / "16x16/apps", 0o555)
    os.chmod(ro / "16x16", 0o555)
    fake_gtk(themes_root, "Orchis-Grey")
    fake_gtk(themes_root, "Orchis-Grey-Dark")
    fake_gtk(legacy_root, "Marble-blue-dark", gtk4=False)
    make(legacy_root, "Marble-blue-dark/index.theme", "[Desktop Entry]\nName=Marble\n")
    for n in ("Marble-blue-dark",):   # strip gtk so it's shell-only, like Marble
        shutil.rmtree(legacy_root / n / "gtk-3.0")

    real_appearance = core.current_appearance
    in_use = {"appearance": core.Appearance(icons="Fluent", gtk="Orchis-Grey")}
    core.current_appearance = lambda: in_use["appearance"]   # not the host's
    try:
        listed = {t.key: t for t in core.list_installed()}
        check("installed: lists user icon themes",
              {"icons/Tela-circle", "icons/Tela-circle-dark", "icons/Fluent",
               "icons/Linked", "icons/ReadOnly"} <= set(listed))
        check("installed: hides hicolor and dot-dirs",
              "icons/hicolor" not in listed and "icons/.hidden-thing" not in listed)
        check("installed: detects cursor themes",
              listed["icons/Bibata-Cursor"].kinds == {"cursors"}
              and listed["icons/Fluent"].kinds == {"icons"})
        check("installed: GTK + Shell themes in ~/.local/share/themes",
              listed.get("themes/Orchis-Grey")
              and listed["themes/Orchis-Grey"].kinds == {"gtk", "shell"})
        legacy = [t for t in listed.values() if t.dir_name == "Marble-blue-dark"]
        check("installed: shell themes in ~/.themes, marked legacy",
              len(legacy) == 1 and legacy[0].legacy and legacy[0].kinds == {"shell"})

        appearance = in_use["appearance"]
        check("in use: per role",
              appearance.uses(listed["themes/Orchis-Grey"]) == {"gtk"}
              and appearance.uses(listed["themes/Orchis-Grey-Dark"]) == set()
              and appearance.uses(listed["icons/Fluent"]) == {"icons"})

        fams = {f.title: f for f in core.group_families(
            [t for t in listed.values() if t.area == "icons"])}
        check("group: Tela variants become one family",
              "Tela-circle" in fams and len(fams["Tela-circle"].themes) == 3, str(list(fams)))

        expect_error("remove: hicolor protected",
                     lambda: core.stage_removal([icons / "hicolor"]))
        expect_error("remove: path tricks rejected",
                     lambda: core.stage_removal([icons / ".." / "evil"]))
        expect_error("remove: outside managed folders rejected",
                     lambda: core.stage_removal([outside]))
        expect_error("remove: in-use icon theme refused",
                     lambda: core.stage_removal([icons / "Fluent"]), "in use")
        expect_error("remove: in-use GTK theme refused",
                     lambda: core.stage_removal([themes_root / "Orchis-Grey"]), "in use")
        expect_error("remove: all-or-nothing",
                     lambda: core.stage_removal([icons / "Tela-circle", icons / "Fluent"]))
        check("remove: failed batch left everything in place",
              (icons / "Tela-circle").is_dir())

        removal = core.stage_removal([icons / "Tela-circle", icons / "Tela-circle-dark",
                                      legacy_root / "Marble-blue-dark"])
        gone = {t.key for t in core.list_installed()}
        check("remove: staged themes disappear at once (across folders)",
              "icons/Tela-circle" not in gone and "icons/Tela-circle-dark" not in gone
              and not (legacy_root / "Marble-blue-dark").exists()
              and len(removal.batches) == 2)
        check("remove: holding areas aren't themes",
              not core.theme_kinds(icons / ".looky-trash"))
        restored = core.restore_removal(removal)
        check("undo: themes restored",
              sorted(restored) == ["Marble-blue-dark", "Tela-circle", "Tela-circle-dark"]
              and (icons / "Tela-circle" / "index.theme").is_file()
              and (legacy_root / "Marble-blue-dark").is_dir())
        check("undo: batches cleaned up", not any(b.exists() for b in removal.batches))

        removal = core.stage_removal([icons / "Tela-circle-blue", icons / "Linked",
                                      icons / "ReadOnly"])
        core.purge_removal(removal)
        check("purge: deleted for good", not any(b.exists() for b in removal.batches)
              and not os.path.lexists(icons / "Tela-circle-blue"))
        check("purge: symlinked theme's target untouched",
              (outside / "index.theme").is_file())
        check("purge: read-only folders handled", not os.path.lexists(icons / "ReadOnly"))

        core.purge_removal(core.Removal((icons,)))   # not a holding area: refused
        check("purge: refuses paths outside holding areas", (icons / "Fluent").is_dir())

        stale = core.stage_removal([icons / "Tela-circle-dark"])
        core.purge_stale_removals()
        check("purge: stale batches cleared on startup",
              not any(b.exists() for b in stale.batches)
              and not (icons / ".looky-trash").exists())

        # records: which pack a theme came from
        core.record_installed(["icons/Tela-circle"], "1279924", "Tela Circle icon theme")
        core.record_installed(["themes/Orchis-Grey-Dark"], "1357889", "Orchis gtk theme")
        core.record_installed(["icons/Gone-Theme"], "999", "Gone")   # never installed
        records = core.load_records()
        check("records: only existing themes",
              set(records) == {"icons/Tela-circle", "themes/Orchis-Grey-Dark"}, str(records))
        check("records: product ids", core.installed_product_ids() == {"1279924", "1357889"})
        check("records: keys map back to paths",
              core.path_for_key("themes/Orchis-Grey-Dark") == themes_root / "Orchis-Grey-Dark")
        fams = core.group_families(core.list_installed(), records)
        check("group: app installs titled by pack",
              any(f.title == "Tela Circle icon theme" and f.product_id == "1279924"
                  for f in fams))
        core.record_installed(["icons/Tela-circle"], None, None)   # reinstalled from a file
        check("records: unknown source clears old pack",
              "icons/Tela-circle" not in core.load_records())

        old = core._records_path()   # 1.3 stored bare names for icon themes
        old.write_text('{"version": 1, "themes": {"Tela-circle": '
                       '{"product_id": "1", "product_name": "Tela"}}}')
        check("records: 1.3 format still read", "icons/Tela-circle" in core.load_records())

        # GTK 4 apps: copy styles into ~/.config/gtk-4.0, back up, revert
        cfg = core.gtk4_config_dir()
        if not str(cfg).startswith(str(fake)):
            print(f"ABORT: gtk-4.0 config is {cfg}, not in the fake home")
            return 2
        make(cfg, "gtk.css", "/* the user's own tweaks */")
        make(cfg, "settings.ini", "[Settings]\n")
        dark = listed["themes/Orchis-Grey-Dark"]
        core.apply_gtk4(dark)
        check("gtk4: theme styles copied",
              "Orchis-Grey-Dark gtk4" in (cfg / "gtk.css").read_text()
              and (cfg / "assets" / "check.svg").is_file())
        check("gtk4: user's file backed up, others untouched",
              (cfg / ".looky-backup" / "gtk.css").read_text()
              == "/* the user's own tweaks */" and (cfg / "settings.ini").is_file())
        check("gtk4: applied theme reported", core.gtk4_applied() == "Orchis-Grey-Dark")
        in_use["appearance"] = core.Appearance(gtk4=core.gtk4_applied())
        expect_error("gtk4: theme in use by GTK 4 apps can't be removed",
                     lambda: core.stage_removal([dark.path]), "in use")

        light = listed["themes/Orchis-Grey"]
        core.apply_gtk4(light)   # switching themes keeps the original backup
        check("gtk4: switching themes",
              "Orchis-Grey gtk4" in (cfg / "gtk.css").read_text()
              and (cfg / ".looky-backup" / "gtk.css").read_text()
              == "/* the user's own tweaks */")
        core.revert_gtk4()
        check("gtk4: revert restores the user's files exactly",
              (cfg / "gtk.css").read_text() == "/* the user's own tweaks */"
              and not (cfg / "assets").exists() and not (cfg / "gtk-dark.css").exists()
              and (cfg / "settings.ini").is_file()
              and not (cfg / ".looky-backup").exists()
              and core.gtk4_applied() == "")
        expect_error("gtk4: theme without GTK 4 styles refused",
                     lambda: core.apply_gtk4(core.InstalledTheme(
                         "NoGtk4", "NoGtk4", frozenset({"gtk"}), themes_root, "themes")))

        # GTK 4 styles packed in a gtk.gresource (WhiteSur and friends): GTK 4
        # never loads that bundle from ~/.config/gtk-4.0, so it's unpacked.
        import shutil as _shutil
        import subprocess as _subprocess
        if _shutil.which("glib-compile-resources"):
            packed = themes_root / "Packed-Dark" / "gtk-4.0"
            src = Path(tempfile.mkdtemp(prefix="looky-test-gres-"))
            make(src, "gtk.css", '@import url("resource:///org/gnome/theme/base.css");\n'
                                 '/* packed gtk4 */ .x { background-image: url("assets/a.png"); }')
            make(src, "base.css", '.y { background-image: '
                                  'url("resource:///org/gnome/theme/assets/b.svg"); }')
            make(src, "gtk-dark.css", "/* packed dark */")
            make(src, "assets/a.png", "png")
            make(src, "assets/b.svg", "<svg/>")
            (src / "r.xml").write_text(
                '<?xml version="1.0" encoding="UTF-8"?><gresources>'
                '<gresource prefix="/org/gnome/theme">'
                + "".join(f"<file>{f}</file>" for f in
                          ("gtk.css", "base.css", "gtk-dark.css", "assets/a.png", "assets/b.svg"))
                + "</gresource></gresources>")
            packed.mkdir(parents=True)
            _subprocess.run(["glib-compile-resources", "--sourcedir", str(src),
                             "--target", str(packed / "gtk.gresource"), str(src / "r.xml")],
                            check=True)
            make(packed, "gtk.css", '@import url("resource:///org/gnome/theme/gtk.css");')
            make(packed, "gtk-dark.css", '@import url("resource:///org/gnome/theme/gtk-dark.css");')
            make(themes_root, "Packed-Dark/gtk-3.0/gtk.css", "/* gtk3 */")
            packed_theme = core.InstalledTheme("Packed-Dark", "Packed-Dark", frozenset({"gtk"}),
                                               themes_root, "themes")
            core.apply_gtk4(packed_theme)
            css = (cfg / "gtk.css").read_text()
            check("gtk4 gresource: stub replaced by the real stylesheet",
                  "packed gtk4" in css and "resource://" not in css, css[:120])
            check("gtk4 gresource: nested references point at plain files",
                  'url("assets/b.svg")' in (cfg / "base.css").read_text())
            check("gtk4 gresource: assets unpacked, bundle not copied",
                  (cfg / "assets" / "a.png").read_text() == "png"
                  and (cfg / "assets" / "b.svg").is_file()
                  and not (cfg / "gtk.gresource").exists())
            check("gtk4 gresource: theme left untouched",
                  (packed / "gtk.gresource").is_file()
                  and "resource://" in (packed / "gtk.css").read_text())
            check("gtk4 gresource: loads (not broken)",
                  not core.gtk4_broken() and core.gtk4_applied() == "Packed-Dark")
            # what Looky 1.8 and earlier left behind: the one-line stub on its own
            (cfg / "gtk.css").write_text('@import url("resource:///org/gnome/theme/gtk.css");')
            check("gtk4 gresource: a stub copy is detected as broken", core.gtk4_broken())
            check("gtk4 gresource: broken styles count as not applied, so Apply fixes them",
                  core._current_role("gtk4") == "")
            (cfg / "gtk.css").write_text('@import url("resource:///org/gtk/libgtk/x.css");')
            check("gtk4 gresource: GTK's own resources aren't flagged", not core.gtk4_broken())
            core.revert_gtk4()
            check("gtk4 gresource: revert removes unpacked files",
                  (cfg / "gtk.css").read_text() == "/* the user's own tweaks */"
                  and not (cfg / "base.css").exists() and not (cfg / "assets").exists())
            _shutil.rmtree(themes_root / "Packed-Dark")
            _shutil.rmtree(src)
        else:
            print("[skip] gtk4 gresource tests (glib-compile-resources not installed)")

        expect_error("settings: writes blocked in tests",
                     lambda: core.set_icon_theme("Fluent"), "test mode")
    finally:
        core.current_appearance = real_appearance
        for root in (icons, themes_root, legacy_root):
            for p in list(root.iterdir()) if root.is_dir() else []:
                if p.is_symlink():
                    p.unlink()
                elif p.is_dir():
                    shutil.rmtree(p)

    # --- classify_url -----------------------------------------------------
    check("url: product page",
          core.classify_url("https://www.gnome-look.org/p/1166289") == ("product", "1166289"))
    check("url: category page",
          core.classify_url("https://www.gnome-look.org/s/Gnome/p/1166289/") == ("product", "1166289"))
    check("url: pling page",
          core.classify_url("https://www.pling.com/p/1234567") == ("product", "1234567"))
    check("url: direct pling file",
          core.classify_url("https://files06.pling.com/api/files/download/j/abc/x.tar.xz")[0] == "direct")
    check("url: direct archive elsewhere",
          core.classify_url("https://example.com/pack.tar.gz")[0] == "direct")
    expect_error("url: garbage rejected", lambda: core.classify_url("not a link"))
    expect_error("url: non-product page rejected",
                 lambda: core.classify_url("https://www.gnome-look.org/browse"), "pack ID")

    # --- malicious archives are rejected ----------------------------------
    evil_dir = Path(tempfile.mkdtemp(prefix="looky-test-evil-"))

    evil_count = [0]

    def make_tar(members: list[tuple]) -> Path:
        evil_count[0] += 1
        path = evil_dir / f"evil-{evil_count[0]}.tar"
        with tarfile.open(path, "w") as tf:
            for name, kind, target, data in members:
                info = tarfile.TarInfo(name)
                if kind == "sym":
                    info.type = tarfile.SYMTYPE
                    info.linkname = target
                    tf.addfile(info)
                elif kind == "file":
                    info.size = len(data)
                    tf.addfile(info, io.BytesIO(data))
        return path

    # Unsafe entries are left out (never written); the rest still extracts.
    # Real case: the Reversal icon pack ships one link to its author's
    # /home/rain/.local/share/icons/… among 19,397 good ones.
    dest = evil_dir / "extract"
    dest.mkdir()
    skipped = core.extract_archive(make_tar([
        ("Pack/index.theme", "file", None, b"[Icon Theme]\nName=Pack\nDirectories=x\n"),
        ("../evil.txt", "file", None, b"boo"),
        ("/tmp/looky-test-abs-evil.txt", "file", None, b"boo"),
        ("Pack/link-abs", "sym", "/etc/passwd", None),
        ("Pack/link-home", "sym", "/home/rain/.local/share/icons/Pack/32", None),
        ("Pack/link-out", "sym", "../../outside", None),
        ("Pack/ok-link", "sym", "index.theme", None),
    ]), dest)
    # 4 skipped: "..", and the three links that escape.  The absolute
    # *file* name isn't skipped — the data filter strips the leading "/",
    # so it lands safely inside the target instead.
    check("tar: unsafe entries skipped and counted", skipped == 4, f"skipped={skipped}")
    check("tar: absolute file names kept inside the target",
          (dest / "tmp" / "looky-test-abs-evil.txt").is_file())
    check("tar: nothing written outside the target",
          not (evil_dir / "evil.txt").exists()
          and not Path("/tmp/looky-test-abs-evil.txt").exists()
          and all(str(p).startswith(str(dest)) for p in dest.rglob("*")))
    check("tar: unsafe links not created",
          not any(os.path.lexists(dest / "Pack" / n)
                  for n in ("link-abs", "link-home", "link-out")))
    check("tar: safe files and links still extracted",
          (dest / "Pack" / "index.theme").is_file()
          and (dest / "Pack" / "ok-link").is_symlink()
          and core.find_themes(dest) != [])

    # --- browsing the catalogue ----------------------------------------------
    page = core.list_products(category="386", sort="high", page=0)
    check("browse: top rated page", len(page) >= 10, str(len(page)))
    check("browse: rating sort descends",
          all(a.score >= b.score for a, b in zip(page, page[1:])),
          str([p.score for p in page[:8]]))
    check("browse: fields populated",
          all(p.id and p.name for p in page)
          and any(p.preview.endswith((".png", ".jpg", ".jpeg", ".webp")) for p in page))
    check("browse: score+downloads sane",
          any(p.score >= 80 and p.downloads > 10000 for p in page))

    page2 = core.list_products(category="386", sort="high", page=1)
    check("browse: pagination",
          len(page2) >= 10 and {p.id for p in page}.isdisjoint({p.id for p in page2}))

    found = core.list_products(category="386", sort="high", search="papirus")
    check("browse: search", any("papirus" in p.name.lower() for p in found[:5]),
          str([p.name for p in found[:5]]))

    check("html: stripped", "Hello" in core.strip_html("<p>Hello<br>World</p>")
          and "\n" in core.strip_html("<p>Hello</p><p>World</p>"))
    check("count: human", core.human_count(3118105) == "3.1M"
          and core.human_count(941800) == "941.8k" and core.human_count(42) == "42")

    with_image = next((p for p in page if p.preview), None)
    if with_image:
        try:
            data = core.cached_image(with_image.preview)
            magic_ok = data[:8] == b"\x89PNG\r\n\x1a\n" or data[:3] == b"\xff\xd8\xff"
            check("images: preview downloads", len(data) > 1000 and magic_ok,
                  f"{len(data)} bytes")
            again = core.cached_image(with_image.preview)
            check("images: disk cache hit", again == data)
        except core.InstallError as exc:
            check("images: preview downloads", False, str(exc))
    else:
        check("images: preview downloads", False, "no preview URL on page")

    # --- real product end-to-end -------------------------------------------
    product = core.fetch_product(PAPYRUS_ID)
    check("api: product found", product.name == "Papirus", product.name)
    check("api: files listed", len(product.files) >= 1, str(len(product.files)))
    check("api: extended fields present",
          bool(product.author) and product.score > 0 and bool(product.changed),
          f"author={product.author} score={product.score}")
    smallest = min(product.files, key=lambda f: f.size_bytes or 10**9)
    print(f"     downloading {smallest.name} ({core.human_size(smallest.size_bytes)})…")

    staging = core.new_staging_dir()
    archive = core.download_file(smallest.url, staging)
    check("download: file arrived", archive.is_file() and archive.stat().st_size > 10000)

    core.extract_archive(archive, staging)
    themes = core.find_themes(staging)
    print(f"     themes found: {[t.display_name for t in themes]}")
    check("scan: found themes", len(themes) >= 1)
    check("scan: every theme has index.theme",
          all((t.source_dir / "index.theme").is_file() for t in themes))

    theme = next((t for t in themes if "dark" in t.install_name.lower()), themes[0])
    target = core.install_theme(theme, icons)
    check("install: index.theme in place", (target / "index.theme").is_file())
    check("install: directory name kept", target.name == theme.install_name)
    check("install: symlinks preserved",
          any(p.is_symlink() for p in target.rglob("*")))
    exec_bits = [p for p in target.rglob("*")
                 if p.is_file() and not p.is_symlink() and p.stat().st_mode & 0o111]
    check("install: no executable files", not exec_bits, f"{len(exec_bits)} files")

    # real shell + cursor packs: land in the right folder with the right kind
    for product_id, file_name, want_kind, want_area in (
        ("1403327", "WhiteSur-dark.tar.xz", "shell", "themes"),
        ("1360254", "oreo-white-cursors.tar.gz", "cursors", "icons"),
        ("1297726", "Cloudy-Dark.7z", "shell", "themes"),   # 7z, no Unix types
    ):
        product = core.fetch_product(product_id)
        rfile = next((f for f in product.files if f.name == file_name), None)
        if rfile is None:
            check(f"real {want_kind}: {file_name} still offered", False)
            continue
        stage = core.new_staging_dir()
        archive = core.download_file(rfile.url, stage)
        core.extract_archive(archive, stage)
        found = core.find_themes(stage, fallback_name=product.name)
        ok = bool(found) and all(want_kind in t.kinds for t in found)
        check(f"real {want_kind}: detected ({file_name})", ok,
              str([(t.install_name, sorted(t.kinds)) for t in found]))
        if ok:
            dest = core.target_dir(found[0])
            core.install_theme(found[0], dest)
            listed = {t.key: t for t in core.list_installed()}
            key = f"{want_area}/{found[0].install_name}"
            check(f"real {want_kind}: installed to ~/.local/share/{want_area}",
                  key in listed and want_kind in listed[key].kinds, str(sorted(listed)))

    # install again → replaces cleanly, no leftover temp dirs
    core.install_theme(theme, icons)
    leftovers = [e for e in icons.iterdir() if e.name.startswith((".new-", ".old-"))]
    check("install: replace leaves no temp dirs", not leftovers, str(leftovers))

    regressions(icons)

    if failures:
        print(f"\n{len(failures)} FAILURE(S): {failures}")
        return 1
    print("\nall tests passed")
    return 0


def regressions(icons: Path) -> None:
    """Bugs found in review (1.5.3); each would come back unnoticed."""
    import gzip
    import http.server
    import threading

    def theme_dir(base: Path, name: str, inherits: str = "") -> Path:
        d = base / name
        (d / "16x16" / "apps").mkdir(parents=True, exist_ok=True)
        (d / "16x16" / "apps" / "a.png").write_bytes(b"x")
        (d / "index.theme").write_text(
            f"[Icon Theme]\nName={name}\n" + (f"Inherits={inherits}\n" if inherits else "")
            + "Directories=16x16/apps\n[16x16/apps]\nSize=16\n")
        return d

    # Shared icon folders are never offered or installed over.
    pack = Path(tempfile.mkdtemp(prefix="looky-test-protected-"))
    theme_dir(pack, "hicolor")
    theme_dir(pack, "Pack")
    check("regression: hicolor in a pack isn't offered",
          [t.install_name for t in core.find_themes(pack)] == ["Pack"])
    fake_hicolor = core.IconTheme(source_dir=pack / "hicolor", display_name="hicolor", install_name="hicolor")
    expect_error("regression: installing over hicolor is refused",
                 lambda: core.install_theme(fake_hicolor, icons), "shared icon folder")

    # Same folder name twice in a pack: distinct install names.
    dup = Path(tempfile.mkdtemp(prefix="looky-test-dup-"))
    theme_dir(dup / "light", "Mytheme")
    theme_dir(dup / "dark", "Mytheme")
    names = sorted(t.install_name for t in core.find_themes(dup))
    check("regression: duplicate folder names get distinct install names",
          len(set(names)) == 2 and "Mytheme" in names, str(names))

    # Damaged archives say so (not an uncaught EOFError/LZMAError).
    good = Path(tempfile.mkdtemp(prefix="looky-test-arch-")) / "t.tar.gz"
    with tarfile.open(good, "w:gz") as tf:
        tf.add(theme_dir(good.parent, "Arch"), arcname="Arch")
    cut = good.with_name("cut.tar.gz")
    cut.write_bytes(good.read_bytes()[: len(good.read_bytes()) // 2])
    expect_error("regression: a truncated .tar.gz is 'damaged'",
                 lambda: core.extract_archive(cut, Path(tempfile.mkdtemp())), "damaged")
    bz = good.with_name("cut.tar.bz2")
    bz.write_bytes(b"BZh91AY&SY" + b"\x00" * 40)
    expect_error("regression: a damaged .tar.bz2 is 'damaged', not 'unsupported'",
                 lambda: core.extract_archive(bz, Path(tempfile.mkdtemp())), "damaged")
    _ = gzip  # (gzip framing exercised above via tarfile)

    # A download that's cut short is refused.
    class Short(http.server.BaseHTTPRequestHandler):
        def do_GET(self):
            self.send_response(200)
            self.send_header("Content-Length", "100000")
            self.end_headers()
            self.wfile.write(b"x" * 5000)

        def log_message(self, *a):
            pass

    srv = http.server.HTTPServer(("127.0.0.1", 0), Short)
    threading.Thread(target=srv.handle_request, daemon=True).start()
    url = f"http://127.0.0.1:{srv.server_port}/pack.tar.gz"
    expect_error("regression: a cut-off download is refused",
                 lambda: core.download_file(url, Path(tempfile.mkdtemp())), "cut off")

    # Records of a theme in its undo window survive an install meanwhile.
    theme_dir(icons, "Alpha")
    core.record_installed(["icons/Alpha"], "111", "Alpha pack")
    removal = core.stage_removal([icons / "Alpha"])
    theme_dir(icons, "Beta")
    core.record_installed(["icons/Beta"], "222", "Beta pack")
    core.restore_removal(removal)
    check("regression: records survive an install during the undo window",
          set(core.load_records()) >= {"icons/Alpha", "icons/Beta"}, str(set(core.load_records())))

    # A removal staged while stale ones are being purged (deleting a big
    # leftover takes a while) stays undoable.
    stale = icons / core._TRASH_DIR / "old-batch"
    stale.mkdir(parents=True)
    (stale / "junk").write_text("x")
    theme_dir(icons, "Keep")
    staged = []
    original = core._force_rmtree

    def slow_rmtree(path):
        if not staged:   # the user removes a theme mid-purge
            staged.append(core.stage_removal([icons / "Keep"]))
        original(path)

    core._force_rmtree = slow_rmtree
    try:
        core.purge_stale_removals()
    finally:
        core._force_rmtree = original
    check("regression: purging stale removals spares one staged meanwhile",
          bool(staged) and core.restore_removal(staged[0]) == ["Keep"] and not stale.exists())

    # Themes the one in use inherits from are kept.
    theme_dir(icons, "Base")
    theme_dir(icons, "Top-Dark", inherits="Base")
    a = core.Appearance(icons="Top-Dark")
    deps = core.theme_dependencies(a, core.list_installed())
    check("regression: a theme the one in use inherits from counts as needed",
          (icons / "Base") in deps, str(deps))


if __name__ == "__main__":
    # Every temp dir of this run (fake home, sample packs, …) goes under one
    # parent that is deleted afterwards — a run installs ~100k files.
    RUN_DIR = Path(tempfile.mkdtemp(prefix="looky-test-test-run-"))
    tempfile.tempdir = str(RUN_DIR)
    status = 1
    try:
        status = main()
    finally:
        if status == 0 and os.environ.get("LOOKY_KEEP_TEST_FILES") != "1":
            core._force_rmtree(RUN_DIR)
        else:
            print(f"test files kept in {RUN_DIR}")
    raise SystemExit(status)
