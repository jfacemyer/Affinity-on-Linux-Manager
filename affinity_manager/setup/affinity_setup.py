"""Installing Affinity itself (decision 9).

Serif's setup window first: it is what Serif ships and supports, and the
user clicks Install in it. Only when it ends without Affinity.exe in place
(it crashes on some Wine builds before installing anything) is the MSI
package inside the same file installed with msiexec, and only after asking,
because a user who closed the window or chose another folder gets the same
result.

downloads.affinity.studio serves the current release under one name, with
no versioned URL and no published hash, so the installer cannot be pinned
like the catalog's pieces. Installers are kept after a successful install,
named by the Affinity version they installed, so a later install in any
prefix need not fetch nearly 1 GB again, and an older Affinity can be installed
on purpose. A kept installer counts as the current release when its size,
its first 64 KiB and its last 256 KiB match what the server holds (two small
ranged requests; the end of the file is its signature, which differs
between any two builds).
"""

from __future__ import annotations

import contextlib
import os
import re
import shutil
import subprocess
import tempfile
import urllib.request
from collections.abc import Callable
from pathlib import Path
from typing import cast

from .. import hosttools, probe
from . import raisewindow, store, winerun
from .engine import Context, InstallError, download_note

DOWNLOAD_URL = "https://downloads.affinity.studio/Affinity%20x64.exe"
KNOWN_ISSUES_URL = ("https://github.com/ryzendew/Linux-Affinity-Installer/blob/main/docs/"
                    "Known-issues.md#affinity-installer-setupuiexe-crashes")
HEAD, TAIL = 64 * 1024, 256 * 1024
SETUP_TIMEOUT = 3600        # the window waits for the user
USER_AGENT = "AffinityOnLinuxManager"

Ranged = Callable[[str, int, int], tuple[bytes, int]]


def kept_dir() -> Path:
    base = os.environ.get("XDG_CACHE_HOME", "").strip() or str(Path.home() / ".cache")
    return Path(base) / "AffinityOnLinux" / "installers"


def _version_key(v: str) -> tuple[int, ...]:
    return tuple(int(n) for n in v.split("."))


def kept_version(path: Path) -> str | None:
    """The Affinity version a kept installer is named by, or None for any
    other file."""
    p = Path(path)
    if p.parent != kept_dir() or not p.name.startswith("Affinity-x64-") or p.suffix != ".exe":
        return None
    version = p.stem[len("Affinity-x64-"):]
    return version if re.fullmatch(r"\d+(?:\.\d+){1,3}", version) else None


def kept() -> list[tuple[str, Path]]:
    """[(Affinity version, installer)], newest first."""
    out = []
    try:
        for f in kept_dir().glob("Affinity-x64-*.exe"):
            version = f.stem[len("Affinity-x64-"):]
            if re.fullmatch(r"\d+(?:\.\d+){1,3}", version):
                out.append((version, f))
    except OSError:
        return []
    return sorted(out, key=lambda x: _version_key(x[0]), reverse=True)


def _ranged(url: str, start: int, end: int) -> tuple[bytes, int]:
    req = urllib.request.Request(url, headers={"Range": f"bytes={start}-{end}",
                                               "User-Agent": USER_AGENT})
    with urllib.request.urlopen(req, timeout=20) as r:
        if r.status != 206:
            raise ValueError(f"no ranged answer ({r.status})")
        total = int(r.headers.get("Content-Range", "").rsplit("/", 1)[-1])
        return r.read(end - start + 1), total


def kept_current(url: str = DOWNLOAD_URL, ranged: Ranged = _ranged,
                 candidates: list[tuple[str, Path]] | None = None) -> tuple[str, Path] | None:
    """The kept installer that is the file url serves now, or None. Anything
    uncertain answers None, and the download goes ahead."""
    try:
        candidates = kept() if candidates is None else candidates
        if not candidates:
            return None
        head, total = ranged(url, 0, HEAD - 1)
        if total <= HEAD + TAIL:
            return None
        tail = None
        for version, path in candidates:
            if path.stat().st_size != total:
                continue
            with open(path, "rb") as f:
                if f.read(HEAD) != head:
                    continue
                if tail is None:
                    tail, _ = ranged(url, total - TAIL, total - 1)
                f.seek(total - TAIL)
                if f.read(TAIL) == tail:
                    return version, path
    except (OSError, ValueError):       # urllib's errors are OSErrors
        return None
    return None


# What to do when the download fails (R31): the old installer gave the
# address and pointed at installing from a file of one's own.
DOWNLOAD_HELP = ("You can download it yourself from {url} and install from that file: in "
                 "New prefix, under Options, choose Affinity: An installer file of your own.")


def download(url: str, dest: Path, progress: Callable[[int, int], None] | None = None) -> Path:
    """Fetch into dest through a .part file; a PE file or an error, which
    says how to get the installer by hand."""
    try:
        return _download(url, dest, progress)
    except InstallError as exc:
        raise InstallError(f"{exc} " + DOWNLOAD_HELP.format(url=url)) from exc


