"""The newest AppImage: where it is published, whether it is newer than the
one an install came from, and downloading it.

Where to look comes from the AppImage itself. An AppImage carries its update
information in an ELF section, .upd_info (the AppImage specification's
"gh-releases-zsync|owner|repo|tag|file pattern.zsync"), which is what
AppImageUpdate reads too. An image without it, or a missing image, falls
back to where the Affinity AppImages are published.

A download is checked against the SHA-256 the release publishes (GitHub's
asset digest, or the .sha256 file beside the AppImage) and refused without
one. It never replaces a file: the AppImage in use is kept.
"""

from __future__ import annotations

import fnmatch
import hashlib
import json
import os
import struct
import urllib.request
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

from .appimage import AppImageError, version_key

USER_AGENT = "AffinityOnLinuxManager"
TIMEOUT = 20


@dataclass(frozen=True)
class Source:
    owner: str
    repo: str
    tag: str            # "latest", or a release tag
    pattern: str        # the AppImage's file name, with * where the version goes

    @property
    def page(self) -> str:
        return f"https://github.com/{self.owner}/{self.repo}/releases"


# Our own AppImages (Joshua, 2026-12-11): what Install from AppImage
# downloads, and where an image without update information looks.
DEFAULT = Source("jfacemyer", "Affinity-on-Linux-AppImage", "latest",
                 "Affinity-on-Linux-*-x86_64.AppImage")


@dataclass(frozen=True)
class Release:
    version: str        # the release tag, e.g. 3.3.3-7
    name: str           # the AppImage's file name
    url: str
    size: int
    sha256: str


# ── where it comes from ──────────────────────────────────────────────────────

def update_info(path: Path) -> str | None:
    """The AppImage's .upd_info section, or None (not a 64-bit ELF, no
    section, or empty)."""
    try:
        with open(path, "rb") as f:
            head = f.read(64)
            if head[:4] != b"\x7fELF" or head[4] != 2 or head[5] != 1:     # ELF64, little-endian
                return None
            shoff, = struct.unpack_from("<Q", head, 0x28)
            shentsize, shnum, shstrndx = struct.unpack_from("<HHH", head, 0x3A)
            if not shoff or shentsize < 64 or not 0 < shnum < 4096 or shstrndx >= shnum:
                return None
            f.seek(shoff)
            table = f.read(shentsize * shnum)
            sections = []
            for n in range(shnum):
                name, _type, _flags, _addr, offset, size = struct.unpack_from(
                    "<IIQQQQ", table, n * shentsize)
                sections.append((name, offset, size))
            _, str_off, str_size = sections[shstrndx]
            f.seek(str_off)
            names = f.read(min(str_size, 1 << 16))
            for name, offset, size in sections:
                end = names.find(b"\0", name)
                if names[name:end] == b".upd_info" and 0 < size <= 4096:
                    f.seek(offset)
                    text = f.read(size).split(b"\0", 1)[0].decode("utf-8", "replace").strip()
                    return text or None
    except (OSError, struct.error, IndexError):
        return None
    return None


def parse(info: str | None) -> Source | None:
    """gh-releases-zsync|owner|repo|tag|pattern.zsync -> Source."""
    parts = (info or "").split("|")
    if len(parts) != 5 or parts[0] != "gh-releases-zsync" or not all(parts[1:]):
        return None
    pattern = parts[4].removesuffix(".zsync")
    return Source(parts[1], parts[2], parts[3], pattern)


def source_of(image: Path | None) -> Source:
    """Where updates to this AppImage are published."""
    if image is not None:
        found = parse(update_info(image))
        if found is not None:
            return found
    return DEFAULT


# ── the newest release ───────────────────────────────────────────────────────

def _get(url: str) -> bytes:
    request = urllib.request.Request(url, headers={"User-Agent": USER_AGENT,
                                                   "Accept": "application/vnd.github+json"})
    with urllib.request.urlopen(request, timeout=TIMEOUT) as response:
        return response.read()


