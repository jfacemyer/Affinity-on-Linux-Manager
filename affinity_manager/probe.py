"""What is actually in a prefix, read from the filesystem.

None of this is stored in the registry. A prefix's Affinity version changes
when it is updated, its Wine changes when it is switched, and whether it is
running changes constantly -- a cached answer would be wrong more often than
right, and wrong in the direction that gets a second instance launched.
"""

from __future__ import annotations

import os
import re
import struct
from pathlib import Path

AFFINITY_SUBDIR = Path("drive_c/Program Files/Affinity/Affinity")
# Where AppImages up to 3.3.1 put it: one level up, with no Affinity/ inside.
FLAT_SUBDIR = Path("drive_c/Program Files/Affinity")


def affinity_dir(prefix) -> Path:
    """The folder Affinity.exe is in.

    AffinityOnLinux installs into Program Files/Affinity/Affinity, which is
    where Serif's installer puts it. The AppImages up to 3.3.1 shipped it one
    level up. The nested place is the answer unless only the flat one holds
    Affinity, so a prefix with neither still gets the usual path."""
    p = Path(prefix).expanduser()
    nested = p / AFFINITY_SUBDIR
    if not (nested / "Affinity.exe").is_file() and (p / FLAT_SUBDIR / "Affinity.exe").is_file():
        return p / FLAT_SUBDIR
    return nested


# A prefix made to run under one fixed Windows user name, whatever the login
# name of whoever runs it: AppImage installs. Wine names the profile after
# $USER and stores paths under C:\users\<name> in the registry (TEMP, the
# shell folders), so a prefix built under one name and run under another
# points at folders that do not exist: no temporary folder, so no printers.
WINDOWS_USER_FILE = ".windows-user"
_WINDOWS_USER_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$")


def windows_user(prefix) -> str | None:
    """The Windows user name this prefix runs under, when it has a fixed one."""
    try:
        name = (Path(prefix).expanduser() / WINDOWS_USER_FILE).read_text().strip()
    except (OSError, UnicodeDecodeError):
        return None
    return name if _WINDOWS_USER_RE.match(name) else None


def is_prefix(prefix) -> bool:
    """A Wine prefix, whether or not Affinity is in it yet."""
    p = Path(prefix).expanduser()
    return (p / "drive_c").is_dir() and (p / "dosdevices").is_dir()


def has_affinity(prefix) -> bool:
    return (affinity_dir(prefix) / "Affinity.exe").is_file()


def _pe_product_version(exe: Path) -> str | None:
    """Read the version out of a PE's VS_VERSIONINFO.

    Scanning for the UTF-16 'ProductVersion' key and taking the string after it
    is cruder than parsing the resource directory, and is enough here: these are
    Serif's own binaries and the key is present exactly once. Returns None
    rather than raising, because an unreadable version is a display detail and
    must not stop a prefix being listed."""
    try:
        blob = exe.read_bytes()
    except OSError:
        return None
    key = "ProductVersion".encode("utf-16-le")
    at = blob.find(key)
    if at < 0:
        return None
    tail = blob[at + len(key): at + len(key) + 128]
    text = tail.decode("utf-16-le", "ignore")
    match = re.search(r"\d+\.\d+\.\d+(\.\d+)?", text)
    return match.group(0) if match else None


def affinity_version(prefix) -> str | None:
    exe = affinity_dir(prefix) / "Affinity.exe"
    return _pe_product_version(exe) if exe.is_file() else None


# A prefix's link to the Wine it runs: the manager's name first, then the old
# installer's. wine_builds lists a link too (it is the only Wine a prefix on
# the shared store has); Clean and the build lists leave it out by name.
WINE_LINKS = ("Affinity-on-Linux-Wine", "ElementalWarriorWine")


def wine_link(prefix) -> Path | None:
    """The prefix's Wine link (or the old installer's real folder of that
    name), under whichever name it has; None if it has neither."""
    for name in WINE_LINKS:
        p = Path(prefix).expanduser() / name
        if p.is_symlink() or p.exists():
            return p
    return None


def wine_builds(prefix) -> list[str]:
    """Wine builds installed inside the prefix, newest-looking last.

    AffinityOnLinux unpacks Wine into the prefix itself, so this is a property
    of the prefix rather than of the system."""
    p = Path(prefix).expanduser()
    if not p.is_dir():
        return []
    names = [
        d.name
        for d in p.iterdir()
        if d.is_dir() and (d / "bin" / "wine").is_file()
    ]
    return sorted(names)


def build_rank(name: str):
    """Order Wine builds by version: the newest is max(builds, key=build_rank).

    Every place that has to pick one build without a link to go by uses this,
    so they cannot disagree (R42: one took the alphabetically last, another
    the first, and 11.9 sorts after 11.22-r4). A release outranks its release
    candidates, a higher -rN its lower ones; at the same version a plain name
    outranks one with something after it, which is a variant or a dated
    backup ("11.16.stock-2026-09-08" is the stock build, without the prefix's
    patches)."""
    m = re.search(r"(\d+(?:\.\d+)+)(?:-rc(\d+))?(?:-r(\d+))?", name)
    if not m:
        return ((), 0, 0, 0, 0, name)
    version = tuple(int(x) for x in m.group(1).split("."))
    rc, rev = m.group(2), m.group(3)
    plain = 1 if not name[m.end():].strip("-. ") else 0
    return (version, 0 if rc else 1, int(rc or 0), int(rev or 0), plain, name)


