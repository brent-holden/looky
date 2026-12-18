# Looky

A GNOME app for browsing and installing themes from
[gnome-look.org](https://www.gnome-look.org): icons, cursors, GTK themes
and GNOME Shell themes. Installed themes show up in GNOME Tweaks, or can
be applied right from Looky.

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
  | GTK | `~/.local/share/themes` | `gtk-theme` (GTK 3 apps) |
  | Shell | `~/.local/share/themes` | User Themes extension |

- **GTK 4 / libadwaita apps** (Files, Settings, …) ignore the GTK theme
  setting. *Apply ▸ Use for GTK 3 + 4 Apps…* copies a theme's GTK 4
  styles into `~/.config/gtk-4.0`, backing up anything already there;
  *Current Appearance ▸ GTK 4 Apps ▸ Revert* removes exactly those files
  and puts yours back.
- **Shell themes** need the *User Themes* GNOME extension. Looky checks
  for it, can turn it on, and links to it if it's missing.
- **Installed tab:** *Current Appearance* (what's in use, with Reset),
  then your themes grouped into families (Tela-circle's 45 variants are
  one row). Remove a whole family, just the unused variants, or one —
  with **Undo** for 10 seconds — or apply any of them. Themes in use and
  `hicolor` are protected. Themes in the older `~/.themes` folder are
  listed too.
  Applying or resetting a theme shows **Undo** for 10 seconds too.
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
  Apps* switch under Current Appearance lets them use your GTK theme and
  GTK 4 styles too, by adding read-only `xdg-data/themes` and
  `xdg-config/gtk-4.0` to Flatpak's global user override (what
  `flatpak override --user --filesystem=…` does). Turning it off removes
  exactly those two entries; nothing else in that file is touched.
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

### Not included: login screen (GDM) themes

On current GNOME, theming the login screen means replacing gnome-shell's
own theme file in `/usr` as root; every gnome-shell update overwrites
it, and a theme made for an older version can break the login screen.
The GDM themes on gnome-look.org are mostly years old and Ubuntu-only.
Looky links to [Login Manager Settings](https://flathub.org/apps/io.github.realmazharhussain.GdmSettings)
instead, an app built to do this safely.

## Installing as a Flatpak (recommended)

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
or remove its two read-only entries. If you'd rather not grant it, remove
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

## Running from source

```sh
./looky
```

Requires Python 3 with PyGObject, GTK 4 and libadwaita (on Fedora:
`python3-gobject` — the rest comes with GNOME).

`./install.sh` adds the source checkout to the app grid. Use it **or**
the Flatpak, not both: its entry in `~/.local/share/applications` has
the same ID and takes priority over the Flatpak's.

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
data/
  io.github.brent_holden.Looky.svg            app icon
  io.github.brent_holden.Looky.desktop        desktop entry (Exec filled in at install)
  io.github.brent_holden.Looky.metainfo.xml   AppStream metadata
  schemas/                         User Themes schema copy (Flatpak only)
flatpak/
  io.github.brent_holden.Looky.yml            Flatpak manifest
  build.sh                         build + install for this user (--bundle: shareable file)
  publish-repo.sh                  publish to the Flatpak repository on GitHub Pages
  looky.sh                         /app/bin launcher
src/looky/
  core.py                 fetch / download / detect / install / manage / updates (GUI-free)
  library.py              favorites, saved looks, sharing codes
  github.py               files from GitHub releases (never cloned or run)
  previews.py             sample icons and cursors for the review page
  flatpak_apps.py         the "Flatpak Apps" override switch
  main.py                 GTK 4 + libadwaita UI
tests/
  test_core.py            core logic end to end, incl. real downloads (fake home)
  test_gui_smoke.py       builds the window, checks the main menu, loads the gallery
  test_gui_manage.py      remove → undo → purge through the UI (fake home)
  test_features.py        updates, looks, sharing codes, favorites, previews,
                          GitHub links, Flatpak override (offline, fake home)
  test_gui_features.py    update badges, looks, favorites, review previews,
                          apply after installing (offline, fake home)
  render_screenshot.py    renders the window to a PNG for visual checks
```

Tests never change your real desktop: they use a throwaway home folder
and set `LOOKY_NO_SETTINGS_WRITES=1`, which makes any settings change
fail. They can also run inside the Flatpak sandbox:

```sh
flatpak run --filesystem="$PWD":ro --command=python3 \
  io.github.brent_holden.Looky -I "$PWD/tests/test_gui_smoke.py"
```

## License

Copyright © 2026 Brent Holden.

Looky is free software: you can redistribute it and/or modify it under
the terms of the GNU General Public License as published by the Free
Software Foundation, either version 3 of the License, or (at your
option) any later version. See [LICENSE](LICENSE).

Releases up to 1.4.4 declared the MIT license in their metadata; 1.4.5
and later are GPL-3.0-or-later.