def _download(url: str, dest: Path, progress: Callable[[int, int], None] | None = None) -> Path:
    part = dest.with_name(dest.name + ".part")
    part.parent.mkdir(parents=True, exist_ok=True)
    req = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
    try:
        with urllib.request.urlopen(req, timeout=60) as r, open(part, "wb") as out:
            total = int(r.headers.get("Content-Length") or 0)
            got = 0
            while chunk := r.read(1 << 20):
                out.write(chunk)
                got += len(chunk)
                if progress:
                    progress(got, total)
        if total and got != total:
            raise InstallError(f"The Affinity download stopped at {got} of {total} bytes.")
        with open(part, "rb") as f:
            if f.read(2) != b"MZ":
                raise InstallError("What downloads.affinity.studio sent is not a Windows program.")
        part.replace(dest)
        return dest
    except OSError as exc:
        raise InstallError(f"Could not download Affinity: {exc}") from exc
    finally:
        part.unlink(missing_ok=True)


def choose_installer(ctx: Context) -> tuple[Path, bool]:
    """(installer, downloaded). The user's own file or kept version when the
    detailed install named one; otherwise the current release, from the kept
    installers when one is it."""
    own = ctx.options.get("affinity_installer")
    if isinstance(own, (str, Path)):
        path = Path(own).expanduser()
        if not path.is_file():
            raise InstallError(f"The installer {path} is not there.")
        return path, False
    match = kept_current()
    if match:
        ctx.log(f"Using the kept installer for Affinity {match[0]}")
        return match[1], False
    dest = current_download()
    try:
        with store.claimed(str(dest), download_note(ctx, "Affinity")) as report:
            # Marked taken under the claim, so a prefetch that gets the claim
            # next does not download the file again while Serif's setup runs
            # from it (R85).
            _in_use.add(str(dest))
            if _prefetched.pop(str(dest), False) and dest.is_file():
                ctx.log("Using Affinity's installer, downloaded in the background")
                return dest, True
            ctx.log("Downloading Affinity (nearly 1 GB)")
            try:
                return download(DOWNLOAD_URL, dest, report), True
            except BaseException:
                _in_use.discard(str(dest))
                raise
    finally:
        ctx.note("")


# The installer prefetch fetched in this process, until a step takes it. A
# .current-download.exe from any other time is downloaded again: it may be
# an older release.
_prefetched: dict[str, bool] = {}


# Installers a step of this process has taken, until it is done with them
# (kept under their version, or deleted): Manager Files must not offer them.
_in_use: set[str] = set()


def in_use(path: Path) -> bool:
    """A running install or update is using this installer file."""
    return str(path) in _in_use


@contextlib.contextmanager
def _using(path: Path):
    _in_use.add(str(path))
    try:
        yield
    finally:
        _in_use.discard(str(path))


def current_download() -> Path:
    return kept_dir() / ".current-download.exe"


def waiting_for_its_step(dest: Path) -> bool:
    """dest was downloaded in the background by this manager, for an install
    whose Affinity step has not taken it yet."""
    return bool(_prefetched.get(str(dest))) and dest.is_file()


def prefetch_installer(ctx: Context, progress) -> bool:
    """Download Affinity's installer ahead of its step, unless the install
    names its own or a kept one is the current release. True if fetched."""
    if isinstance(ctx.options.get("affinity_installer"), (str, Path)) or kept_current():
        return False
    dest = current_download()
    with store.claimed(str(dest), progress) as report:
        if _prefetched.get(str(dest)) and dest.is_file():
            return False
        if in_use(dest):
            return False                # a step has it, or is fetching it (R85)
        download(DOWNLOAD_URL, dest, report)
        _prefetched[str(dest)] = True
    return True


def keep(installer: Path, version: str | None) -> None:
    """Keep a downloaded installer under its Affinity version."""
    if not version:
        installer.unlink(missing_ok=True)
        return
    target = kept_dir() / f"Affinity-x64-{version}.exe"
    if target.exists():
        installer.unlink(missing_ok=True)
    else:
        installer.replace(target)


def _which(ctx: Context) -> Callable[[str], str | None]:
    which = ctx.options.get("which")
    if callable(which):
        return cast("Callable[[str], str | None]", which)
    return shutil.which


def windows_path(path: Path) -> str:
    """Z: is the host's root in every Wine prefix."""
    return "Z:" + str(Path(path).resolve()).replace("/", "\\")


MSI_QUESTION = (
    "Affinity's setup ended, but Affinity.exe is not in C:\\Program Files\\Affinity\\Affinity. "
    "The setup window crashes on some Wine builds before it installs anything.\n\n"
    "The setup file holds the MSI package that window installs, and the manager can install "
    "it into the usual folder. It needs about 700 MB of temporary space in the prefix.\n\n"
    "Install Affinity this way? If you closed the setup yourself or chose another folder, "
    "choose No.")


