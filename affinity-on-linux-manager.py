#!/usr/bin/env python3
"""Run the Affinity on Linux Manager straight from its repository.

    curl -fsSL https://github.com/jfacemyer/Affinity-on-Linux-Manager/raw/main/affinity-on-linux-manager.py | python3

The manager is a package, so it cannot be piped into python3 itself. This file
is the single-file part: it downloads the latest release as a tarball, unpacks
it into a cache, and starts the manager from there. Run this way it always
starts the latest release.

Nothing is installed by this file. What it leaves:

    ~/.cache/AffinityOnLinux/manager/releases/<tag>/
        one per release, the newest few kept
    ~/.local/share/AffinityOnLinux/manager/affinity-on-linux-manager.py
        a copy of this file, for the menu entry and for updating

Deleting either is safe; the next run downloads again.

    affinity-on-linux-manager.py --cached
        start the newest release already downloaded, without touching the
        network. The manager's menu entry uses this; the manager then checks
        for a newer release itself and asks before updating.

Offline, it starts the newest copy it already has and says so.

AFFINITY_MANAGER_REPO overrides the repository. AFFINITY_MANAGER_BRANCH runs a
branch instead of a release -- that is how a commit is tried from a staging
branch before it is released:

    curl -fsSL <repo>/raw/<branch>/affinity-on-linux-manager.py | \
        AFFINITY_MANAGER_REPO=<repo> AFFINITY_MANAGER_BRANCH=<branch> python3
"""

from __future__ import annotations

import hashlib
import io
import json
import os
import re
import shutil
import sys
import tarfile
import time
import urllib.request
from pathlib import Path

# The public home: a fork of the upstream installer that carries this work.
REPO = "https://github.com/jfacemyer/Affinity-on-Linux-Manager"

ENTRY = Path("AffinityLinuxManager.py")
LAUNCHER = Path("affinity-on-linux-manager.py")
KEEP = 3                    # copies kept, plus any still running
MIN_PYTHON = (3, 10)


class Refused(RuntimeError):
    """Something is wrong enough that starting anything would be a mistake."""


def say(message: str) -> None:
    print(f"[affinity-manager] {message}", file=sys.stderr, flush=True)


# ── where things go ──────────────────────────────────────────────────────────


def repo() -> str:
    return os.environ.get("AFFINITY_MANAGER_REPO", "").strip().rstrip("/") or REPO


def branch() -> str | None:
    """A branch to run instead of the latest release, or None."""
    return os.environ.get("AFFINITY_MANAGER_BRANCH", "").strip() or None


def raw_url(repo_url: str, for_branch: str, path: str) -> str:
    """A file on a branch, as the hosting service spells it.

    GitHub serves <repo>/raw/<branch>/<path> (a redirect to
    raw.githubusercontent.com); Forgejo and Gitea want
    <repo>/raw/branch/<branch>/<path>."""
    if repo_url.startswith("https://github.com/"):
        return f"{repo_url}/raw/{for_branch}/{path}"
    return f"{repo_url}/raw/branch/{for_branch}/{path}"


def cache_root(for_branch: str | None) -> Path:
    """~/.cache, because everything here can be downloaded again. Releases
    share one folder; each branch has its own."""
    base = os.environ.get("XDG_CACHE_HOME", "").strip()
    root = Path(base).expanduser() if base else Path.home() / ".cache"
    if for_branch is None:
        return root / "AffinityOnLinux" / "manager" / "releases"
    slug = re.sub(r"[^A-Za-z0-9._-]+", "-", for_branch).strip("-") or "branch"
    return root / "AffinityOnLinux" / "manager" / "branches" / slug


def data_root() -> Path:
    """~/.local/share: what must survive the cache being cleared."""
    base = os.environ.get("XDG_DATA_HOME", "").strip()
    root = Path(base).expanduser() if base else Path.home() / ".local" / "share"
    return root / "AffinityOnLinux" / "manager"


def tarball_url(repo_url: str, ref: str) -> str:
    return f"{repo_url}/archive/{ref}.tar.gz"


