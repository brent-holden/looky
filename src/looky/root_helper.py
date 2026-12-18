#!/usr/bin/python3 -I
# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Brent Holden
"""Looky's root helper: the only code Looky ever runs as root.

Started by Looky (from the .rpm/.deb packages or a source checkout, never
from the Flatpak) as

    pkexec /usr/bin/python3 -I root_helper.py PLAN.json

so one password prompt covers one batch of steps.  PLAN.json is
``{"ops": [{"op": ..., ...}, ...]}``; the steps run in order and stop at
the first failure.  The result is printed as JSON on stdout.

It is deliberately standalone (no imports from Looky) and strict:

* names are plain folder names; source folders must be real folders
  owned by the user who asked (or root);
* it only replaces or removes themes that carry its own marker file,
  never ones that came with the system;
* links inside copied themes must stay inside them; files get root
  ownership and 644/755 permissions;
* every change to boot or login configuration is backed up under
  /var/lib/looky first, and undone again if regenerating fails.

For the test-suite only (never when running as root) paths can be
redirected under ``LOOKY_HELPER_ROOT`` and commands named in
``LOOKY_HELPER_FAKE`` are logged instead of run.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
import stat
import subprocess
import sys
import tempfile
import time

TEST = os.geteuid() != 0
PREFIX = os.environ.get("LOOKY_HELPER_ROOT", "") if TEST else ""
FAKE = set(filter(None, os.environ.get("LOOKY_HELPER_FAKE", "").split(","))) if TEST else set()
TOOLS = os.environ.get("LOOKY_HELPER_TOOLS") if TEST else None   # pretend only these exist
os.environ["PATH"] = "/usr/sbin:/usr/bin:/sbin:/bin"
os.umask(0o022)

NAME_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9._+-]{0,79}")
MARKER = ".looky-installed"
STATE = "/var/lib/looky"
GDM_RESOURCE = "/usr/share/gnome-shell/gnome-shell-theme.gresource"
GDM_ALTERNATIVE = "/usr/share/gnome-shell/gdm-theme.gresource"     # Debian / Ubuntu
GDM_OURS_ALT = "/usr/share/gnome-shell/theme/looky/gnome-shell-theme.gresource"
RESOURCE_PREFIX = "/org/gnome/shell/theme"
MAX_RESOURCE = 64 << 20
DEST = {"icons": "/usr/share/icons", "themes": "/usr/share/themes",
        "plymouth": "/usr/share/plymouth/themes"}


class HelperError(Exception):
    pass


def P(path: str) -> str:
    """Where an absolute system path really is (redirected in tests)."""
    return PREFIX + path


def which(name: str) -> str | None:
    if TOOLS is not None:
        return name if name in TOOLS.split(",") else None
    return shutil.which(name)


def run(cmd: list[str], timeout: int = 900) -> str:
    if os.path.basename(cmd[0]) in FAKE:
        os.makedirs(P(STATE), exist_ok=True)
        with open(P(STATE) + "/commands.log", "a", encoding="utf-8") as log:
            log.write(" ".join(cmd) + "\n")
        return os.environ.get("LOOKY_HELPER_FAKE_OUTPUT_" + os.path.basename(cmd[0])
                              .replace("-", "_"), "")
    try:
        proc = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout)
    except (OSError, subprocess.SubprocessError) as exc:
        raise HelperError(f"Couldn't run {cmd[0]}: {exc}") from exc
    if proc.returncode != 0:
        tail = (proc.stderr or proc.stdout).strip().splitlines()[-5:]
        raise HelperError(f"{os.path.basename(cmd[0])} failed:\n" + "\n".join(tail))
    return proc.stdout


def check_name(name) -> str:
    if not isinstance(name, str) or not NAME_RE.fullmatch(name) or ".." in name:
        raise HelperError(f"Not an acceptable theme name: {name!r}")
    return name


def check_source(path, *, file: bool = False) -> str:
    """A real folder (or file) owned by the user who asked, or by root."""
    if not isinstance(path, str) or not os.path.isabs(path):
        raise HelperError("The theme's location isn't valid.")
    try:
        st = os.lstat(path)
    except OSError as exc:
        raise HelperError(f"The theme to install is gone: {exc}") from exc
    wanted = stat.S_ISREG if file else stat.S_ISDIR
    if not wanted(st.st_mode):
        raise HelperError("The theme to install isn't a plain " + ("file." if file else "folder."))
    caller = int(os.environ.get("PKEXEC_UID", os.getuid()))
    if st.st_uid not in (0, caller):
        raise HelperError("The theme to install belongs to someone else.")
    return path


def sha256(path: str) -> str:
    digest = hashlib.sha256()
    with open(path, "rb") as fh:
        for chunk in iter(lambda: fh.read(1 << 16), b""):
            digest.update(chunk)
    return digest.hexdigest()


def state_dir(*parts: str) -> str:
    path = os.path.join(P(STATE), *parts)
    os.makedirs(path, mode=0o755, exist_ok=True)
    return path


def read_json(path: str) -> dict:
    try:
        with open(path, encoding="utf-8") as fh:
            data = json.load(fh)
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def write_file(path: str, data: bytes, mode: int = 0o644) -> None:
    """Atomically replace a file."""
    directory = os.path.dirname(path)
    fd, tmp = tempfile.mkstemp(prefix=".looky-", dir=directory)
    try:
        with os.fdopen(fd, "wb") as out:
            out.write(data)
        os.chmod(tmp, mode)
        os.replace(tmp, path)
    except BaseException:
        if os.path.exists(tmp):
            os.unlink(tmp)
        raise


def write_json(path: str, data: dict) -> None:
    write_file(path, json.dumps(data, indent=1).encode())


# --- copying themes ----------------------------------------------------------


def _sanitize_tree(root: str) -> None:
    """Drop links leading outside ``root`` and anything that isn't a file,
    folder or link; set root ownership and normal permissions."""
    real_root = os.path.realpath(root)
    for dirpath, dirnames, filenames in os.walk(root):
        for name in dirnames + filenames:
            path = os.path.join(dirpath, name)
            st = os.lstat(path)
            if stat.S_ISLNK(st.st_mode):
                target = os.readlink(path)
                resolved = os.path.realpath(os.path.join(dirpath, target))
                if os.path.isabs(target) or os.path.commonpath([resolved, real_root]) != real_root:
                    os.unlink(path)
                    if name in dirnames:
                        dirnames.remove(name)
                    continue
                if not TEST:
                    os.lchown(path, 0, 0)
                continue
            if not (stat.S_ISREG(st.st_mode) or stat.S_ISDIR(st.st_mode)):
                os.unlink(path)
                continue
            os.chmod(path, 0o755 if stat.S_ISDIR(st.st_mode) else 0o644)
            if not TEST:
                os.chown(path, 0, 0)
    os.chmod(root, 0o755)
    if not TEST:
        os.chown(root, 0, 0)


def _ours(path: str) -> bool:
    return os.path.isfile(os.path.join(path, MARKER)) and not os.path.islink(path)


def grub_dir() -> str:
    for candidate in ("/boot/grub2", "/boot/grub"):
        if os.path.isdir(P(candidate)):
            return candidate
    raise HelperError("Couldn't find GRUB's folder (/boot/grub2 or /boot/grub).")


def dest_root(kind: str) -> str:
    if kind == "grub":
        return grub_dir() + "/themes"
    if kind not in DEST:
        raise HelperError(f"Unknown kind of theme: {kind!r}")
    return DEST[kind]


def _validate_kind(kind: str, src: str, name: str) -> None:
    if kind == "grub" and not os.path.isfile(os.path.join(src, "theme.txt")):
        raise HelperError("That isn't a GRUB theme (no theme.txt).")
    if kind == "plymouth" and not os.path.isfile(os.path.join(src, name + ".plymouth")):
        raise HelperError(f"That isn't a boot splash theme (no {name}.plymouth).")
    if kind == "icons" and not (os.path.isfile(os.path.join(src, "index.theme"))
                                or os.path.isdir(os.path.join(src, "cursors"))):
        raise HelperError("That isn't an icon or cursor theme.")
    if kind == "themes" and not any(os.path.isdir(os.path.join(src, d))
                                    for d in ("gtk-3.0", "gtk-4.0", "gnome-shell")):
        raise HelperError("That isn't a GTK or Shell theme.")


def op_install(op: dict) -> dict:
    kind, name = op.get("kind"), check_name(op.get("name"))
    src = check_source(op.get("src"))
    _validate_kind(kind, src, name)
    root = dest_root(kind)
    os.makedirs(P(root), mode=0o755, exist_ok=True)
    target = os.path.join(P(root), name)
    if os.path.lexists(target) and not _ours(target):
        raise HelperError(f"“{name}” is already in {root} and didn't come from Looky; "
                          "Looky won't replace it.")
    staging = tempfile.mkdtemp(prefix=f".looky-new-{name}-", dir=P(root))
    os.rmdir(staging)
    try:
        shutil.copytree(src, staging, symlinks=True)
        _sanitize_tree(staging)
        with open(os.path.join(staging, MARKER), "w", encoding="utf-8") as fh:
            fh.write(json.dumps({"installed": time.strftime("%Y-%m-%dT%H:%M:%S"),
                                 "product": str(op.get("product", ""))[:20]}))
        os.chmod(os.path.join(staging, MARKER), 0o644)
        old = None
        if os.path.lexists(target):
            old = tempfile.mkdtemp(prefix=f".looky-old-{name}-", dir=P(root))
            os.rmdir(old)
            os.rename(target, old)
        os.rename(staging, target)
        if old:
            shutil.rmtree(old, ignore_errors=True)
    finally:
        shutil.rmtree(staging, ignore_errors=True)
    if kind == "icons" and which("gtk-update-icon-cache") and os.path.isfile(
            os.path.join(target, "index.theme")):
        try:
            run(["gtk-update-icon-cache", "-q", "-f", root + "/" + name], timeout=300)
        except HelperError:
            pass   # only a speed-up
    return {"installed": f"{root}/{name}"}


def op_remove(op: dict) -> dict:
    kind, name = op.get("kind"), check_name(op.get("name"))
    root = dest_root(kind)
    target = os.path.join(P(root), name)
    if not os.path.lexists(target):
        return {"removed": None}
    if not _ours(target):
        raise HelperError(f"“{name}” didn't come from Looky; Looky won't remove it.")
    if kind == "grub" and grub_current_theme() == name:
        raise HelperError(f"“{name}” is the boot menu theme in use — restore the default first.")
    if kind == "plymouth" and plymouth_current() == name:
        raise HelperError(f"“{name}” is the boot splash in use — switch to another first.")
    shutil.rmtree(target)
    return {"removed": f"{root}/{name}"}


# --- GRUB --------------------------------------------------------------------

GRUB_DEFAULT = "/etc/default/grub"


def _set_var(text: str, key: str, value: str | None) -> str:
    """Set (or with None, comment out) KEY=... in /etc/default/grub text."""
    pattern = re.compile(rf"^[ \t]*{key}=.*$", re.MULTILINE)
    if value is None:
        return pattern.sub(lambda m: "#" + m.group(0).lstrip() + "   # (Looky)", text)
    line = f'{key}="{value}"'
    if pattern.search(text):
        return pattern.sub(lambda m: line, text, count=1)
    return text.rstrip("\n") + "\n" + line + "\n"


def _get_var(text: str, key: str) -> str | None:
    found = None
    for m in re.finditer(rf"^[ \t]*{key}=(.*)$", text, re.MULTILINE):
        found = m.group(1).strip().strip("'\"")
    return found


def grub_current_theme() -> str:
    try:
        with open(P(GRUB_DEFAULT), encoding="utf-8") as fh:
            value = _get_var(fh.read(), "GRUB_THEME") or ""
    except OSError:
        return ""
    m = re.search(r"/themes/([^/]+)/[^/]+$", value)
    return m.group(1) if m else ""


def grub_regenerate() -> None:
    if which("update-grub"):
        run(["update-grub"])
    elif which("grub2-mkconfig"):
        run(["grub2-mkconfig", "-o", "/boot/grub2/grub.cfg"])
    elif which("grub-mkconfig"):
        run(["grub-mkconfig", "-o", "/boot/grub/grub.cfg"])
    else:
        raise HelperError("No GRUB configuration tool found (update-grub, grub2-mkconfig).")


def _editenv() -> str | None:
    return which("grub2-editenv") or which("grub-editenv")


def op_grub_apply(op: dict) -> dict:
    name = check_name(op.get("name"))
    gdir = grub_dir()
    theme_txt = f"{gdir}/themes/{name}/theme.txt"
    if not os.path.isfile(P(theme_txt)):
        raise HelperError(f"The GRUB theme “{name}” isn't installed.")
    with open(P(GRUB_DEFAULT), encoding="utf-8") as fh:
        before = fh.read()
    folder = state_dir("grub")
    original = os.path.join(folder, "default-grub.orig")
    state_path = os.path.join(folder, "state.json")
    state = read_json(state_path)
    if not os.path.exists(original):
        write_file(original, before.encode())
        state = {}

    text = _set_var(before, "GRUB_THEME", theme_txt)
    # a theme needs the graphical terminal (Fedora defaults to "console")
    output = _get_var(text, "GRUB_TERMINAL_OUTPUT")
    if output is not None and "gfxterm" not in output:
        text = _set_var(text, "GRUB_TERMINAL_OUTPUT", "gfxterm")
    terminal = _get_var(text, "GRUB_TERMINAL")
    if terminal is not None and "console" in terminal:
        text = _set_var(text, "GRUB_TERMINAL", None)
    style = _get_var(text, "GRUB_TIMEOUT_STYLE")
    if style == "hidden":
        text = _set_var(text, "GRUB_TIMEOUT_STYLE", "menu")

    write_file(P(GRUB_DEFAULT), text.encode())
    try:
        grub_regenerate()
    except HelperError:
        write_file(P(GRUB_DEFAULT), before.encode())   # put it back as it was
        raise
    # Fedora hides the menu unless the last boot failed: show it, or the
    # theme is never seen
    editenv = _editenv()
    if editenv and "menu_auto_hide" not in state:
        listing = run([editenv, "-", "list"])
        hidden = re.search(r"^menu_auto_hide=(\S+)", listing, re.MULTILINE)
        state["menu_auto_hide"] = hidden.group(1) if hidden else ""
        if hidden:
            run([editenv, "-", "unset", "menu_auto_hide"])
    state["theme"] = name
    write_json(state_path, state)
    return {"grub_theme": name}


def op_grub_restore(op: dict) -> dict:
    folder = os.path.join(P(STATE), "grub")
    original = os.path.join(folder, "default-grub.orig")
    if not os.path.isfile(original):
        raise HelperError("There are no saved GRUB settings to restore.")
    state = read_json(os.path.join(folder, "state.json"))
    with open(P(GRUB_DEFAULT), encoding="utf-8") as fh:
        before = fh.read()
    with open(original, "rb") as fh:
        write_file(P(GRUB_DEFAULT), fh.read())
    try:
        grub_regenerate()
    except HelperError:
        write_file(P(GRUB_DEFAULT), before.encode())
        raise
    editenv = _editenv()
    if editenv and state.get("menu_auto_hide"):
        run([editenv, "-", "set", f"menu_auto_hide={state['menu_auto_hide']}"])
    shutil.rmtree(folder, ignore_errors=True)
    return {"grub_restored": True}


# --- Plymouth (boot splash) --------------------------------------------------


def plymouth_current() -> str:
    try:
        with open(P("/etc/plymouth/plymouthd.conf"), encoding="utf-8") as fh:
            m = re.search(r"^\s*Theme\s*=\s*(\S+)", fh.read(), re.MULTILINE)
            if m:
                return m.group(1)
    except OSError:
        pass
    link = P(DEST["plymouth"] + "/default.plymouth")
    if os.path.islink(link):
        return os.path.basename(os.path.realpath(link)).removesuffix(".plymouth")
    return ""


def _plymouth_set(name: str) -> None:
    if which("plymouth-set-default-theme"):
        run(["plymouth-set-default-theme", "-R", name], timeout=1800)
    elif which("update-alternatives") and which("update-initramfs"):
        target = f"{DEST['plymouth']}/{name}/{name}.plymouth"
        run(["update-alternatives", "--install", f"{DEST['plymouth']}/default.plymouth",
             "default.plymouth", target, "100"])
        run(["update-alternatives", "--set", "default.plymouth", target])
        run(["update-initramfs", "-u"], timeout=1800)
    else:
        raise HelperError("No tool to change the boot splash was found "
                          "(plymouth-set-default-theme or update-alternatives).")


def op_plymouth_apply(op: dict) -> dict:
    name = check_name(op.get("name"))
    if not os.path.isfile(P(f"{DEST['plymouth']}/{name}/{name}.plymouth")):
        raise HelperError(f"The boot splash “{name}” isn't installed.")
    path = os.path.join(state_dir(), "plymouth.json")
    state = read_json(path)
    if "previous" not in state:
        state["previous"] = plymouth_current()
    _plymouth_set(name)
    state["theme"] = name
    write_json(path, state)
    return {"plymouth_theme": name}


def op_plymouth_restore(op: dict) -> dict:
    path = os.path.join(P(STATE), "plymouth.json")
    previous = read_json(path).get("previous")
    if not previous or not NAME_RE.fullmatch(previous):
        raise HelperError("There's no earlier boot splash to go back to.")
    _plymouth_set(previous)
    os.unlink(path)
    return {"plymouth_theme": previous}


# --- GDM (login screen) ------------------------------------------------------


def _gdm_target() -> tuple[str, str]:
    """("alternatives", current file) on Debian/Ubuntu, else ("file", path)."""
    if os.path.lexists(P(GDM_ALTERNATIVE)) and which("update-alternatives"):
        return "alternatives", os.path.realpath(P(GDM_ALTERNATIVE))
    if os.path.isfile(P(GDM_RESOURCE)):
        return "file", P(GDM_RESOURCE)
    raise HelperError("Couldn't find GNOME Shell's theme resource "
                      f"({GDM_RESOURCE}).")


def _extract_resource(path: str, dest: str) -> list[str]:
    from gi.repository import Gio   # the system's PyGObject

    resource = Gio.Resource.load(path)
    names = []

    def walk(folder: str) -> None:
        try:
            children = resource.enumerate_children(folder, Gio.ResourceLookupFlags.NONE)
        except Exception:  # noqa: BLE001
            return
        for child in children:
            full = folder + child
            if child.endswith("/"):
                walk(full)
                continue
            rel = full[len(RESOURCE_PREFIX) + 1:]
            if not rel or ".." in rel.split("/"):
                continue
            data = resource.lookup_data(full, Gio.ResourceLookupFlags.NONE).get_data()
            os.makedirs(os.path.join(dest, os.path.dirname(rel)), exist_ok=True)
            with open(os.path.join(dest, rel), "wb") as fh:
                fh.write(data)
            names.append(rel)

    walk(RESOURCE_PREFIX + "/")
    return names


def _overlay_theme(theme_dir: str, dest: str, base_names: list[str]) -> None:
    """Copy a Shell theme's gnome-shell/ files over the original ones;
    its gnome-shell.css replaces every colour-scheme variant's CSS."""
    shell = os.path.join(theme_dir, "gnome-shell")
    real_shell = os.path.realpath(shell)
    css = os.path.join(shell, "gnome-shell.css")
    if not os.path.isfile(css):
        raise HelperError("That Shell theme has no gnome-shell/gnome-shell.css.")
    for dirpath, dirnames, filenames in os.walk(shell):
        for name in filenames:
            path = os.path.join(dirpath, name)
            real = os.path.realpath(path)
            if os.path.commonpath([real, real_shell]) != real_shell or not os.path.isfile(real):
                continue
            rel = os.path.relpath(path, shell)
            os.makedirs(os.path.join(dest, os.path.dirname(rel)), exist_ok=True)
            shutil.copyfile(real, os.path.join(dest, rel))
    variants = [n for n in base_names
                if re.fullmatch(r"gnome-shell(-[a-z]+)?\.css", n) and "high-contrast" not in n]
    for name in set(variants) | {"gnome-shell-dark.css", "gnome-shell-light.css"}:
        shutil.copyfile(css, os.path.join(dest, name))


