# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Brent Holden
"""Themes published on GitHub.

Many gnome-look.org entries only link to a GitHub project.  Looky never
clones a repository or runs anything from it: it offers the files of the
latest release (and the release's source archive), or the default
branch's archive when there are no releases.  Those go through the usual
download → safe extraction → scan pipeline, so packs with ready-made
theme folders install and ones that need a build script are refused.
"""

from __future__ import annotations

import http.client
import json
import re
import urllib.error
import urllib.parse
import urllib.request

from .core import ARCHIVE_EXTENSIONS, USER_AGENT, InstallError, RemoteFile

API = "https://api.github.com/repos/"
_MAX_JSON = 4 << 20
_NAME = r"[A-Za-z0-9_.-]{1,100}"
# not projects: github.com/<these>/…
_RESERVED = {"about", "apps", "collections", "contact", "explore", "features",
             "issues", "login", "marketplace", "notifications", "orgs", "pricing",
             "pulls", "search", "settings", "site", "sponsors", "topics", "users"}


def parse_repo(url: str) -> str | None:
    """"owner/repo" for a link into a GitHub project, else None."""
    try:
        parts = urllib.parse.urlsplit(url.strip())
    except ValueError:
        return None
    if parts.scheme not in ("http", "https"):
        return None
    if (parts.hostname or "").lower() not in ("github.com", "www.github.com"):
        return None
    segments = [s for s in parts.path.split("/") if s]
    if len(segments) < 2:
        return None
    owner, repo = segments[0], re.sub(r"\.git$", "", segments[1])
    if owner.lower() in _RESERVED or not re.fullmatch(_NAME, owner) \
            or not re.fullmatch(_NAME, repo) or repo in (".", ".."):
        return None
    return f"{owner}/{repo}"


def _get_json(url: str):
    req = urllib.request.Request(url, headers={
        "User-Agent": USER_AGENT,
        "Accept": "application/vnd.github+json",
    })
    try:
        with urllib.request.urlopen(req, timeout=30) as resp:
            body = resp.read(_MAX_JSON + 1)
    except urllib.error.HTTPError as exc:
        if exc.code == 404:
            return None
        if exc.code in (403, 429):
            raise InstallError("GitHub is limiting requests right now — try again "
                               "in a while.") from exc
        raise InstallError(f"GitHub error: HTTP {exc.code}") from exc
    except urllib.error.URLError as exc:
        raise InstallError(f"Couldn't reach GitHub: {exc.reason}") from exc
    except (OSError, http.client.HTTPException) as exc:
        raise InstallError(f"Couldn't reach GitHub: {exc or type(exc).__name__}") from exc
    if len(body) > _MAX_JSON:
        raise InstallError("GitHub sent an unexpectedly large reply.")
    try:
        return json.loads(body)
    except ValueError as exc:
        raise InstallError("GitHub returned an unreadable response.") from exc


def _https_github(url) -> bool:
    if not isinstance(url, str):
        return False
    parts = urllib.parse.urlsplit(url)
    host = (parts.hostname or "").lower()
    return parts.scheme == "https" and (host in ("github.com", "api.github.com",
                                                 "codeload.github.com"))


def release_files(release: dict, repo: str) -> list[RemoteFile]:
    """Archive assets of a release, then its source archive."""
    files = []
    for asset in release.get("assets") or []:
        if not isinstance(asset, dict):
            continue
        name, url = asset.get("name"), asset.get("browser_download_url")
        if (isinstance(name, str) and name.lower().endswith(ARCHIVE_EXTENSIONS)
                and _https_github(url)):
            size = asset.get("size")
            files.append(RemoteFile(name=name, url=url,
                                    size_bytes=size if isinstance(size, int) else None))
    tag = release.get("tag_name")
    if isinstance(tag, str) and re.fullmatch(r"[A-Za-z0-9_.+-]{1,100}", tag):
        files.append(RemoteFile(
            name=f"{repo.split('/')[1]}-{tag} (source).tar.gz",
            url=f"https://codeload.github.com/{repo}/tar.gz/refs/tags/{tag}",
            size_bytes=None))
    return files


def github_files(repo: str) -> list[RemoteFile]:
    """What can be downloaded from a GitHub project, best first."""
    if parse_repo(f"https://github.com/{repo}") != repo:
        raise InstallError("That isn't a GitHub project.")
    release = _get_json(API + repo + "/releases/latest")
    if isinstance(release, dict):
        files = release_files(release, repo)
        if files:
            return files
    info = _get_json(API + repo)
    if not isinstance(info, dict):
        raise InstallError(f"GitHub has no project “{repo}” (or it's private).")
    branch = info.get("default_branch")
    if not isinstance(branch, str) or not re.fullmatch(r"[A-Za-z0-9_./+-]{1,100}", branch) \
            or ".." in branch:
        branch = "HEAD"
    ref = branch if branch == "HEAD" else f"refs/heads/{branch}"
    return [RemoteFile(
        name=f"{repo.split('/')[1]} ({branch}).tar.gz",
        url=f"https://codeload.github.com/{repo}/tar.gz/{ref}",
        size_bytes=None)]