def latest_release_url(repo_url: str) -> str:
    """The API call that names the latest release, as the service spells it."""
    if repo_url.startswith("https://github.com/"):
        owner_name = repo_url.removeprefix("https://github.com/")
        return f"https://api.github.com/repos/{owner_name}/releases/latest"
    scheme, _, rest = repo_url.partition("://")
    host, _, owner_name = rest.partition("/")
    return f"{scheme}://{host}/api/v1/repos/{owner_name}/releases/latest"


TAG = re.compile(r"v?(\d+)\.(\d+)\.(\d+)")


def version_of(tag: str) -> tuple[int, int, int] | None:
    """(1, 3, 0) for "v1.3.0"; None for anything that is not a release tag."""
    m = TAG.fullmatch(tag.strip())
    return (int(m[1]), int(m[2]), int(m[3])) if m else None


def latest_release(repo_url: str, timeout: float = 30) -> str:
    """The tag of the latest release. Raises OSError when it cannot be found,
    which the caller treats like being offline."""
    request = urllib.request.Request(latest_release_url(repo_url),
                                     headers={"Accept": "application/json"})
    with urllib.request.urlopen(request, timeout=timeout) as response:
        tag = str(json.load(response).get("tag_name", ""))
    if version_of(tag) is None:
        raise OSError(f"the latest release is tagged {tag!r}, not a version")
    return tag


# ── getting the branch ───────────────────────────────────────────────────────


def download(url: str) -> bytes:
    with urllib.request.urlopen(url, timeout=60) as response:
        return response.read()


def commit_of(data: bytes) -> str:
    """The commit the tarball was made from.

    Forgejo writes it into the archive's pax header, the way git archive does.
    Falls back to a hash of the contents, which still names one exact tree --
    it just cannot be looked up in the repository."""
    try:
        with tarfile.open(fileobj=io.BytesIO(data)) as tf:
            comment = tf.pax_headers.get("comment", "")
    except tarfile.TarError as exc:
        raise Refused(f"what was downloaded is not a tarball: {exc}") from exc
    if re.fullmatch(r"[0-9a-f]{40}", comment or ""):
        return comment
    return "sha256-" + hashlib.sha256(data).hexdigest()


def _strip_top(member: tarfile.TarInfo) -> str | None:
    parts = Path(member.name).parts
    return str(Path(*parts[1:])) if len(parts) > 1 else None


def extract(data: bytes, dest: Path) -> None:
    """Unpack into dest, which must not exist, atomically.

    Built under a temporary name and renamed into place, so a copy that was
    interrupted -- a dropped connection, a full disk -- can never be the one
    the next run decides to start.

    Members are checked rather than trusted: nothing absolute, nothing with
    "..", no links or devices. The repository holds none of those, so any one
    of them means the tarball is not what it claims to be."""
    staging = dest.with_name(f"{dest.name}.partial-{os.getpid()}")
    if staging.exists():
        shutil.rmtree(staging)
    staging.mkdir(parents=True)
    try:
        with tarfile.open(fileobj=io.BytesIO(data)) as tf:
            for member in tf.getmembers():
                # Checked on the RAW name. Stripping the top directory first
                # turns "/etc/passwd" into a harmless-looking "etc/passwd",
                # which would land inside the cache -- safe, but it would also
                # accept a tarball that is plainly not the repository.
                raw = member.name
                if (raw.startswith("/") or ".." in Path(raw).parts
                        or not (member.isfile() or member.isdir())):
                    raise Refused(f"refusing a suspicious entry in the tarball: "
                                  f"{member.name}")
                inner = _strip_top(member)
                if inner is None:
                    continue
                if Path(inner).is_absolute():
                    raise Refused(f"refusing a suspicious entry in the tarball: "
                                  f"{member.name}")
                member.name = inner
                if hasattr(tarfile, "data_filter"):
                    tf.extract(member, staging, filter="data")
                else:                                   # Python < 3.10.12
                    tf.extract(member, staging)
        if not (staging / ENTRY).is_file():
            raise Refused(f"what was downloaded has no {ENTRY}; is it "
                          "the Affinity on Linux Manager?")
        staging.rename(dest)
    except BaseException:
        shutil.rmtree(staging, ignore_errors=True)
        raise