def _compile_resource(folder: str, out: str) -> None:
    tool = which("glib-compile-resources")
    if not tool:
        raise HelperError("Building the login screen theme needs glib-compile-resources "
                          "(Fedora: glib2-devel, Debian/Ubuntu: libglib2.0-dev-bin).")
    files = []
    for dirpath, _dirs, filenames in os.walk(folder):
        for name in filenames:
            files.append(os.path.relpath(os.path.join(dirpath, name), folder))
    from xml.sax.saxutils import escape

    xml = ['<?xml version="1.0" encoding="UTF-8"?>', "<gresources>",
           f'  <gresource prefix="{RESOURCE_PREFIX}">']
    xml += [f"    <file>{escape(f)}</file>" for f in sorted(files)]
    xml += ["  </gresource>", "</gresources>"]
    manifest = os.path.join(folder, ".looky-gresource.xml")
    with open(manifest, "w", encoding="utf-8") as fh:
        fh.write("\n".join(xml) + "\n")
    run([tool, "--sourcedir", folder, "--target", out, manifest], timeout=300)


def op_gdm_apply(op: dict) -> dict:
    mode, current = _gdm_target()
    folder = state_dir("gdm")
    original = os.path.join(folder, "gnome-shell-theme.gresource.orig")
    state_path = os.path.join(folder, "state.json")
    state = read_json(state_path)
    # keep a copy of the real original; if a gnome-shell update replaced
    # our file since, that update is the new original
    ours = state.get("ours_sha")
    if not os.path.isfile(original) or (ours and sha256(current) != ours):
        shutil.copyfile(current, original)
        os.chmod(original, 0o644)

    with tempfile.TemporaryDirectory(prefix="looky-gdm-") as work:
        built = os.path.join(work, "out.gresource")
        if op.get("gresource"):
            src = check_source(op["gresource"], file=True)
            with open(src, "rb") as fh:
                head = fh.read(8)
            if head != b"GVariant" or os.path.getsize(src) > MAX_RESOURCE:
                raise HelperError("That file isn't a GNOME Shell theme resource.")
            shutil.copyfile(src, built)
            label = op.get("name") or os.path.basename(src)
        else:
            theme_dir = check_source(op.get("src"))
            label = check_name(op.get("name"))
            tree = os.path.join(work, "tree")
            os.makedirs(tree)
            names = _extract_resource(original, tree)
            _overlay_theme(theme_dir, tree, names)
            _compile_resource(tree, built)
        with open(built, "rb") as fh:
            data = fh.read()

    if mode == "alternatives":
        os.makedirs(os.path.dirname(P(GDM_OURS_ALT)), mode=0o755, exist_ok=True)
        write_file(P(GDM_OURS_ALT), data)
        run(["update-alternatives", "--install", GDM_ALTERNATIVE, "gdm-theme.gresource",
             GDM_OURS_ALT, "100"])
        run(["update-alternatives", "--set", "gdm-theme.gresource", GDM_OURS_ALT])
        installed = P(GDM_OURS_ALT)
    else:
        write_file(P(GDM_RESOURCE), data)
        installed = P(GDM_RESOURCE)
    state.update(theme=str(label)[:100], ours_sha=sha256(installed), mode=mode)
    write_json(state_path, state)
    return {"gdm_theme": state["theme"]}


