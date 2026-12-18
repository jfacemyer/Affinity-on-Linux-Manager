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
import time
from collections.abc import Iterable
from dataclasses import dataclass
from pathlib import Path

from . import maintenance
from .setup import affinity_setup, store, webview2
from .setup.catalog import Catalog
from .winename import titled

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
    when: str = ""               # "Downloaded today 11:26", "Unpacked Dec 7, 14:30"
    live: bool = False           # being written now: the window follows its size
    total: int = 0               # a download's full size, when known

    @property
    def removable(self) -> bool:
        return self.kind is not None


def cache_root() -> Path:
    return store.cache_dir().parent


def winetricks_cache() -> Path:
    """Where winetricks keeps what it downloads: W_CACHE when it is set (as
    winetricks itself reads it), else WINETRICKS_DIR's cache (the old
    installer honored it), else its default under XDG_CACHE_HOME."""
    w_cache = os.environ.get("W_CACHE", "").strip()
    if w_cache:
        return Path(w_cache).expanduser()
    tricks_dir = os.environ.get("WINETRICKS_DIR", "").strip()
    if tricks_dir:
        return Path(tricks_dir).expanduser() / "cache"
    base = os.environ.get("XDG_CACHE_HOME", "").strip() or str(Path.home() / ".cache")
    return Path(base) / "winetricks"


def _partial_alive(path: Path) -> bool:
    """A .partial-<pid> file or folder whose writer is still running."""
    pid = path.name.rsplit(".partial-", 1)[-1]
    return pid.isdigit() and store._pid_alive(int(pid))


def stamp(ts: float, now: float | None = None) -> str:
    """A date the way the window says it: "today 11:26", "yesterday 18:02",
    "Dec 7, 14:30", "Nov 2, 2025"."""
    now = time.time() if now is None else now
    t, n = time.localtime(ts), time.localtime(now)
    if t[:3] == n[:3]:
        return "today " + time.strftime("%H:%M", t)
    if t[:3] == time.localtime(now - 86400)[:3]:
        return "yesterday " + time.strftime("%H:%M", t)
    if t.tm_year == n.tm_year:
        return f"{time.strftime('%b', t)} {t.tm_mday}, {time.strftime('%H:%M', t)}"
    return f"{time.strftime('%b', t)} {t.tm_mday}, {t.tm_year}"


def _when(word: str, path: Path) -> str:
    try:
        return f"{word} {stamp(path.stat().st_mtime)}"
    except OSError:
        return ""


def _newest_inside(path: Path) -> float:
    newest = 0.0
    for root, _dirs, files in os.walk(path):
        for name in files:
            try:
                newest = max(newest, os.stat(os.path.join(root, name)).st_mtime)
            except OSError:
                continue
    return newest


def being_written(path: Path, proc_root: str = "/proc") -> bool:
    """Some process has the file open: a download still going."""
    try:
        target = os.path.realpath(path)
        pids = [e for e in os.listdir(proc_root) if e.isdigit()]
    except OSError:
        return False
    for pid in pids:
        fds = os.path.join(proc_root, pid, "fd")
        try:
            for fd in os.listdir(fds):
                try:
                    if os.readlink(os.path.join(fds, fd)) == target:
                        return True
                except OSError:
                    continue
        except OSError:
            continue
    return False


