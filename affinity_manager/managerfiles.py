"""Manager Files: everything the manager keeps outside the prefixes, what
each thing is for, and what could go.

The shared store (Wine builds and pieces), the download cache, the kept
Affinity installers and the caches around them belong to no one prefix, so
no prefix's Clean shows them whole. This lists all of it, including what
must stay and why, so the space can be understood as well as reclaimed.

Nothing is decided here. Removal goes through maintenance.clean_shared,
which checks each item again (a Wine build still linked, a download still
being written) before it deletes anything.
"""

from __future__ import annotations

import os
import re
from collections.abc import Iterable
from dataclasses import dataclass
from pathlib import Path

from . import maintenance
from .setup import affinity_setup, store
from .setup.catalog import Catalog

WINE, PIECES, DOWNLOADS, INSTALLERS, OTHER = (
    "Wine builds", "Pieces", "Downloads", "Affinity installers", "Other caches")
GROUPS = (WINE, PIECES, DOWNLOADS, INSTALLERS, OTHER)

# Left under ~/.cache/AffinityOnLinux by the earlier installer; this manager
# reads none of them.
OLD_CACHES = ("webview2",)


@dataclass
class Entry:
    group: str
    title: str
    path: Path
    size: int
    status: str                  # what it is for, or who uses it
    kind: str | None = None      # maintenance kind when it can be removed
    kept_because: str = ""       # why it cannot be removed, when it cannot

    @property
    def removable(self) -> bool:
        return self.kind is not None


def cache_root() -> Path:
    return store.cache_dir().parent


def winetricks_cache() -> Path:
    """Where winetricks keeps what it downloads (its W_CACHE default)."""
    base = os.environ.get("XDG_CACHE_HOME", "").strip() or str(Path.home() / ".cache")
    return Path(base) / "winetricks"


def _partial_alive(path: Path) -> bool:
    """A .partial-<pid> file or folder whose writer is still running."""
    pid = path.name.rsplit(".partial-", 1)[-1]
    return pid.isdigit() and store._pid_alive(int(pid))


def _names(paths: Iterable[Path], names: dict[str, str]) -> str:
    return ", ".join(names.get(str(p), p.name) for p in paths)


