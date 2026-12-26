"""Offline tests for updates, looks, sharing codes, favorites, previews,
GitHub links and the Flatpak apps override.

Run with:  python3 -I tests/test_features.py

Uses a fake home, never the network, never the real desktop settings.
"""

import os
import struct
import sys
import tempfile
from pathlib import Path

FAKE = Path(tempfile.mkdtemp(prefix="looky-test-features-"))
os.environ["XDG_DATA_HOME"] = str(FAKE / ".local" / "share")
os.environ["XDG_CACHE_HOME"] = str(FAKE / ".cache")
os.environ["XDG_CONFIG_HOME"] = str(FAKE / ".config")
os.environ["HOME"] = str(FAKE)
os.environ["LOOKY_NO_SETTINGS_WRITES"] = "1"
os.environ.pop("HOST_XDG_DATA_HOME", None)

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO / "src"))

from looky import core, flatpak_apps, github, library, previews  # noqa: E402

failures: list[str] = []


def check(name: str, condition, detail: str = "") -> None:
    ok = bool(condition)
    print(f"[{'ok' if ok else 'FAIL'}] {name}" + (f" — {detail}" if detail and not ok else ""))
    if not ok:
        failures.append(name)


def expect_error(name: str, fn, needle: str = "") -> None:
    try:
        fn()
    except core.InstallError as exc:
        check(name, not needle or needle in str(exc), f"got: {exc}")
        return
    check(name, False, "no InstallError raised")


def make(rel: str, text: str = "x", base: Path | None = None) -> Path:
    p = (base or FAKE) / rel
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(text)
    return p


def icon_theme(base: Path, name: str, inherits: str = "") -> Path:
    make(f"{name}/index.theme",
         f"[Icon Theme]\nName={name}\nDirectories=48x48/places,scalable/apps\n"
         + (f"Inherits={inherits}\n" if inherits else "")
         + "[48x48/places]\nSize=48\nType=Fixed\n[scalable/apps]\nSize=48\nType=Scalable\n",
         base)
    return base / name


def product(files, changed="2025-01-01T00:00:00+00:00", pid="111"):
    return core.Product(id=pid, name="Pack", files=files, changed=changed)


def rf(name, md5=""):
    return core.RemoteFile(name=name, url="https://files.pling.com/x/" + name,
                           size_bytes=1, md5=md5)