def op_gdm_restore(op: dict) -> dict:
    folder = os.path.join(P(STATE), "gdm")
    state = read_json(os.path.join(folder, "state.json"))
    original = os.path.join(folder, "gnome-shell-theme.gresource.orig")
    if not state:
        raise HelperError("The login screen already uses its default theme.")
    if state.get("mode") == "alternatives":
        run(["update-alternatives", "--remove", "gdm-theme.gresource", GDM_OURS_ALT])
        if os.path.exists(P(GDM_OURS_ALT)):
            os.unlink(P(GDM_OURS_ALT))
    elif os.path.isfile(P(GDM_RESOURCE)) and sha256(P(GDM_RESOURCE)) == state.get("ours_sha"):
        with open(original, "rb") as fh:
            write_file(P(GDM_RESOURCE), fh.read())
    # (otherwise a gnome-shell update already put its own file back)
    shutil.rmtree(folder, ignore_errors=True)
    return {"gdm_restored": True}


OPS = {
    "install": op_install, "remove": op_remove,
    "grub-apply": op_grub_apply, "grub-restore": op_grub_restore,
    "plymouth-apply": op_plymouth_apply, "plymouth-restore": op_plymouth_restore,
    "gdm-apply": op_gdm_apply, "gdm-restore": op_gdm_restore,
}


def main(argv: list[str]) -> int:
    results: list[dict] = []
    try:
        if len(argv) != 2:
            raise HelperError("usage: root_helper.py PLAN.json")
        plan_path = argv[1]
        check_source(plan_path, file=True)
        if os.path.getsize(plan_path) > 1 << 20:
            raise HelperError("The plan is too large.")
        plan = read_json(plan_path)
        ops = plan.get("ops")
        if not isinstance(ops, list) or not ops or len(ops) > 200:
            raise HelperError("Nothing to do.")
        for op in ops:
            if not isinstance(op, dict) or op.get("op") not in OPS:
                raise HelperError(f"Unknown step: {op!r}"[:200])
            results.append(OPS[op["op"]](op))
    except (HelperError, OSError) as exc:
        print(json.dumps({"ok": False, "error": str(exc), "done": results}))
        return 1
    print(json.dumps({"ok": True, "done": results}))
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