# ── the cache ────────────────────────────────────────────────────────────────


def copies(root: Path) -> list[Path]:
    """Finished copies, newest first. Partial ones are never offered.

    Releases are ordered by version, so the newest release wins even if an
    older one was unpacked later; branch copies by when they were fetched."""
    try:
        found = [p for p in root.iterdir()
                 if p.is_dir() and ".partial-" not in p.name
                 and (p / ENTRY).is_file()]
    except OSError:
        return []
    return sorted(found, key=lambda p: (version_of(p.name) or (-1, -1, -1),
                                        p.stat().st_mtime), reverse=True)


def in_use(path: Path) -> bool:
    """Is a manager running out of this copy right now?

    A copy is never pruned from under a running manager: it loads the
    installer's icons and its hosted Setup page from its own directory as it
    goes, long after it started."""
    needle = str(path).encode()
    for entry in Path("/proc").iterdir():
        if not entry.name.isdigit():
            continue
        try:
            if needle in (entry / "cmdline").read_bytes():
                return True
        except OSError:
            continue
    return False


def prune(root: Path, keep: int = KEEP, current: Path | None = None) -> list[Path]:
    removed = []
    for path in copies(root)[keep:]:
        if path == current or in_use(path):
            continue
        shutil.rmtree(path, ignore_errors=True)
        removed.append(path)
    # And partial ones left by a run that was killed -- but only old ones,
    # since another run may be unpacking right now.
    try:
        for path in root.iterdir():
            if ".partial-" in path.name and time.time() - path.stat().st_mtime > 3600:
                shutil.rmtree(path, ignore_errors=True)
    except OSError:
        pass
    return removed


# ── before starting anything ─────────────────────────────────────────────────


PYQT_HINT = """\
The manager needs PyQt6, and it is not installed. Install it with your
distribution's package manager, then run this again:

  Arch, Manjaro, CachyOS, EndeavourOS:   sudo pacman -S python-pyqt6
  Fedora, Nobara:                        sudo dnf install python3-pyqt6
  Debian, Ubuntu, Mint, Pop!_OS:         sudo apt install python3-pyqt6
  openSUSE:                              sudo zypper install python3-PyQt6

(The installer offers to do this for you; this does not, because it should
not be running a package manager on your behalf.)"""


def check_environment() -> None:
    if sys.version_info < MIN_PYTHON:
        raise Refused(f"Python {'.'.join(map(str, MIN_PYTHON))} or newer is "
                      f"needed; this is {sys.version.split()[0]}.")
    try:
        import PyQt6.QtWidgets  # noqa: F401
    except ImportError:
        raise Refused(PYQT_HINT) from None


def _newest_or_refuse(root: Path, why: str) -> Path:
    existing = copies(root)
    if not existing:
        raise Refused(f"{why}\nThere is no earlier copy to fall back to.")
    when = time.strftime("%Y-%m-%d %H:%M",
                         time.localtime(existing[0].stat().st_mtime))
    say(f"{why}; starting the copy from {when} ({existing[0].name})")
    return existing[0]


def obtain_release(root: Path, repo_url: str) -> Path:
    """The latest release: already here, freshly downloaded, or -- offline --
    the newest one already here."""
    try:
        tag = latest_release(repo_url)
    except OSError as exc:
        return _newest_or_refuse(root, f"could not ask for the latest release ({exc})")
    dest = root / tag
    if (dest / ENTRY).is_file():
        os.utime(dest)
        say(f"up to date at {tag}")
        return dest
    url = tarball_url(repo_url, tag)
    try:
        data = download(url)
    except OSError as exc:
        return _newest_or_refuse(root, f"could not download {url} ({exc})")
    root.mkdir(parents=True, exist_ok=True)
    extract(data, dest)
    say(f"fetched release {tag}")
    return dest