def main() -> int:
    assert str(core.icons_dir()).startswith(str(FAKE))

    # --- update detection ---------------------------------------------------
    a, b = "a" * 32, "b" * 32
    check("update: same checksum still offered → none",
          not core.update_available([{"md5": a, "installed": "2025-01-01T00:00:00"}],
                                    product([rf("x.tar.xz", a)])))
    check("update: checksum gone → update",
          core.update_available([{"md5": a, "installed": "2025-01-01T00:00:00"}],
                                product([rf("x.tar.xz", b)])))
    check("update: judged by the most recent install",
          not core.update_available(
              [{"md5": a, "installed": "2024-01-01T00:00:00"},
               {"md5": b, "installed": "2025-02-01T00:00:00"}],
              product([rf("x.tar.xz", b)])))
    check("update: old record without checksum, pack changed later",
          core.update_available([{"installed": "2024-06-01T10:00:00"}],
                                product([rf("x.tar.xz")], changed="2024-07-01T00:00:00+00:00")))
    check("update: old record, pack changed the same day → none",
          not core.update_available([{"installed": "2024-07-01T23:00:00"}],
                                    product([rf("x.tar.xz")],
                                            changed="2024-07-01T01:00:00+00:00")))
    check("update: recorded changed time compared exactly",
          core.update_available([{"changed": "2024-07-01T01:00:00+00:00",
                                  "installed": "2024-07-01T02:00:00"}],
                                product([rf("x")], changed="2024-07-02T00:00:00+00:00")))
    check("update: linked by hand → no badge",
          not core.update_available([{"linked": True, "installed": "2000-01-01T00:00:00"}],
                                    product([rf("x", b)])))
    check("update: pack with no files → none",
          not core.update_available([{"md5": a, "installed": "x"}], product([])))

    # records carry file/md5/changed; check_updates with a fake fetch
    icons = core.icons_dir()
    icon_theme(icons, "Tela")
    icon_theme(icons, "Tela-dark")
    icon_theme(icons, "Mine")
    core.record_installed(["icons/Tela", "icons/Tela-dark"], "111", "Tela",
                          file_name="tela.tar.xz", md5=a, changed="2025-01-01")
    rec = core.load_records()["icons/Tela"]
    check("record keeps file, md5, changed",
          rec.get("file") == "tela.tar.xz" and rec.get("md5") == a
          and rec.get("changed") == "2025-01-01")
    check("record_for_product", core.record_for_product("111").get("md5") == a)
    updates = core.check_updates(fetch=lambda pid: product([rf("tela.tar.xz", b)], pid=pid))
    check("check_updates finds the changed pack", set(updates) == {"111"})
    check("check_updates: up to date → empty",
          core.check_updates(fetch=lambda pid: product([rf("tela.tar.xz", a)], pid=pid)) == {})

    def offline(pid):
        raise core.InstallError("offline")
    check("check_updates: offline → no badges, no error", core.check_updates(fetch=offline) == {})

    # linking
    core.link_themes(["icons/Mine"], "222", "Mine Pack")
    rec = core.load_records().get("icons/Mine", {})
    check("link_themes records the pack, marked linked",
          rec.get("product_id") == "222" and rec.get("linked") is True)
    core.link_themes(["icons/Tela"], "111", "Tela")
    check("linking to the same pack keeps the install details",
          core.load_records()["icons/Tela"].get("md5") == a)
    expect_error("link_themes rejects a bad id", lambda: core.link_themes(["icons/Mine"], "x/1", "n"))
    expect_error("link_themes rejects missing themes",
                 lambda: core.link_themes(["icons/Nope"], "1", "n"), "Only themes")
    core.unlink_themes(["icons/Mine"])
    check("unlink_themes forgets the pack", "icons/Mine" not in core.load_records())

    # summary_of
    s = core.summary_of(core.Product(id="5", name="N", files=[], previews=("https://a",)))
    check("summary_of takes the first preview", s.preview == "https://a" and s.id == "5")

    # --- apply_roles (test mode: writes refused → rolled back, error raised)
    expect_error("apply_roles refuses in test mode",
                 lambda: core.apply_roles({"icons": "Tela-dark"}), "disabled")
    calls = []
    real = (core._current_role, core._set_role)
    state = {"icons": "Old", "cursors": "OldC", "gtk": "", "gtk4": "", "shell": ""}

    def fake_set(role, value):
        if value == "BOOM":
            raise core.InstallError("boom")
        calls.append((role, value))
        state[role] = value
    core._current_role = lambda role: state[role]
    core._set_role = fake_set
    try:
        prev = core.apply_roles({"icons": "New", "cursors": "OldC", "gtk": "G"})
        check("apply_roles returns only what changed",
              prev == {"icons": "Old", "gtk": ""}, str(prev))
        core.apply_roles(prev)
        check("apply_roles undo restores", state["icons"] == "Old" and state["gtk"] == "")
        calls.clear()
        try:
            core.apply_roles({"icons": "X", "shell": "BOOM"})
            check("apply_roles failure raises", False)
        except core.InstallError:
            check("apply_roles failure rolls back", state["icons"] == "Old", str(state))
        # the light/dark preference rides along and is undone with the rest
        state["scheme"] = "default"
        prev = core.apply_roles({"gtk": "Fluent-Dark", "scheme": "prefer-dark"})
        check("apply_roles sets the color scheme",
              state["scheme"] == "prefer-dark" and prev.get("scheme") == "default", str(prev))
        core.apply_roles(prev)
        check("apply_roles undo restores the color scheme", state["scheme"] == "default")
    finally:
        core._current_role, core._set_role = real

    # --- apply everywhere ----------------------------------------------------
    check("scheme: dark variant", core.scheme_for("Fluent-Dark") == "prefer-dark")
    check("scheme: dark mid-name", core.scheme_for("WhiteSur-Dark-solid") == "prefer-dark")
    check("scheme: light variant", core.scheme_for("Orchis-Light-Compact") == "default")
    check("scheme: unknown left alone",
          core.scheme_for("Darkness") is None and core.scheme_for("Orchis") is None)

    troot = FAKE / ".local" / "share" / "themes"

    def gtk_theme(name, *, gtk4=True, shell=False):
        (troot / name / "gtk-3.0").mkdir(parents=True, exist_ok=True)
        (troot / name / "gtk-3.0" / "gtk.css").write_text("/* 3 */")
        if gtk4:
            (troot / name / "gtk-4.0").mkdir(exist_ok=True)
            (troot / name / "gtk-4.0" / "gtk.css").write_text("/* 4 */")
        kinds = {"gtk"} | ({"shell"} if shell else set())
        return core.InstalledTheme(name, name, frozenset(kinds), troot, "themes")

    full = gtk_theme("Fluent-Dark", shell=True)
    no4 = gtk_theme("Old-Light", gtk4=False)
    check("everywhere: GTK 3 + 4, Shell, dark",
          core.everywhere_roles(full, True) == {"gtk": "Fluent-Dark", "gtk4": "Fluent-Dark",
                                                "shell": "Fluent-Dark",
                                                "scheme": "prefer-dark"},
          str(core.everywhere_roles(full, True)))
    check("everywhere: no Shell while User Themes is off",
          "shell" not in core.everywhere_roles(full, False))
    check("everywhere: GTK 4 back to default when the theme has none",
          core.everywhere_roles(no4, True) == {"gtk": "Old-Light", "gtk4": "",
                                               "scheme": "default"})
    shell_only = core.InstalledTheme("Shelly", "Shelly", frozenset({"shell"}), troot, "themes")
    check("everywhere: Shell-only theme",
          core.everywhere_roles(shell_only, True) == {"shell": "Shelly"})

    installed = [full, no4]
    check("mismatch: none when everything matches",
          core.appearance_mismatches(core.Appearance(gtk="Fluent-Dark", gtk4="Fluent-Dark"),
                                     installed, True) == [])
    probs = core.appearance_mismatches(core.Appearance(gtk="Fluent-Dark"), installed, False)
    check("mismatch: GTK 4 default + Flatpak off",
          any("GTK 4 apps use the default look" in p for p in probs)
          and any("Flatpak" in p for p in probs), str(probs))
    check("mismatch: Flatpak not in use isn't a problem",
          core.appearance_mismatches(core.Appearance(gtk="Fluent-Dark", gtk4="Fluent-Dark"),
                                     installed, None) == [])
    check("mismatch: GTK 4 themed, GTK 3 default",
          any("GTK 3 apps use the default look" in p for p in core.appearance_mismatches(
              core.Appearance(gtk="Adwaita", gtk4="Fluent-Dark"), installed, True)))
    check("mismatch: theme without GTK 4 styles isn't a GTK 4 mismatch",
          core.appearance_mismatches(core.Appearance(gtk="Old-Light"), installed, True) == [])
    cfg4 = core.gtk4_config_dir()
    cfg4.mkdir(parents=True, exist_ok=True)
    (cfg4 / "gtk.css").write_text("/* copied by hand */")
    check("mismatch: GTK 4 styles Looky didn't put there",
          any("didn't put" in p for p in core.appearance_mismatches(
              core.Appearance(gtk="Fluent-Dark"), installed, True)))
    (cfg4 / "gtk.css").write_text('@import url("resource:///org/gnome/theme/gtk.css");')
    check("mismatch: unloadable GTK 4 styles",
          any("can't load" in p for p in core.appearance_mismatches(
              core.Appearance(gtk="Fluent-Dark", gtk4="Fluent-Dark"), installed, True)))
    (cfg4 / "gtk.css").unlink()

    # --- classify_url / GitHub ---------------------------------------------
    check("github: repo link", github.parse_repo("https://github.com/vinceliuice/Orchis-theme") == "vinceliuice/Orchis-theme")
    check("github: deep link and .git",
          github.parse_repo("https://github.com/a/b.git") == "a/b"
          and github.parse_repo("https://www.github.com/a/b/tree/main/src") == "a/b")
    check("github: not a project",
          github.parse_repo("https://github.com/topics/gtk") is None
          and github.parse_repo("https://github.com/onlyowner") is None
          and github.parse_repo("https://gitlab.com/a/b") is None
          and github.parse_repo("ftp://github.com/a/b") is None)
    check("classify_url: GitHub project",
          core.classify_url("https://github.com/a/b") == ("github", "a/b"))
    check("classify_url: GitHub release asset is a direct link",
          core.classify_url("https://github.com/a/b/releases/download/v1/T.tar.xz")[0] == "direct")
    files = github.release_files({
        "tag_name": "2025-01-01",
        "assets": [
            {"name": "Theme.tar.xz", "browser_download_url":
             "https://github.com/a/b/releases/download/2025-01-01/Theme.tar.xz", "size": 10},
            {"name": "notes.txt", "browser_download_url": "https://github.com/x"},
            {"name": "evil.tar.xz", "browser_download_url": "https://evil.example/e.tar.xz"},
        ]}, "a/b")
    check("github: release archives + source, nothing off-site",
          [f.name for f in files] == ["Theme.tar.xz", "b-2025-01-01 (source).tar.gz"]
          and files[1].url == "https://codeload.github.com/a/b/tar.gz/refs/tags/2025-01-01",
          str(files))
    check("github: bad tag skipped",
          github.release_files({"tag_name": "../x", "assets": []}, "a/b") == [])

    # --- favorites ------------------------------------------------------------
    fav = core.ProductSummary(id="42", name="Fav", author="me", score=80, downloads=5,
                              summary="", changed="", preview="https://x/p.png",
                              previews=("https://x/1.png",))
    library.set_favorite(fav, True)
    library.set_favorite(fav, True)
    check("favorites: stored once", [f.id for f in library.load_favorites()] == ["42"])
    check("favorites: round trip", library.load_favorites()[0] == fav)
    library.set_favorite(fav, False)
    check("favorites: removed", library.favorite_ids() == set())
    make(".local/share/looky/favorites.json",
         '{"favorites": [{"id": "../1"}, {"id": "7", "name": 3, "preview": "file:///etc"}, 5]}')
    favs = library.load_favorites()
    check("favorites: junk filtered",
          len(favs) == 1 and favs[0].id == "7" and favs[0].name == "" and favs[0].preview == "")

    # --- looks ------------------------------------------------------------------
    themes = core.themes_dir()
    make("Combo/gtk-3.0/gtk.css", base=themes)
    make("Combo/gtk-4.0/gtk.css", base=themes)
    make("Combo/gnome-shell/gnome-shell.css", base=themes)
    core.record_installed(["themes/Combo"], "333", "Combo Pack", file_name="combo.zip")
    appearance = core.Appearance(icons="Tela-dark", cursors="Adwaita", gtk="Combo",
                                 gtk4="Combo", shell="Combo", shell_status="active")
    look = library.look_from_appearance("Evening", appearance)
    check("look: roles from the appearance",
          look.roles == {"icons": "Tela-dark", "cursors": "Adwaita", "gtk": "Combo",
                         "gtk4": "Combo", "shell": "Combo"})
    check("look: sources from the records",
          look.sources.get("themes/Combo", {}).get("product") == "333"
          and look.sources.get("icons/Tela-dark", {}).get("file") == "tela.tar.xz"
          and "icons/Adwaita" not in look.sources, str(look.sources))
    no_shell = library.look_from_appearance("x", core.Appearance(shell_status="missing"))
    check("look: no shell role without User Themes", "shell" not in no_shell.roles)

    library.save_look(look)
    library.save_look(library.Look("Day", {"icons": "Mine"}))
    library.save_look(library.Look("Evening", {"icons": "Tela"}))
    looks = library.load_looks()
    check("looks: saved, same name replaced",
          [x.name for x in looks] == ["Day", "Evening"] and looks[1].roles == {"icons": "Tela"})
    check("looks: unique name", library.unique_look_name("Day") == "Day 2"
          and library.unique_look_name("Night") == "Night")
    library.delete_look("Day")
    check("looks: deleted", [x.name for x in library.load_looks()] == ["Evening"])

    # --- sharing codes ------------------------------------------------------------
    code = library.encode_look(look)
    check("code: prefix and URL-safe", code.startswith("looky1-")
          and all(c.isalnum() or c in "-_" for c in code))
    back = library.decode_look("  " + code[:20] + "\n" + code[20:] + " ")
    check("code: round trip (whitespace ignored)",
          back.name == look.name and back.roles == look.roles and back.sources == look.sources)
    expect_error("code: wrong prefix", lambda: library.decode_look("GTM1-abc"), "looky1-")
    expect_error("code: damaged", lambda: library.decode_look("looky1-AAAA"), "damaged")
    import base64
    import json
    import zlib

    def raw_code(obj) -> str:
        data = zlib.compress(json.dumps(obj).encode())
        return "looky1-" + base64.urlsafe_b64encode(data).decode().rstrip("=")
    expect_error("code: newer version", lambda: library.decode_look(raw_code({"v": 2})), "newer")
    evil = library.decode_look(raw_code({
        "v": 1, "name": "Evil",
        "roles": {"icons": "../../etc", "gtk": "Ok", "bogus": "x"},
        "sources": {"themes/Ok": {"product": "12; rm -rf", "file": "f"},
                    "icons/../x": {"product": "1"},
                    "themes/Ok2": {"product": "9", "file": "a\nb"}}}))
    check("code: unsafe names and sources dropped",
          evil.roles == {"gtk": "Ok"} and evil.sources == {"themes/Ok2": {"product": "9"}},
          f"{evil.roles} {evil.sources}")
    bomb = "looky1-" + base64.urlsafe_b64encode(
        zlib.compress(b'{"v":1,"name":"' + b"a" * 1_000_000 + b'"}')).decode().rstrip("=")
    expect_error("code: decompression bomb refused", lambda: library.decode_look(bomb))
    expect_error("code: too long", lambda: library.decode_look("looky1-" + "A" * 20000))

    # --- what a look needs --------------------------------------------------------
    shared = library.Look("Shared", roles={"icons": "Tela-dark", "cursors": "Gone",
                                           "gtk": "Adwaita-dark", "shell": "Missing",
                                           "gtk4": "Missing"},
                          sources={"themes/Missing": {"product": "9", "file": "m.zip",
                                                      "product_name": "M"}})
    needs = library.look_needs(shared)
    check("needs: installed and built-in themes need nothing; missing grouped by pack",
          needs.downloads == [("9", "M", "m.zip", ["Missing"])] and needs.unknown == ["Gone"],
          f"{needs}")
    check("available: gtk4 must be one of the user's themes",
          library.theme_available("gtk4", "Combo") and not library.theme_available("gtk4", "Tela"))
    check("ranking: recorded file first, then the best name match",
          [f.name for f in library._rank_files(
              [rf("Big-Pack.tar.xz"), rf("Readme.pdf"), rf("Orchis-dark.zip"), rf("old.tar.gz")],
              "old.tar.gz", ["Orchis-dark-compact"])] ==
          ["old.tar.gz", "Orchis-dark.zip", "Big-Pack.tar.xz"])

    # --- previews -------------------------------------------------------------------
    pack = Path(tempfile.mkdtemp(prefix="looky-test-preview-"))
    base = icon_theme(pack, "Icons")
    make("Icons/48x48/places/folder.svg", "<svg/>", pack)
    make("Icons/scalable/apps/utilities-terminal.svg", "<svg/>", pack)
    os.symlink("folder.svg", pack / "Icons/48x48/places/user-home.svg")
    os.symlink("/etc/passwd", pack / "Icons/48x48/places/text-x-generic.svg")
    icon_theme(pack, "Icons-dark", inherits="Icons,hicolor")
    make("Icons-dark/48x48/places/folder.svg", "<svg dark/>", pack)
    got = [p.relative_to(pack).as_posix() for p in previews.sample_icons(base)]
    check("icons: found, links inside followed, links outside ignored",
          got == ["Icons/48x48/places/folder.svg", "Icons/scalable/apps/utilities-terminal.svg"],
          str(got))
    dark = [p.relative_to(pack).as_posix() for p in previews.sample_icons(pack / "Icons-dark")]
    check("icons: dark variant falls back to the theme it inherits",
          dark[0] == "Icons-dark/48x48/places/folder.svg"
          and "Icons/scalable/apps/utilities-terminal.svg" in dark, str(dark))
    check("icons: no index.theme → nothing", previews.sample_icons(pack) == [])

    def xcursor(sizes):
        ntoc = len(sizes)
        header = struct.pack("<4sIII", b"Xcur", 16, 0x10000, ntoc)
        toc, chunks = b"", b""
        offset = 16 + 12 * ntoc
        for size in sizes:
            toc += struct.pack("<III", 0xFFFD0002, size, offset + len(chunks))
            chunk = struct.pack("<IIIIIIIII", 36, 0xFFFD0002, size, 1, size, size, 0, 0, 0)
            chunk += bytes([size % 256]) * (size * size * 4)
            chunks += chunk
        return header + toc + chunks
    cur = pack / "Cur/cursors"
    cur.mkdir(parents=True)
    (cur / "left_ptr").write_bytes(xcursor([24, 32, 48]))
    os.symlink("left_ptr", cur / "hand2")
    (cur / "xterm").write_bytes(b"Xcur" + b"\xff" * 40)
    image = previews.read_xcursor(cur / "left_ptr")
    check("xcursor: picks the size closest to 32",
          image is not None and image[:2] == (32, 32) and len(image[2]) == 32 * 32 * 4
          and image[2][:1] == bytes([32]))
    check("xcursor: garbage → None", previews.read_xcursor(cur / "xterm") is None)
    trunc = cur / "watch"
    trunc.write_bytes(xcursor([32])[:200])
    check("xcursor: truncated → None", previews.read_xcursor(trunc) is None)
    names = [p.name for p in previews.sample_cursor_files(pack / "Cur")]
    check("cursors: samples, a link to the same file counted once",
          names == ["left_ptr", "xterm", "watch"], str(names))

    # --- Flatpak apps override -----------------------------------------------------
    os.environ["LOOKY_TEST_FLATPAK_OVERRIDES"] = "1"
    path = flatpak_apps.override_file()
    check("flatpak: override file in the fake home", str(path).startswith(str(FAKE)))
    check("flatpak: off at first", not flatpak_apps.enabled())
    make(str(path.relative_to(FAKE)),
         "# mine\n[Context]\nfilesystems=~/Music:ro;!xdg-data/themes;\nshared=network;\n"
         "[Environment]\nFOO=bar\n")
    own = flatpak_apps.app_override_file()
    make(str(own.relative_to(FAKE)), "[Context]\nfilesystems=~/Pictures:ro;\n")
    flatpak_apps.set_enabled(True)
    text = path.read_text()
    check("flatpak: on", flatpak_apps.enabled())
    check("flatpak: Looky keeps write access via its own override",
          "xdg-data/themes:create" in own.read_text()
          and "xdg-config/gtk-4.0:create" in own.read_text()
          and "~/Pictures:ro" in own.read_text(), own.read_text())
    check("flatpak: other settings kept, blocking entry replaced",
          "~/Music:ro" in text and "shared=network" in text and "FOO=bar" in text
          and "# mine" in text and "!xdg-data/themes" not in text, text)
    flatpak_apps.set_enabled(True)
    check("flatpak: turning on twice adds nothing",
          path.read_text().count("xdg-data/themes:ro") == 1)
    flatpak_apps.set_enabled(False)
    text = path.read_text()
    check("flatpak: off removes only ours",
          not flatpak_apps.enabled() and "~/Music:ro" in text
          and "xdg-config/gtk-4.0" not in text, text)
    check("flatpak: off removes only ours from Looky's override",
          "~/Pictures:ro" in own.read_text() and ":create" not in own.read_text(),
          own.read_text())
    own.unlink()
    flatpak_apps.set_enabled(True)
    flatpak_apps.set_enabled(False)
    check("flatpak: Looky's override deleted when nothing else in it", not own.exists())
    # 1.6.0–1.7.0 wrote only the global override: repaired at startup
    flatpak_apps.set_enabled(True)
    own.unlink()
    check("flatpak: repair adds Looky's own access", flatpak_apps.repair()
          and "xdg-data/themes:create" in own.read_text())
    check("flatpak: repair again does nothing", not flatpak_apps.repair())
    flatpak_apps.set_enabled(False)
    check("flatpak: repair does nothing when off", not flatpak_apps.repair())
    info = make("flatpak-info", "[Context]\nfilesystems=xdg-data/icons:create;"
                "xdg-data/flatpak/overrides:create;\n")
    check("flatpak: sandbox permission found", flatpak_apps._sandbox_allows(str(info)))
    info.write_text("[Context]\nfilesystems=xdg-data/flatpak/overrides:create;"
                    "!xdg-data/flatpak/overrides;\n")
    check("flatpak: permission taken away → not allowed",
          not flatpak_apps._sandbox_allows(str(info)))
    check("flatpak: no info file → not allowed",
          not flatpak_apps._sandbox_allows(str(FAKE / "nope")))
    del os.environ["LOOKY_TEST_FLATPAK_OVERRIDES"]
    expect_error("flatpak: refused in test mode", lambda: flatpak_apps.set_enabled(True))

    print()
    if failures:
        print(f"{len(failures)} FAILED: " + ", ".join(failures))
        return 1
    print("all passed")
    return 0


if __name__ == "__main__":
    sys.exit(main())