def newest_build(prefix) -> str | None:
    """The newest Wine build inside the prefix (not its links), by build_rank."""
    builds = [b for b in wine_builds(prefix) if b not in WINE_LINKS]
    return max(builds, key=build_rank) if builds else None


def wine_of_running(prefix) -> str | None:
    """The Wine a running Affinity is actually mapped against.

    Read out of /proc/<pid>/maps. This is the only answer that cannot be wrong:
    the launchers hardcode their Wine paths, so what is running need not be what
    any symlink or configuration says."""
    root = str(Path(prefix).expanduser())
    for pid in running_pids(prefix):
        try:
            maps = Path(f"/proc/{pid}/maps").read_text(errors="replace")
        except OSError:
            continue
        for line in maps.splitlines():
            at = line.find(root + "/")
            if at < 0 or "/lib/wine/" not in line:
                continue
            rest = line[at + len(root) + 1:]
            build = rest.split("/", 1)[0]
            if build:
                return build
    return None


def active_wine(prefix) -> str | None:
    """Which Wine this prefix is using.

    Asks the running process first. The ElementalWarriorWine symlink looks like
    the answer and demonstrably lies -- on the prefix this was written against
    it pointed at 11.12 while Affinity was running 11.16 -- so it is used only
    when nothing is running, and the newest build (by version) only when there
    is no symlink either."""
    p = Path(prefix).expanduser()
    running = wine_of_running(p)
    if running:
        return running
    link = wine_link(p) or p / WINE_LINKS[1]
    if link.is_symlink():
        try:
            target = os.readlink(link)
            # A symlink is a guess about a prefix that is not running, so say so
            # rather than presenting it as fact.
            return f"{Path(target).name} (link)"
        except OSError:
            pass
    return newest_build(p)


def running_pids(prefix) -> list[int]:
    """PIDs of the Affinity processes really running in this prefix.

    Asked of liveness, which tells Affinity apart from what a finished session
    left behind. This used to count any process whose command line mentioned
    AffinityHook -- so a launcher stranded by a session two weeks earlier, with
    no Affinity.exe and no wineserver, made the prefix "running" for ever,
    refusing every operation and telling the user to close an Affinity that was
    not open."""
    from . import liveness

    return liveness.scan(prefix).running_pids


def disk_usage(prefix) -> int:
    """Bytes on disk. Walked rather than shelled out to du, so it cannot be
    derailed by a prefix name that needs quoting."""
    total = 0
    for root, _dirs, files in os.walk(Path(prefix).expanduser(), onerror=lambda e: None):
        for name in files:
            try:
                st = os.lstat(os.path.join(root, name))
            except OSError:
                continue
            total += st.st_size
    return total


def last_used(prefix) -> float | None:
    """When Affinity last ran in this prefix, as a timestamp, or None if it
    never has. Affinity rewrites its Log.txt on every run (3.x and the 2.x
    apps alike), so its date is the run, not a setting somebody changed:
    user.reg also moves whenever the manager edits the registry."""
    users = Path(prefix).expanduser() / "drive_c" / "users"
    times = []
    for log in users.glob("*/AppData/Roaming/Affinity/*/*/Log.txt"):
        try:
            times.append(log.stat().st_mtime)
        except OSError:
            continue
    return max(times) if times else None


def human_size(num: int) -> str:
    step = 1024.0
    for unit in ("B", "K", "M", "G", "T"):
        if abs(num) < step or unit == "T":
            return f"{num:.0f}{unit}" if unit == "B" else f"{num:.1f}{unit}"
        num /= step
    return f"{num:.1f}T"


def describe(prefix) -> dict:
    """Everything the list view shows about one prefix, in one pass."""
    from . import appimage

    path = Path(prefix).expanduser()
    exists = path.is_dir()
    pids = running_pids(path) if exists else []
    inst = appimage.inspect(path) if exists else None
    linked = inst is not None and inst.kind == appimage.LINKED
    return {
        # A linked AppImage install has no Wine of its own: the AppImage
        # carries it. Said here, once, so nothing downstream calls it broken.
        "appimage": inst.kind if inst else None,
        "appimage_interrupted": appimage.interrupted(path) if inst else None,
        "path": str(path),
        "exists": exists,
        "is_prefix": is_prefix(path) if exists else False,
        "has_affinity": has_affinity(path) if exists else False,
        "affinity_version": affinity_version(path) if exists else None,
        "wine": (f"AppImage ({inst.wine})" if not inst.legacy else "AppImage")
        if linked else (active_wine(path) if exists else None),
        "wine_builds": wine_builds(path) if exists else [],
        "running": bool(pids),
        "pids": pids,
    }