def newest(source: Source, get: Callable[[str], bytes] = _get) -> Release:
    """The release the source names, with its AppImage. Raises AppImageError."""
    api = f"https://api.github.com/repos/{source.owner}/{source.repo}/releases/"
    api += "latest" if source.tag == "latest" else f"tags/{source.tag}"
    try:
        data = json.loads(get(api))
    except (OSError, ValueError) as exc:
        raise AppImageError(f"Could not ask {source.page} for the newest AppImage: {exc}") from exc
    assets = data.get("assets") if isinstance(data, dict) else None
    if not isinstance(assets, list):
        raise AppImageError(f"{source.page} gave an answer this does not understand.")
    image = next((a for a in assets if isinstance(a, dict)
                  and fnmatch.fnmatchcase(str(a.get("name", "")), source.pattern)), None)
    if image is None:
        raise AppImageError(f"The newest release at {source.page} has no AppImage "
                            f"named like {source.pattern}.")
    name = str(image["name"])
    sha = ""
    digest = image.get("digest")
    if isinstance(digest, str) and digest.startswith("sha256:"):
        sha = digest[len("sha256:"):]
    else:
        side = next((a for a in assets if isinstance(a, dict) and a.get("name") == name + ".sha256"), None)
        if side is not None:
            try:
                sha = get(str(side["browser_download_url"])).decode("ascii", "replace").split()[0]
            except (OSError, IndexError, KeyError):
                sha = ""
    if len(sha) != 64 or any(c not in "0123456789abcdef" for c in sha.lower()):
        raise AppImageError(f"{name} has no published SHA-256, so it cannot be checked "
                            "and is not downloaded.")
    return Release(str(data.get("tag_name") or name), name, str(image["browser_download_url"]),
                   int(image.get("size") or 0), sha.lower())


def is_newer(release: Release, have: str) -> bool:
    return version_key(release.version) > version_key(have)


# ── downloading ──────────────────────────────────────────────────────────────

def _sha256(path: Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        while chunk := f.read(1 << 20):
            h.update(chunk)
    return h.hexdigest()


def _fetch(url: str, dest: Path, progress: Callable[[int, int], None] | None, total: int) -> str:
    """Write url to dest; returns its SHA-256."""
    h = hashlib.sha256()
    request = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
    with urllib.request.urlopen(request, timeout=TIMEOUT) as response, open(dest, "wb") as out:
        total = int(response.headers.get("Content-Length") or total or 0)
        done = 0
        while chunk := response.read(1 << 20):
            out.write(chunk)
            h.update(chunk)
            done += len(chunk)
            if progress is not None:
                progress(done, total)
    return h.hexdigest()


def download(release: Release, folder: Path, progress: Callable[[int, int], None] | None = None,
             fetch=_fetch) -> Path:
    """The release's AppImage in folder, verified and executable. A file of
    that name already there is used if it is the same, and never replaced."""
    folder = Path(folder)
    folder.mkdir(parents=True, exist_ok=True)
    target = folder / release.name
    if target.exists():
        if target.is_file() and _sha256(target) == release.sha256:
            target.chmod(target.stat().st_mode | 0o111)
            return target
        raise AppImageError(f"{target} is already there and is a different file; it was left "
                            "as it is. Move it, or download into another folder.")
    partial = folder / f".{release.name}.partial-{os.getpid()}"
    try:
        got = fetch(release.url, partial, progress, release.size)
        if got != release.sha256:
            raise AppImageError(f"The download of {release.name} does not match its published "
                                f"SHA-256 ({got[:12]}…, expected {release.sha256[:12]}…); it was "
                                "deleted.")
        partial.chmod(0o755)
        partial.rename(target)
    except OSError as exc:
        raise AppImageError(f"Could not download {release.name}: {exc}") from exc
    finally:
        partial.unlink(missing_ok=True)
    return target


def default_folder(image: Path | None) -> Path:
    """Beside the AppImage in use, where its owner keeps them; else ~/Applications."""
    if image is not None and image.parent.is_dir():
        return image.parent
    return Path.home() / "Applications"
