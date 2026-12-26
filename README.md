# Looky

A GNOME app for browsing and installing themes from
[gnome-look.org](https://www.gnome-look.org): icons, cursors, GTK themes
and GNOME Shell themes — and, from the .rpm/.deb packages, boot menu
(GRUB), boot splash (Plymouth) and login screen (GDM) themes. Installed
themes show up in GNOME Tweaks, or can be applied right from Looky.

![Looky's Browse view: a gallery of icon themes from gnome-look.org with ratings and download counts](docs/screenshot.png)

## What it does

- **Browse a gallery** with preview screenshots, ratings and download
  counts. Switch between *Icon Themes*, *Cursor Themes*, *GTK Themes*
  and *Shell Themes*; sort by rating, newest or name; search.
- **Favorites:** star a pack on its page; *★ Favorites* in the category
  list shows the ones you starred (searchable, sortable, offline).
- **Install with one click,** or *Install ▸ Install and Apply*. Looky
  works out what each folder in a pack is by looking inside it, so one
  pack can hold several kinds (Orchis ships GTK + Shell themes in each
  variant). Before installing you see a few of each icon theme's icons
  and cursor theme's cursors, and can pick one to apply right away:

  | Kind | Installed to | Applied via |
  |---|---|---|
  | Icons | `~/.local/share/icons` | `icon-theme` |
  | Cursors | `~/.local/share/icons` | `cursor-theme` |
  | GTK | `~/.local/share/themes` | every app (see below) |
  | Shell | `~/.local/share/themes` | User Themes extension |

- **One theme on every app.** *Apply* on a GTK theme doesn't just set
  the GTK theme setting. Different kinds of app pick up a theme from
  different places, and setting only one of them is what leaves, say,
  macOS-style buttons on Slack and round grey ones on Files. So *Apply*
  sets all of them at once, with one **Undo**:

  | Apps | How they get the theme |
  |---|---|
  | GTK 3 apps, and Electron/Chromium apps (Slack, VS Code, Capacities, …), which draw their title bar with GTK 3 | `gtk-theme` |
  | GTK 4 / libadwaita apps (Files, Settings, …) | the theme's GTK 4 styles, copied into `~/.config/gtk-4.0` (back to the default if the theme has none, rather than keeping another theme's) |
  | the Shell | User Themes, if the theme has a Shell part and the extension is on |
  | light/dark | `color-scheme` set to match a `…-Dark` or `…-Light` theme (left alone if the name doesn't say) |
  | Flatpak apps, Electron ones included | the *Flatpak Apps* switch (below) is turned on if it's off |

  Restart open apps to see it. Qt apps don't use GTK themes, so they
  aren't affected. *Install ▸ Install and Apply* on a GTK theme does the
  same.
- **Your Apps Don't All Match:** *Current Appearance* warns when they
  won't (GTK 3 and GTK 4 apps on different themes, GTK 4 styles that
  can't load, styles in `~/.config/gtk-4.0` Looky didn't put there, or
  Flatpak apps that can't see your GTK theme) and its **Fix** applies
  your GTK theme everywhere.
- **GTK 4 / libadwaita apps** (Files, Settings, …) ignore the GTK theme
  setting. Picking a theme under *Current Appearance ▸ GTK 4 Apps* (or
  *⋮ ▸ Use for GTK 3 + 4 Apps…* on a theme) copies its GTK 4 styles into
  `~/.config/gtk-4.0`, backing up anything already there; choosing
  *Default (libadwaita)* there removes exactly those files and puts yours
  back. Some themes (WhiteSur, for one) pack their GTK 4 styles into a
  `gtk.gresource`, with a `gtk.css` that only imports from it. GTK only
  reads that bundle for themes in a themes folder, never from
  `~/.config/gtk-4.0`, so a plain copy silently does nothing: Looky
  unpacks it into ordinary files instead. (1.8 and earlier copied it
  as-is; *Current Appearance* flags that, and **Fix** or applying the
  theme again repairs it.)
- **Shell themes** need the *User Themes* GNOME extension. Looky checks
  for it, can turn it on, and links to it if it's missing.
- **Installed tab:** *Current Appearance* has a dropdown for each part —
  Icons, Cursor, GTK 3, GTK 4 and Shell — listing your installed themes
  (and the default); pick one and it's applied. Below, your themes are
  grouped into families (Tela-circle's 45 variants are one row). Every
  theme has an **Apply** button (or click the row): in *Icon Themes* it
  sets your icons, in *Cursor Themes* your cursor, and in *GTK and Shell
  Themes* every app and the Shell (see *One theme on every app* above). A family's
  **Apply ▾** picks a variant without opening the family; the one in use
  has a ✓ and shows **In Use**. Other uses (a pack's cursors, GTK 4
  apps, the login screen) and **Remove** are under *⋮*: remove one
  theme, a whole family, or just its unused variants, with **Undo** for
  10 seconds. Themes in use and `hicolor` are protected. Themes in the
  older `~/.themes` folder are listed too. The whole-computer sections
  (*Boot and Login Screen*, *Installed for All Users*) come after your
  own themes.
  Applying a theme shows **Undo** for 10 seconds too.
- **Updates:** Looky remembers which file of a pack it installed (by the
  checksum gnome-look.org publishes) and checks once per session whether
  the pack still offers it. Changed packs get an *Update* badge, and are
  listed under *Updates Available* with *Update* / *Update All*: that
  downloads the pack again and replaces the same theme folders. Themes
  installed before 1.6 are compared by date instead.
- **Saved looks:** *Saved Looks ▸ Save Current…* keeps your icon, cursor,
  GTK 3, GTK 4 and Shell theme under a name; *Apply* switches back to all
  of them at once (with Undo). *⋮ ▸ Copy Sharing Code* gives a `looky1-…`
  code; anyone can paste it into *Import…* (or menu ▸ *Import a shared
  look…*, or drop it on the window) to get the same look — themes they
  don't have are downloaded from the same gnome-look.org packs first. A
  code holds only theme names and public gnome-look.org pack IDs and file
  names.
- **Themes installed some other way** can be linked to their pack (*⋮ ▸
  Find Its Pack on gnome-look.org…*), so they get its page and update
  notices; *Unlink from Pack* undoes it.
- **Flatpak apps** already use your icon and cursor theme. The *Flatpak
  Apps* switch under Current Appearance (turned on by *Apply* on a GTK
  theme) lets them use your GTK theme and GTK 4 styles too, by adding read-only `xdg-data/themes` and
  `xdg-config/gtk-4.0` to Flatpak's global user override (what
  `flatpak override --user --filesystem=…` does). Turning it off removes
  exactly those two entries; nothing else in that file is touched.
  Because the global override applies to Looky too, the switch also
  gives Looky's own override (`overrides/io.github.brent_holden.Looky`)
  back the write access it needs to install themes, and takes that out
  again when turned off. (1.6.0–1.7.0 didn't, so GTK and Shell theme
  installs failed with "read-only file system" once the switch was on;
  1.7.1 repairs this at startup — restart Looky once if it says so.)
- **Also:** paste a gnome-look.org or GitHub link (menu ▸ *Install from
  link…*), or pick / drop a downloaded `.tar.gz`, `.tar.xz`, `.zip` or
  `.7z`.
- **GitHub:** packs whose files only live on GitHub (the gnome-look page
  shows *Get from GitHub*), and GitHub project links, offer the latest
  release's files and its source archive — or the default branch's
  archive if there are no releases. Nothing is cloned or run: packs with
  ready-made theme folders install, ones that need the author's build
  script are refused, as with any other archive.

> **Tip:** GNOME Tweaks only scans for themes when it starts — close
> and reopen it after installing something new.

### Boot and login screen themes

When Looky is installed from the **.rpm or .deb package** (see
[Installing the .rpm or .deb package](#installing-the-rpm-or-deb-package)),
or runs from source, it also handles themes for the whole computer. These need root: Looky
asks for an administrator password (`pkexec`) once per change. The
Flatpak can't ask for one (that would mean letting it run anything on
your computer), so there it links to
[Login Manager Settings](https://flathub.org/apps/io.github.realmazharhussain.GdmSettings)
for the login screen instead.

Browse gets *GRUB Themes*, *Boot Splash Themes* and *Login Screen Themes*;
the Installed tab gets a *Boot and Login Screen* group:

| | What Looky does | Restore |
|---|---|---|
| **Boot menu (GRUB)** | installs into `/boot/grub2/themes` (or `/boot/grub/themes`); *Apply* saves `/etc/default/grub`, sets `GRUB_THEME`, switches `GRUB_TERMINAL_OUTPUT` from `console` to `gfxterm`, shows the menu (Fedora hides it: `menu_auto_hide`), and runs `grub2-mkconfig` / `update-grub`. If that fails, the old settings are put back. | the saved `/etc/default/grub` and `menu_auto_hide` |
| **Boot splash (Plymouth)** | installs into `/usr/share/plymouth/themes`; *Apply* runs `plymouth-set-default-theme -R` (or `update-alternatives` + `update-initramfs` on Debian/Ubuntu), which rebuilds the boot files — it can take a minute | the splash from before Looky |
| **Login screen (GDM)** | builds a new `gnome-shell-theme.gresource` from GNOME's own plus a Shell theme's files (*Use for Login Screen…* on any Shell theme), or uses a ready-made one from a pack; keeps GNOME's original under `/var/lib/looky` (Debian/Ubuntu: via `update-alternatives`) | GNOME's own file |
| **All users** | *Install for All Users* on the review page puts icon, cursor, GTK and Shell themes into `/usr/share` | *⋮ ▸ Remove for All Users…* under *Installed for All Users* |

Good to know:

- The login screen resource is also the default Shell look for anyone
  who hasn't picked a Shell theme. It shows after logging out. A
  gnome-shell update replaces it with GNOME's own; Looky notices and says
  so — apply it again if you like.
- A theme made for an older GNOME can look wrong on the login screen;
  *Restore* puts GNOME's own back.
- Boot and login themes in a pack are never ticked by default on the
  review page.
- Looky only ever replaces or removes system themes it installed itself
  (they carry a `.looky-installed` marker), never ones that came with
  the system. Backups and state live in `/var/lib/looky`.
- Needs `pkexec` (polkit), the GRUB / Plymouth tools for those features,
  and `glib-compile-resources` for login screen themes (Fedora:
  `glib2-devel`, Debian/Ubuntu: `libglib2.0-dev-bin`).

## Which package?

| | Flatpak | .rpm / .deb |
|---|---|---|
| Icons, cursors, GTK, Shell themes, looks, updates… | ✓ | ✓ |
| Boot menu, boot splash, login screen, all-users themes | — (the sandbox can't ask for root) | ✓ |
| Sandboxed | ✓ | — |
| Updates | automatic (`flatpak update`, GNOME Software) | download the new release |

Install one or the other: both use the same app ID, so with both
installed only one shows up in the app grid.

## Installing as a Flatpak

```sh
flatpak install --user https://brent-holden.github.io/looky/looky.flatpakref
```

This installs from Looky's own Flatpak repository (signed, on GitHub
Pages), so updates arrive with `flatpak update` and in GNOME Software.
It also adds Flathub, for the GNOME 51 runtime.

To build it yourself instead (one-time setup, then re-run after any code
change):

```sh
flatpak install --user flathub org.flatpak.Builder org.gnome.Sdk//51
./flatpak/build.sh            # build + install for your user
./flatpak/build.sh --bundle   # also write looky.flatpak, a single shareable file
./flatpak/publish-repo.sh     # maintainers: publish to the Flatpak repository
```

A bundle installs elsewhere with `flatpak install --user looky.flatpak`
(each [release](https://github.com/brent-holden/looky/releases) has one
attached), but doesn't update itself.

It appears in the app grid as *Looky*, or run `flatpak run io.github.brent_holden.Looky`.

### Upgrading from 1.4.x (`dev.bholden.Looky`)

Since 1.5.0 the app ID is `io.github.brent_holden.Looky`, so Flatpak
treats it as a new app. Flatpak only migrates app data across a rename
when the app comes from a Flatpak repository, not from a bundle, so copy
it yourself. That keeps the record of which themes Looky installed, which
the Manage page needs. Before you first start the new version:

```sh
mkdir -p ~/.var/app/io.github.brent_holden.Looky
cp -a ~/.var/app/dev.bholden.Looky/. ~/.var/app/io.github.brent_holden.Looky/
flatpak uninstall --user dev.bholden.Looky
```

Your installed themes stay where they are (`~/.local/share/icons`,
`~/.local/share/themes`); only Looky's own list of them lives in the app
data folder.

### Sandbox permissions

| Permission | Why |
|---|---|
| `--share=network` | gnome-look.org API, downloads, previews |
| `--filesystem=xdg-data/icons:create` | icon and cursor themes (`~/.local/share/icons`) |
| `--filesystem=xdg-data/themes:create` | GTK and Shell themes (`~/.local/share/themes`) |
| `--filesystem=~/.themes` | list and remove themes in the older location |
| `--filesystem=xdg-config/gtk-4.0:create` | optional *Use for GTK 4 apps* (with backup) |
| `--filesystem=xdg-data/flatpak/overrides:create` | optional *Flatpak Apps* switch (see below) |
| `--filesystem=xdg-run/dconf`, `~/.config/dconf:ro`, `--talk-name=ca.desrt.dconf` | read and apply the appearance settings |
| `--talk-name=org.gnome.Shell.Extensions` | check / turn on the User Themes extension |
| `--talk-name=org.gnome.tweaks` | the *Open GNOME Tweaks* button (D-Bus activation only) |

The overrides permission is broad: whatever can write Flatpak's override
files can give any Flatpak app — Looky included — any permission
(Flatseal needs the same one). Looky only reads that folder to show the
switch, and writes only the `filesystems` key of the `global` file, to add
or remove its two read-only entries, and of its own
`io.github.brent_holden.Looky` file, so its theme folders stay writable
for itself. If you'd rather not grant it, remove
it with Flatseal or `flatpak override --user
--nofilesystem=xdg-data/flatpak/overrides io.github.brent_holden.Looky`;
Looky then hides the switch (it checks its own sandbox permissions), and
everything else works.

The GNOME runtime has no dconf GSettings backend, so the manifest
bundles just that module (built from dconf 51.0), plus a copy of the
User Themes extension's settings schema. Only Looky's `gsettings`
subprocess uses them (`core._gsettings_env`), and only for the
icon, cursor, GTK and shell theme keys; everything else stays in the
sandbox's private store.

## Installing the .rpm or .deb package

Each [release](https://github.com/brent-holden/looky/releases) has a
`looky-X.Y.Z-1.fcNN.noarch.rpm` and a `looky_X.Y.Z_all.deb` (no
architecture: Looky is Python). Download the one for your system, then:

```sh
sudo dnf install ./looky-*.noarch.rpm     # Fedora
sudo apt install ./looky_*_all.deb        # Debian / Ubuntu
```

This pulls in what Looky needs (Python GObject, GTK 4, libadwaita,
libarchive, polkit), and recommends `glib-compile-resources` (for login
screen themes) and the User Themes extension. Files go to
`/usr/share/looky` (with the root helper, `root_helper.py`, owned by
root), `/usr/bin/looky`, and the usual desktop entry, icon and AppStream
places. To update, install the next release the same way; remove with
`sudo dnf remove looky` / `sudo apt remove looky`.

Build them yourself with `packaging/build-rpm.sh` (needs `rpm-build`) or
`packaging/build-deb.sh` (uses `dpkg-deb`, or an Ubuntu container via podman
or docker when the host has none); both write to `dist/`.

## Running from source

```sh
./looky
```

Requires Python 3 with PyGObject, GTK 4 and libadwaita (on Fedora:
`python3-gobject` — the rest comes with GNOME).

`./install.sh` adds the source checkout to the app grid. Use it **or**
the Flatpak, not both: its entry in `~/.local/share/applications` has
the same ID and takes priority over the Flatpak's.

Running from source also enables [boot and login screen
themes](#boot-and-login-screen-themes), which need root.

## Safety notes

Archives and remote data are untrusted input and are treated that way:

- extraction uses tarfile's `data` filter (no absolute paths, no `..`
  traversal, no device nodes, no links escaping the extraction dir);
  entries it rejects are left out (and counted) rather than failing the
  whole install — some packs contain one stray link to the author's
  own home folder;
- zip extraction goes through `zipfile`, which sanitises member names;
- 7z (and RAR) are read with the system's libarchive through `ctypes`
  (no extra dependency). libarchive only parses; Looky writes every
  file itself with the same rules as tar's `data` filter — no absolute
  or `..` paths, links only if they stay inside, no device files or
  hard links, `644` permissions, size cap — and refuses
  password-protected archives;
- downloads and decompressed sizes are capped;
- preview images are only fetched from `*.pling.com` hosts and capped in
  size;
- GitHub downloads only come from `github.com` / `codeload.github.com`
  links the GitHub API hands out, and go through the same extraction
  rules; API replies are size-capped;
- sharing codes are decompressed with a size cap and every name in them
  is checked (plain folder names, numeric pack IDs) before use;
- the only code that ever runs as root is `root_helper.py`, started with
  `pkexec` from the .rpm/.deb install (`/usr/share/looky`, root-owned) or a
  source checkout — never from the Flatpak.
  It takes a list of known steps, checks every name (plain folder names
  only) and that the theme folders belong to you, drops links that lead
  outside a theme, gives files root ownership and `644`/`755`
  permissions, refuses to replace or remove anything it didn't install,
  and backs up boot and login settings before changing them;
- review-page previews only read `.svg` / `.png` icons and cursor files
  that resolve inside the pack, with size caps; the cursor reader is a
  small bounds-checked parser;
- installed files get normal `644/755` permissions — executable bits are
  stripped, and nothing from a pack is ever run (packs that only contain
  a build script are recognised and refused);
- copying GTK 4 styles skips links that point outside the theme.

Archives are unpacked into a fresh staging directory under
`~/.cache/looky/` (in the Flatpak:
`~/.var/app/io.github.brent_holden.Looky/cache/looky/`) and deleted after
installation; preview thumbnails are cached in its `previews/` subfolder
and expire after 30 days.

## Layout

```
LICENSE                   GPL-3.0 license text
looky                     launcher script (source checkout)
install.sh                add the source checkout to the app grid
packaging/
  stage.sh                lays out the files of a system package (shared)
  looky.spec              .rpm spec          build-rpm.sh   → dist/*.rpm
  build-deb.sh            .deb               looky-launcher → /usr/bin/looky
.github/workflows/
  ci.yml                  lint, metadata, all tests, .deb build + lint, on every push
  release.yml             builds, test-installs and attaches the .rpm and .deb to each release
data/
  io.github.brent_holden.Looky.svg            app icon
  io.github.brent_holden.Looky.desktop        desktop entry (Exec filled in at install)
  io.github.brent_holden.Looky.metainfo.xml   AppStream metadata
  schemas/                         User Themes schema copy (Flatpak only)
flatpak/
  io.github.brent_holden.Looky.yml            Flatpak manifest
  build.sh                         build + install for this user (--bundle: shareable file)
  publish-repo.sh                  publish to the Flatpak repository on GitHub Pages
                                   (with site/index.html as its front page)
  looky.sh                         /app/bin launcher
site/
  index.html                       landing page at https://brent-holden.github.io/looky/
src/looky/
  core.py                 fetch / download / detect / install / manage / updates (GUI-free)
  library.py              favorites, saved looks, sharing codes
  github.py               files from GitHub releases (never cloned or run)
  previews.py             sample icons and cursors for the review page
  flatpak_apps.py         the "Flatpak Apps" override switch
  system.py               boot menu, boot splash, login screen, all users (reads; runs the helper)
  root_helper.py          the steps run as root via pkexec (source checkout only)
  main.py                 GTK 4 + libadwaita UI
tests/
  test_core.py            core logic end to end, incl. real downloads (fake home)
  test_gui_smoke.py       builds the window, checks the main menu, loads the gallery
  test_gui_manage.py      remove → undo → purge through the UI (fake home)
  test_features.py        updates, looks, sharing codes, favorites, previews,
                          GitHub links, Flatpak override (offline, fake home)
  test_gui_features.py    update badges, looks, favorites, review previews,
                          apply after installing (offline, fake home)
  test_system.py          root helper against a fake system folder: GRUB, Plymouth,
                          login screen, all users (no root; commands only logged)
  test_gui_system.py      the Boot and Login Screen group and installs (same fakes)
  render_screenshot.py    renders the window to a PNG (docs/screenshot.png)
  headless.sh             runs a GUI test on a private headless display
```

Tests never change your real desktop: they use a throwaway home folder
and set `LOOKY_NO_SETTINGS_WRITES=1`, which makes any settings change
fail. Run the GUI tests through `tests/headless.sh` so their windows
don't pop up on your desktop — it starts a headless mutter (or Xvfb) in
its own D-Bus session:

```sh
tests/headless.sh python3 -I tests/test_gui_smoke.py
tests/headless.sh python3 -I tests/render_screenshot.py docs/screenshot.png 10000
```

They can also run inside the Flatpak sandbox:

```sh
flatpak run --filesystem="$PWD":ro --command=python3 \
  io.github.brent_holden.Looky -I "$PWD/tests/test_gui_smoke.py"
```

## Releasing

For maintainers; every release ships all three packages.

1. Bump `__version__` in `src/looky/__init__.py`, add a `<release>` to
   the metainfo, update this README; merge to `main` with CI green.
2. `flatpak/publish-repo.sh` — signed Flatpak repository (GitHub Pages).
3. `flatpak/build.sh --bundle` — writes `looky.flatpak` (and installs it
   locally).
4. Copy `looky.flatpak` to `io.github.brent_holden.Looky-vX.Y.Z.flatpak`,
   then `gh release create vX.Y.Z --title "Looky X.Y.Z" --notes "…"
   io.github.brent_holden.Looky-vX.Y.Z.flatpak` — publishing the release
   runs `release.yml`, which attaches the .rpm and .deb. Check the release
   ends up with all three files.

## License

Copyright © 2026 Brent Holden.

Looky is free software: you can redistribute it and/or modify it under
the terms of the GNU General Public License as published by the Free
Software Foundation, either version 3 of the License, or (at your
option) any later version. See [LICENSE](LICENSE).

Releases up to 1.4.4 declared the MIT license in their metadata; 1.4.5
and later are GPL-3.0-or-later.