def install_from_msi(ctx: Context, installer: Path) -> None:
    hosttools.require((hosttools.SEVEN_ZIP,), InstallError)
    for stale in ctx.prefix.glob(".affinity-msi-*"):
        shutil.rmtree(stale, ignore_errors=True)
    # In the prefix: /tmp may be RAM, and the MSI is about 640 MB.
    with tempfile.TemporaryDirectory(prefix=".affinity-msi-", dir=ctx.prefix) as tmp:
        ctx.log("Taking the MSI package out of the setup file")
        # 7z exits 1 on warnings: the files it produced decide.
        subprocess.run(["7z", "x", "-t#", "-y", f"-o{tmp}", str(installer)],
                       capture_output=True, check=False)
        msis = sorted(Path(tmp).glob("*.msi"), key=lambda p: p.stat().st_size, reverse=True)
        if not msis:
            raise InstallError(f"7z found no MSI package in {installer.name}. "
                               "Check the free disk space.")
        log = ctx.prefix / "affinity-msi.log"
        ctx.log(f"Installing {msis[0].name} with msiexec (log: affinity-msi.log)")
        # The setup window passes REBOOT=ReallySuppress too; the desktop
        # shortcut is the manager's to make, not the MSI's.
        winerun.wine_program(ctx, "msiexec", "/i", windows_path(msis[0]),
                             "REBOOT=ReallySuppress", "INSTALL_DESKTOP_SHORTCUT_PROPERTY=#0",
                             "/l*v", windows_path(log), allow_failure=True, timeout=SETUP_TIMEOUT,
                             watch=False)
    if not probe.has_affinity(ctx.prefix):
        raise InstallError(f"msiexec did not install Affinity; see affinity-msi.log in the "
                           f"prefix folder, and {KNOWN_ISSUES_URL}")


def install(ctx: Context) -> None:
    installer, downloaded = choose_installer(ctx)
    with _using(installer):
        _install_with(ctx, installer, downloaded)


def _install_with(ctx: Context, installer: Path, downloaded: bool) -> None:
    ctx.log("Affinity's setup window is open: click Install, then Close when it says it is done")
    ctx.note("Affinity's setup window is open: click Install in it, then Close when it "
             "says it is done.")
    try:
        with raisewindow.while_setup_runs(ctx.prefix, ctx.log, _which(ctx)):
            winerun.wine_program(ctx, str(installer), allow_failure=True, timeout=SETUP_TIMEOUT,
                                 watch=False)
    finally:
        ctx.note("")
    if not probe.has_affinity(ctx.prefix):
        if not ctx.ask("Install Affinity from its MSI package?", MSI_QUESTION):
            if downloaded:
                installer.unlink(missing_ok=True)
            raise InstallError("Affinity was not installed: the setup ended without it, and "
                               f"the MSI package was not installed. See {KNOWN_ISSUES_URL}")
        install_from_msi(ctx, installer)
    version = probe.affinity_version(ctx.prefix)
    if not version:
        raise InstallError("Affinity.exe is there, but its version cannot be read: the install "
                           f"did not finish properly. See {winerun.LOG_NAME} in the prefix folder.")
    # Decision 9: Affinity.exe at the expected version. A kept installer is
    # named by the version it installs.
    expected = kept_version(installer)
    if expected and version != expected:
        raise InstallError(f"The installer for Affinity {expected} left Affinity {version} in "
                           "the prefix.")
    if downloaded:
        keep(installer, version)
    ctx.log(f"Affinity {version} installed")


UPDATE_MSI_QUESTION = (
    "Affinity's setup ended, but Affinity is still {old}. The setup window crashes on some "
    "Wine builds before it changes anything.\n\n"
    "The setup file holds the MSI package that window installs, and the manager can install "
    "it over the Affinity that is there. It needs about 700 MB of temporary space in the "
    "prefix.\n\nUpdate Affinity this way? If you closed the setup yourself, choose No.")


def update(ctx: Context) -> tuple[str | None, str | None]:
    """Serif's setup over the Affinity that is there (decision 16): the same
    window as an install, the MSI package only when it ends with the version
    unchanged and he says so. (old version, new version)."""
    old = probe.affinity_version(ctx.prefix)
    installer, downloaded = choose_installer(ctx)
    with _using(installer):
        return _update_with(ctx, installer, downloaded, old)


def _update_with(ctx: Context, installer: Path, downloaded: bool,
                 old: str | None) -> tuple[str | None, str | None]:
    ctx.log("Affinity's setup window is open: click Update (or Install), then Close when it "
            "says it is done")
    ctx.note("Affinity's setup window is open: click Update (or Install) in it, then Close "
             "when it says it is done.")
    try:
        with raisewindow.while_setup_runs(ctx.prefix, ctx.log, _which(ctx)):
            winerun.wine_program(ctx, str(installer), allow_failure=True, timeout=SETUP_TIMEOUT,
                                 watch=False)
    finally:
        ctx.note("")
    new = probe.affinity_version(ctx.prefix)
    if new == old and ctx.ask("Update Affinity from its MSI package?",
                              UPDATE_MSI_QUESTION.format(old=old or "the version it was")):
        install_from_msi(ctx, installer)
        new = probe.affinity_version(ctx.prefix)
    if downloaded:
        keep(installer, new if new != old else None)
    return old, new