def inventory(prefixes: Iterable[Path], catalog: Catalog | None, base: Path | None = None,
              names: dict[str, str] | None = None) -> list[Entry]:
    """Every file and folder the manager keeps outside the prefixes, grouped.
    names maps a prefix's path to the name the manager shows for it."""
    prefixes = list(prefixes)
    names = names or {}
    out: list[Entry] = []
    root = store.root(base)

    # ── Wine builds ──
    offered = {w.id: w for w in (catalog.wine if catalog else ())}
    wine_dir = root / "wine"
    if wine_dir.is_dir():
        for d in sorted(wine_dir.iterdir(), key=lambda p: p.name, reverse=True):
            if not d.is_dir():
                continue
            if ".partial-" in d.name:
                alive = _partial_alive(d)
                out.append(Entry(WINE, d.name, d, maintenance._du(d),
                                 "Being unpacked now" if alive else "An unpack that never finished",
                                 None if alive else "store-temp",
                                 "still being written" if alive else ""))
                continue
            build = offered.get(d.name)
            note = ("no longer offered" if build is None else "recommended" if build.recommended
                    else "offered for testing" if build.testing else "offered")
            users = store.users(d.name, prefixes, base)
            if users:
                out.append(Entry(WINE, f"Wine {d.name}", d, maintenance._du(d),
                                 f"Used by {_names(users, names)} ({note})", None,
                                 "a prefix uses it: Change Wine there first"))
            elif maintenance._running_from(d):
                out.append(Entry(WINE, f"Wine {d.name}", d, maintenance._du(d),
                                 f"Running now ({note})", None, "a program is running from it"))
            else:
                out.append(Entry(WINE, f"Wine {d.name}", d, maintenance._du(d),
                                 f"No prefix uses it ({note}); Change Wine downloads it again "
                                 "if it is wanted", "store-wine"))

    # ── pieces ──
    pins = {(a.within or k): a.id for k, a in (catalog.pieces.items() if catalog else ())}
    if root.is_dir():
        for kind_dir in sorted(root.iterdir()):
            if not kind_dir.is_dir() or kind_dir.name == "wine":
                continue
            for d in sorted(kind_dir.iterdir()):
                title = f"{kind_dir.name} {d.name}"
                if ".partial-" in d.name:
                    alive = _partial_alive(d)
                    out.append(Entry(PIECES, title, d, maintenance._du(d),
                                     "Being unpacked now" if alive else "An unpack that never finished",
                                     None if alive else "store-temp",
                                     "still being written" if alive else ""))
                elif not d.is_dir():
                    continue
                elif catalog is not None and pins.get(kind_dir.name) == d.name:
                    out.append(Entry(PIECES, title, d, maintenance._du(d),
                                     "Current: installs and updates copy it from here", None,
                                     "the manager installs this version"))
                elif catalog is not None:
                    out.append(Entry(PIECES, title, d, maintenance._du(d),
                                     "An older version the manager no longer installs; prefixes "
                                     "keep their own copies", "store-piece"))
                else:
                    out.append(Entry(PIECES, title, d, maintenance._du(d),
                                     "Not known: the catalog could not be read", None,
                                     "the catalog could not be read"))

    # ── downloads ──
    by_prefix = {}
    if catalog is not None:
        for art in (*catalog.wine, *catalog.pieces.values()):
            if not art.within:              # the launcher comes in the loader's download
                by_prefix.setdefault(art.sha256[:16], art)
    unpacked = maintenance._store_marker_shas(root)
    cache = store.cache_dir()
    if cache.is_dir():
        for f in cache.iterdir():
            if not f.is_file():
                continue
            m = re.fullmatch(r"([0-9a-f]{16})-(.+?)(\.partial-\d+)?", f.name)
            art = by_prefix.get(m.group(1)) if m else None
            # By what it is: Wine's revisions share one file name.
            title = (f"Wine {art.id}" if art is not None and art.kind == "wine"
                     else f"{art.kind} {art.version}" if art is not None
                     else m.group(2) if m else f.name)
            if ".partial-" in f.name:
                alive = _partial_alive(f)
                out.append(Entry(DOWNLOADS, title, f, maintenance._du(f),
                                 "Downloading now" if alive else "A download that never finished",
                                 None if alive else "download",
                                 "still being downloaded" if alive else ""))
            elif m and any(s.startswith(m.group(1)) for s in unpacked):
                out.append(Entry(DOWNLOADS, title, f, maintenance._du(f),
                                 "Already unpacked in the store", "download"))
            elif art is not None:
                out.append(Entry(DOWNLOADS, title, f, maintenance._du(f),
                                 "Not unpacked yet: the next install or update uses it, or "
                                 "downloads it again", "download"))
            else:
                out.append(Entry(DOWNLOADS, title, f, maintenance._du(f),
                                 "Not in the catalog any more", "download"))

    first = next((n for n, e in enumerate(out) if e.group == DOWNLOADS), len(out))
    out[first:] = sorted(out[first:], key=lambda e: e.title.lower())

    # ── Affinity installers ──
    for version, f in affinity_setup.kept():
        out.append(Entry(INSTALLERS, f"Affinity {version}", f, maintenance._du(f),
                         "Kept to install this version again, or go back to it, without "
                         "downloading it", "kept-installer"))
    leftover = affinity_setup.kept_dir() / ".current-download.exe"
    if leftover.is_file():
        out.append(Entry(INSTALLERS, "Affinity download", leftover, maintenance._du(leftover),
                         "An Affinity download that never finished", "download"))

    # ── other caches ──
    tricks = winetricks_cache()
    if tricks.is_dir():
        for d in sorted(tricks.iterdir()):
            if d.is_dir():
                out.append(Entry(OTHER, f"winetricks: {d.name}", d, maintenance._du(d),
                                 "winetricks' download cache, shared with any other use of "
                                 "winetricks; downloaded again when needed", "winetricks-cache"))
    for name in OLD_CACHES:
        d = cache_root() / name
        if d.is_dir():
            out.append(Entry(OTHER, f"{name} (earlier installer)", d, maintenance._du(d),
                             "Left by the earlier installer; this manager does not use it",
                             "old-cache"))
    code = cache_root() / "manager"
    if code.is_dir():
        out.append(Entry(OTHER, "Manager copies", code, maintenance._du(code),
                         "Copies of the manager its launcher downloaded; the launcher keeps the "
                         "newest few itself", None, "the launcher looks after these"))
    order = {g: n for n, g in enumerate(GROUPS)}
    out.sort(key=lambda e: order[e.group])      # stable: each group keeps its own order
    return out


def as_item(entry: Entry) -> maintenance.Item:
    if entry.kind is None:
        raise ValueError(f"{entry.title} cannot be removed: {entry.kept_because}")
    return maintenance.Item(entry.path, entry.kind, entry.size, entry.status)