def progress_text(entry: Entry, size: int | None = None) -> str:
    """A download that is going: "Downloading now: 312 of 928 MB"."""
    size = entry.size if size is None else size
    if entry.total > 0:
        return f"Downloading now: {size >> 20} of {entry.total >> 20} MB"
    return f"Downloading now: {size >> 20} MB so far"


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
                                 "still being written" if alive else "",
                                 "" if alive else _when("Stopped", d)))
                continue
            build = offered.get(d.name)
            note = ("no longer offered" if build is None else "recommended" if build.recommended
                    else "offered for testing" if build.testing else "offered")
            users = store.users(d.name, prefixes, base)
            unpacked = _when("Unpacked", d)
            if users:
                out.append(Entry(WINE, titled(d.name), d, maintenance._du(d),
                                 f"Used by {_names(users, names)} ({note})", None,
                                 "a prefix uses it: Change Wine there first", unpacked))
            elif maintenance._running_from(d):
                out.append(Entry(WINE, titled(d.name), d, maintenance._du(d),
                                 f"Running now ({note})", None, "a program is running from it",
                                 unpacked))
            else:
                out.append(Entry(WINE, titled(d.name), d, maintenance._du(d),
                                 f"No prefix uses it ({note}); Change Wine downloads it again "
                                 "if it is wanted", "store-wine", when=unpacked))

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
                                     "still being written" if alive else "",
                                     "" if alive else _when("Stopped", d)))
                elif not d.is_dir():
                    continue
                elif catalog is not None and pins.get(kind_dir.name) == d.name:
                    out.append(Entry(PIECES, title, d, maintenance._du(d),
                                     "Current: installs and updates copy it from here", None,
                                     "the manager installs this version", _when("Unpacked", d)))
                elif kind_dir.name == webview2.STORE_KIND and webview2.users(d, prefixes):
                    # Used in place, like Wine: the prefixes' WebView2 policy names it.
                    out.append(Entry(PIECES, title, d, maintenance._du(d),
                                     f"Used by {_names(webview2.users(d, prefixes), names)} "
                                     "for Affinity's Help", None,
                                     "a prefix uses it: Update its WebView2 row first",
                                     _when("Unpacked", d)))
                elif catalog is not None:
                    out.append(Entry(PIECES, title, d, maintenance._du(d),
                                     "An older version the manager no longer installs; prefixes "
                                     "keep their own copies", "store-piece",
                                     when=_when("Unpacked", d)))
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
            title = (titled(art.id) if art is not None and art.kind == "wine"
                     else f"{art.kind} {art.version}" if art is not None
                     else m.group(2) if m else f.name)
            downloaded = _when("Downloaded", f)
            if ".partial-" in f.name:
                alive = _partial_alive(f)
                total = art.size if art is not None else 0
                e = Entry(DOWNLOADS, title, f, maintenance._du(f),
                          "Downloading now" if alive else "A download that never finished",
                          None if alive else "download",
                          "still being downloaded" if alive else "",
                          "" if alive else _when("Stopped", f), alive, total)
                if alive:
                    e.when = progress_text(e)
                out.append(e)
            elif m and any(s.startswith(m.group(1)) for s in unpacked):
                out.append(Entry(DOWNLOADS, title, f, maintenance._du(f),
                                 "Already unpacked in the store", "download", when=downloaded))
            elif art is not None:
                out.append(Entry(DOWNLOADS, title, f, maintenance._du(f),
                                 "Not unpacked yet: the next install or update uses it, or "
                                 "downloads it again", "download", when=downloaded))
            else:
                out.append(Entry(DOWNLOADS, title, f, maintenance._du(f),
                                 "Not in the catalog any more", "download", when=downloaded))

    first = next((n for n, e in enumerate(out) if e.group == DOWNLOADS), len(out))
    out[first:] = sorted(out[first:], key=lambda e: e.title.lower())

    # ── Affinity installers ──
    for version, f in affinity_setup.kept():
        if affinity_setup.in_use(f):
            out.append(Entry(INSTALLERS, f"Affinity {version}", f, maintenance._du(f),
                             "Affinity's setup is running from it", None,
                             "the running install uses it", _when("Downloaded", f)))
            continue
        out.append(Entry(INSTALLERS, f"Affinity {version}", f, maintenance._du(f),
                         "Kept to install this version again, or go back to it, without "
                         "downloading it", "kept-installer", when=_when("Downloaded", f)))
    # An install's background download of the current release: written as
    # .part, then renamed to .current-download.exe, where it waits for the
    # install's Affinity step, which keeps it under its version.
    current = affinity_setup.current_download()
    part = current.with_name(current.name + ".part")
    if part.is_file():
        if being_written(part):
            e = Entry(INSTALLERS, "Affinity, the current release", part, maintenance._du(part),
                      "Downloading now, in the background, for the install that is running",
                      None, "still being downloaded", live=True)
            e.when = progress_text(e)
            out.append(e)
        else:
            out.append(Entry(INSTALLERS, "Affinity download", part, maintenance._du(part),
                             "An Affinity download that never finished", "download",
                             when=_when("Stopped", part)))
    if current.is_file():
        if affinity_setup.in_use(current):
            out.append(Entry(INSTALLERS, "Affinity, the current release", current,
                             maintenance._du(current),
                             "Affinity's setup is running from it", None,
                             "the running install uses it", _when("Downloaded", current)))
        elif affinity_setup.waiting_for_its_step(current):
            out.append(Entry(INSTALLERS, "Affinity, the current release", current,
                             maintenance._du(current),
                             "Downloaded in the background for the install that is running; "
                             "its Affinity step uses it", None, "the running install uses it",
                             _when("Downloaded", current)))
        else:
            out.append(Entry(INSTALLERS, "Affinity download", current, maintenance._du(current),
                             "Downloaded by an install that did not get to its Affinity step; "
                             "a new install downloads the current release again", "download",
                             when=_when("Downloaded", current)))

    # ── other caches ──
    tricks = winetricks_cache()
    if tricks.is_dir():
        for d in sorted(tricks.iterdir()):
            if d.is_dir():
                newest = _newest_inside(d)
                out.append(Entry(OTHER, f"winetricks: {d.name}", d, maintenance._du(d),
                                 "winetricks' download cache, shared with any other use of "
                                 "winetricks; downloaded again when needed", "winetricks-cache",
                                 when=f"Downloaded {stamp(newest)}" if newest else ""))
    for name in OLD_CACHES:
        d = cache_root() / name
        if d.is_dir():
            newest = _newest_inside(d)
            out.append(Entry(OTHER, f"{name} (earlier installer)", d, maintenance._du(d),
                             "Left by the earlier installer; this manager does not use it",
                             "old-cache", when=f"Downloaded {stamp(newest)}" if newest else ""))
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