def obtain_branch(root: Path, repo_url: str, name: str) -> Path:
    """A branch's head: freshly downloaded, or the newest copy already here."""
    url = tarball_url(repo_url, name)
    try:
        data = download(url)
    except OSError as exc:
        return _newest_or_refuse(root, f"could not download {url} ({exc})")
    commit = commit_of(data)
    dest = root / commit[:12]
    if (dest / ENTRY).is_file():
        os.utime(dest)              # newest again, for the next offline run
        say(f"up to date at {commit[:12]}")
        return dest
    root.mkdir(parents=True, exist_ok=True)
    extract(data, dest)
    say(f"fetched {name} at {commit[:12]}")
    return dest


def keep_launcher(copy: Path) -> Path | None:
    """Keep this release's launcher where the menu entry and the manager's
    "Update and restart" can always find it, even after the cache is
    cleared. Written atomically; a failure only costs the menu entry."""
    source = copy / LAUNCHER
    if not source.is_file():
        return None
    target = data_root() / LAUNCHER.name
    try:
        target.parent.mkdir(parents=True, exist_ok=True)
        partial = target.with_name(f"{target.name}.partial-{os.getpid()}")
        shutil.copyfile(source, partial)
        partial.replace(target)
    except OSError as exc:
        say(f"could not keep a copy of the launcher ({exc})")
        return None
    return target


def from_url() -> bool:
    """True when this file was piped into python3, not run from a file."""
    here = globals().get("__file__")
    return not here or not Path(here).is_file()


def main(argv=None, run=None) -> int:
    argv = list(sys.argv[1:] if argv is None else argv)
    cached = "--cached" in argv
    argv = [a for a in argv if a != "--cached"]
    name = branch()
    try:
        check_environment()
        root = cache_root(name)
        if cached and copies(root):
            copy = copies(root)[0]
        elif name is None:
            copy = obtain_release(root, repo())
        else:
            copy = obtain_branch(root, repo(), name)
        prune(root, current=copy)
    except Refused as exc:
        say(str(exc))
        return 1
    launcher = keep_launcher(copy) if name is None else None
    entry = copy / ENTRY
    command = [sys.executable, str(entry), *argv]
    # A tarball is not a git checkout, so the manager cannot ask git which
    # build it is. Tell it, so the status line can say what is running, and
    # so the update check knows what "newer" means.
    if name is None:
        os.environ["AFFINITY_MANAGER_SOURCE"] = f"release {copy.name}"
        os.environ["AFFINITY_MANAGER_RELEASE"] = copy.name
    else:
        os.environ["AFFINITY_MANAGER_SOURCE"] = f"{name} @ {copy.name}"
        os.environ.pop("AFFINITY_MANAGER_RELEASE", None)
    # The manager's own source, for its update check. Under a new name: the
    # installer reads AFFINITY_MANAGER_REPO/_BRANCH for ITS files, and the
    # manager sets those to the installer's repository.
    os.environ["AFFINITY_MANAGER_SELF_REPO"] = repo()
    os.environ.pop("AFFINITY_MANAGER_REPO", None)
    os.environ.pop("AFFINITY_MANAGER_BRANCH", None)
    if launcher is not None:
        os.environ["AFFINITY_MANAGER_LAUNCHER"] = str(launcher)
    # Started by pasting the curl line, rather than from the kept copy (the
    # menu entry, or "Update and restart"): the manager offers a menu entry
    # then, every time there is none, since that is how someone who said no
    # once and keeps pasting the line shows he wants one after all.
    if from_url():
        os.environ["AFFINITY_MANAGER_FROM_URL"] = "1"
    else:
        os.environ.pop("AFFINITY_MANAGER_FROM_URL", None)
    # exec, not a child process: the manager then IS this process, so closing
    # it ends everything and its single-instance check sees one manager.
    (run or os.execv)(sys.executable, command)
    return 0


if __name__ == "__main__":
    sys.exit(main())
