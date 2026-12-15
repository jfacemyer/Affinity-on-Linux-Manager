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

AFFINITY_MANAGER_TEST_CATALOG names a file of Wine builds to offer besides the
published ones, so a build can be tried before it is published (see
affinity_manager/setup/catalog.py).
"""

from __future__ import annotations

import hashlib
import http.client
import io
import json
import os
import re
import shutil
import subprocess
import sys
import tarfile
import time
import urllib.request
import zipfile
import zlib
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


# The tag the release API last named, kept in the releases folder. The
# highest version here is not always the one to start: a release can be
# withdrawn, and latest is then an older one again (R40).
LATEST = "latest-release"


def remember_latest(root: Path, tag: str) -> None:
    try:
        root.mkdir(parents=True, exist_ok=True)
        (root / LATEST).write_text(tag + "\n", encoding="utf-8")
    except OSError:
        pass                        # only costs the choice of the copy offline


def preferred(root: Path) -> list[Path]:
    """copies(root), with the release the API last named first when it is here."""
    found = copies(root)
    try:
        tag = (root / LATEST).read_text(encoding="utf-8").strip()
    except OSError:
        return found
    named = [p for p in found if p.name == tag]
    return named + [p for p in found if p.name != tag]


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


# ── PyQt6 ────────────────────────────────────────────────────────────────────
#
# The manager is a Qt application, and PyQt6 is the one thing it needs that
# Python does not come with. Where it is missing the launcher offers, in
# order of preference:
#
#   1. the distribution's own package -- updated with the rest of the system.
#      The exact sudo command is shown before anything runs, and the package
#      manager asks its own questions in the terminal.
#   2. PyQt6's official wheels from PyPI, unpacked into the manager's own
#      folder -- no password, nothing outside ~/.local/share, removed by
#      deleting that folder. The versions and their SHA-256 are pinned here,
#      so what is unpacked is exactly what was tested.
#
# Choosing the wheels is remembered: after a Python upgrade (PyQt6-sip is
# built per Python version) they are fetched again without asking, which
# matters for the menu entry, where there is no terminal to ask in.

PYQT_VERSION = "6.12.1"
PYQT_WHEELS = {
    # (PyPI project, version): {python tag or "*": (file name, sha256)}
    ("PyQt6", PYQT_VERSION): {"*": (
        "pyqt6-6.12.1-cp310-abi3-manylinux_2_34_x86_64.whl",
        "b432aa5ffbdaf90a0b909fd47cb1aa908808ae20928561beed0db9fe2ac6347e")},
    ("PyQt6-Qt6", PYQT_VERSION): {"*": (
        "pyqt6_qt6-6.12.1-py3-none-manylinux_2_34_x86_64.whl",
        "33208952342131e0477a461e31c654b679fa71b2b32af96422587ed0ea3e47ca")},
    ("PyQt6-sip", "13.13.1"): {
        "cp310": ("pyqt6_sip-13.13.1-cp310-cp310-manylinux1_x86_64.manylinux_2_5_x86_64.whl",
                  "a8a6758e3c49da9106887d6ce53231aa8434736985a3aa4db15927b713bc8f50"),
        "cp311": ("pyqt6_sip-13.13.1-cp311-cp311-manylinux1_x86_64.manylinux_2_5_x86_64.whl",
                  "19262605e2a3bc62284f118efdc0cd2db891bfbdb4d5c98b497df4efd2eac80b"),
        "cp312": ("pyqt6_sip-13.13.1-cp312-cp312-manylinux1_x86_64.manylinux_2_5_x86_64.whl",
                  "5417e01a4b3079d60dc9401739c1a851ec7a2267b67b5cc57424a202b6f75044"),
        "cp313": ("pyqt6_sip-13.13.1-cp313-cp313-manylinux1_x86_64.manylinux_2_5_x86_64.whl",
                  "50b6d3a20076457ac1675a235721947b6fd9493017d36b6ef42397a8f38da0f6"),
        "cp314": ("pyqt6_sip-13.13.1-cp314-cp314-manylinux1_x86_64.manylinux_2_5_x86_64.whl",
                  "c3bbc6d119c581d3f90a5c3cfc97025e6ae2ccc5bfc87a2fa68fe3d72ec2e631"),
        "cp315": ("pyqt6_sip-13.13.1-cp315-cp315-manylinux1_x86_64.manylinux_2_5_x86_64.whl",
                  "6478e99eb2a096160987bf4e789fe81e70cf80eeb672a0fae7fedfafe33860f7"),
    },
}
WHEELS_GLIBC = (2, 34)          # manylinux_2_34: the oldest glibc they run on
WHEELS_MB = 92                  # what the three downloads come to
WHEELS_DISK_MB = 275            # and what they take unpacked

# os-release ID / ID_LIKE -> the package and the command that installs it
PACKAGES = [
    (("arch",), ["sudo", "pacman", "-S", "--needed", "python-pyqt6"]),
    (("fedora", "rhel"), ["sudo", "dnf", "install", "python3-pyqt6"]),
    (("debian", "ubuntu"), ["sudo", "apt", "install", "python3-pyqt6"]),
    (("opensuse", "suse"), ["sudo", "zypper", "install", "python3-PyQt6"]),
]
# Read-only systems: the package manager is not the way to add software.
IMMUTABLE_IDS = {"steamos", "bazzite", "aurora", "bluefin", "silverblue", "kinoite"}

PYQT_HINT = """\
The manager needs PyQt6, and it is not installed. Install it with your
distribution's package manager, then run this again:

  Arch, Manjaro, CachyOS, EndeavourOS:   sudo pacman -S python-pyqt6
  Fedora, Nobara:                        sudo dnf install python3-pyqt6
  Debian, Ubuntu, Mint, Pop!_OS:         sudo apt install python3-pyqt6
  openSUSE:                              sudo zypper install python3-PyQt6

Or run the curl command in a terminal, and it will offer to set PyQt6 up for
the manager alone, without a password."""


def pyqt_dir() -> Path:
    return data_root() / "pyqt6"


def chose_wheels_marker() -> Path:
    return data_root() / "pyqt6-chosen"


def qt_importable(extra: Path | None = None) -> bool:
    """Can this Python import PyQt6's widgets, with `extra` on its path?
    Asked of a child process, so a failed or half-done import here cannot
    leave this one in a strange state."""
    env = dict(os.environ)
    if extra is not None:
        env["PYTHONPATH"] = os.pathsep.join(
            p for p in (str(extra), env.get("PYTHONPATH", "")) if p)
    try:
        done = subprocess.run([sys.executable, "-c", "import PyQt6.QtWidgets"],
                              env=env, capture_output=True, timeout=60, check=False)
    except (OSError, subprocess.TimeoutExpired):
        return False
    return done.returncode == 0


def os_release(path: Path = Path("/etc/os-release")) -> dict[str, str]:
    out = {}
    try:
        lines = path.read_text(encoding="utf-8").splitlines()
    except OSError:
        return out
    for line in lines:
        key, sep, value = line.partition("=")
        if sep:
            out[key.strip()] = value.strip().strip('"').strip("'")
    return out


def package_command(release: dict[str, str], ostree: bool | None = None) -> list[str] | None:
    """The command that installs PyQt6 from the distribution, or None where
    there is none to offer (unknown distribution, or a read-only one)."""
    ostree = Path("/run/ostree-booted").exists() if ostree is None else ostree
    ids = [release.get("ID", "")] + release.get("ID_LIKE", "").split()
    ids = [i.lower() for i in ids if i]
    if ostree or any(i in IMMUTABLE_IDS for i in ids):
        return None
    for family, command in PACKAGES:
        if any(i in family for i in ids):
            return command
    return None


def glibc() -> tuple[int, ...] | None:
    try:
        text = os.confstr("CS_GNU_LIBC_VERSION") or ""
    except (ValueError, OSError):
        return None
    m = re.fullmatch(r"glibc (\d+)\.(\d+).*", text)
    return (int(m[1]), int(m[2])) if m else None


def wheels_possible() -> str | None:
    """None when the pinned wheels can run here, or why they cannot."""
    import platform
    if platform.machine() != "x86_64":
        return f"PyQt6's wheels are only pinned here for x86_64, and this is {platform.machine()}."
    found = glibc()
    if found is None or found < WHEELS_GLIBC:
        need = ".".join(map(str, WHEELS_GLIBC))
        return f"PyQt6's wheels need glibc {need} or newer."
    if python_tag() not in PYQT_WHEELS[("PyQt6-sip", "13.13.1")]:
        return (f"PyQt6's wheels are not pinned for Python {python_tag()} yet; "
                "a newer release of the manager will have them.")
    return None


def python_tag() -> str:
    return f"cp{sys.version_info[0]}{sys.version_info[1]}"


def wheel_list() -> list[tuple[str, str, str, str]]:
    """(project, version, file name, sha256) for this Python."""
    out = []
    for (project, version), files in PYQT_WHEELS.items():
        name, sha = files.get("*") or files[python_tag()]
        out.append((project, version, name, sha))
    return out


def wheel_url(project: str, version: str, file_name: str) -> str:
    """Where PyPI keeps the file. Asked of PyPI's JSON API, since the file
    URLs carry a content hash and cannot be built from the name."""
    with urllib.request.urlopen(f"https://pypi.org/pypi/{project}/{version}/json",
                                timeout=30) as response:
        data = json.load(response)
    for entry in data.get("urls", []):
        if entry.get("filename") == file_name:
            return entry["url"]
    raise Refused(f"PyPI no longer lists {file_name}.")


def install_wheels(target: Path, fetch=None, locate=wheel_url) -> None:
    """Download the pinned wheels, check each against its pinned SHA-256,
    and unpack them into `target`, replacing what was there only once all of
    them are in hand."""
    fetch = fetch or download
    partial = target.with_name(f"{target.name}.partial-{os.getpid()}")
    shutil.rmtree(partial, ignore_errors=True)
    partial.mkdir(parents=True)
    try:
        for project, version, name, sha in wheel_list():
            say(f"downloading {name}")
            try:
                data = fetch(locate(project, version, name))
            except OSError as exc:
                raise Refused(f"could not download {name}: {exc}") from exc
            if hashlib.sha256(data).hexdigest() != sha:
                raise Refused(f"{name} is not the file that was tested "
                              "(its SHA-256 differs), so it was not used.")
            with zipfile.ZipFile(io.BytesIO(data)) as wheel:
                for member in wheel.namelist():
                    dest = (partial / member).resolve()
                    if not dest.is_relative_to(partial.resolve()):
                        raise Refused(f"{name} has a file outside its folder: {member}")
                wheel.extractall(partial)
        shutil.rmtree(target, ignore_errors=True)
        partial.replace(target)
    finally:
        shutil.rmtree(partial, ignore_errors=True)


class Terminal:
    """The user's terminal, opened directly. Read and write separately: a
    terminal is not seekable, and Python refuses "r+" on it in text mode."""

    def __init__(self, path: str = "/dev/tty"):
        self._in = open(path, encoding="utf-8")   # noqa: SIM115 - closed in close()
        try:
            self._out = open(path, "w", encoding="utf-8")   # noqa: SIM115
        except OSError:
            self._in.close()
            raise

    def write(self, text: str) -> None:
        self._out.write(text)

    def flush(self) -> None:
        self._out.flush()

    def readline(self) -> str:
        self._out.flush()
        return self._in.readline()

    def close(self) -> None:
        self._out.close()
        self._in.close()

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        self.close()
        return False


def _tty() -> Terminal | None:
    try:
        return Terminal()
    except OSError:
        return None


def ask_pyqt(command: list[str] | None, wheels_why_not: str | None, tty) -> str:
    """'package', 'wheels' or 'quit'. stdin is the script itself when it was
    piped from curl, so the question goes to the terminal directly."""
    options = []
    if command:
        text = ("Install your distribution's package (recommended):\n"
                f"       {' '.join(command)}\n"
                "       sudo will ask for your password.")
        options.append(("package", text))
    if wheels_why_not is None:
        where = str(pyqt_dir()).replace(str(Path.home()), "~", 1)
        text = (f"Download PyQt6 for the manager only, no password:\n"
                f"       about {WHEELS_MB} MB, {WHEELS_DISK_MB} MB once unpacked, into {where}")
        options.append(("wheels", text))
    options.append(("quit", "Quit"))
    tty.write("\nThe manager needs PyQt6, and it is not installed.\n\n")
    for n, (_, text) in enumerate(options, 1):
        tty.write(f"  {n}) {text}\n")
    if wheels_why_not:
        tty.write(f"\n  ({wheels_why_not})\n")
    tty.write("\nChoose [1]: ")
    tty.flush()
    answer = tty.readline().strip() or "1"
    try:
        return options[int(answer) - 1][0]
    except (ValueError, IndexError):
        return "quit"


def ensure_pyqt(tty_open=_tty, ask=ask_pyqt) -> Path | None:
    """Make PyQt6 importable. Returns the folder to put on PYTHONPATH, or
    None when the system's own PyQt6 is used."""
    if qt_importable():
        return None
    mine = pyqt_dir()
    if mine.is_dir() and qt_importable(mine):
        return mine
    why_not = wheels_possible()
    if chose_wheels_marker().exists() and why_not is None:
        say("PyQt6 for this Python is missing; fetching it again, as chosen before")
        install_wheels(mine)
        if qt_importable(mine):
            return mine
    tty = tty_open()
    if tty is None:
        raise Refused(PYQT_HINT)
    with tty:
        command = package_command(os_release())
        choice = ask(command, why_not, tty)
    if choice == "package" and command:
        with open("/dev/tty", encoding="utf-8") as terminal:
            subprocess.run(command, stdin=terminal, check=False)
        if qt_importable():
            return None
        raise Refused(
            "PyQt6 still cannot be imported. If the package was installed, this "
            f"Python ({sys.executable}) may not be the system's; run the curl "
            "command with /usr/bin/python3, or choose the download instead.")
    if choice == "wheels" and why_not is None:
        install_wheels(mine)
        if not qt_importable(mine):
            raise Refused(
                "PyQt6 was downloaded but does not load. Qt needs a few system "
                "libraries (libxkbcommon, libEGL, fontconfig, and libxcb-cursor0 "
                "under X11); installing your distribution's python3-pyqt6 brings "
                "them all.")
        chose_wheels_marker().parent.mkdir(parents=True, exist_ok=True)
        chose_wheels_marker().write_text(f"PyQt6 {PYQT_VERSION}\n", encoding="utf-8")
        return mine
    raise Refused("PyQt6 is needed. Nothing was installed.")


def check_environment() -> None:
    if sys.version_info < MIN_PYTHON:
        raise Refused(f"Python {'.'.join(map(str, MIN_PYTHON))} or newer is "
                      f"needed; this is {sys.version.split()[0]}.")


# What the manager is told when this run could not get the newest copy and
# started an older one, so it can say so and offer to try again (R39).
FETCH_FAILED = "AFFINITY_MANAGER_FETCH_FAILED"

# A download can fail in more ways than OSError: the connection closed half
# way (http.client.IncompleteRead), a captive portal answering the API with a
# web page (json.JSONDecodeError, a ValueError), a truncated or damaged
# tarball (tarfile.TarError, EOFError, zlib.error). Each meant a traceback
# instead of the copy already here.
FETCH_ERRORS = (OSError, ValueError, http.client.HTTPException,
                tarfile.TarError, EOFError, zlib.error)


def _newest_or_refuse(root: Path, why: str) -> Path:
    existing = preferred(root)
    if not existing:
        raise Refused(f"{why}\nThere is no earlier copy to fall back to.")
    when = time.strftime("%Y-%m-%d %H:%M",
                         time.localtime(existing[0].stat().st_mtime))
    say(f"{why}; starting the copy from {when} ({existing[0].name})")
    os.environ[FETCH_FAILED] = f"{why}; this is the copy from {when} ({existing[0].name})"
    return existing[0]


def _unpack_or_fall_back(root: Path, data: bytes, dest: Path, url: str) -> Path | None:
    """Unpack a download into dest; the newest copy already here (or a
    refusal) when it is damaged. None when it was unpacked."""
    root.mkdir(parents=True, exist_ok=True)
    try:
        extract(data, dest)
    except (Refused, tarfile.TarError, EOFError, zlib.error) as exc:
        return _newest_or_refuse(root, f"what was downloaded from {url} is damaged ({exc})")
    return None


def obtain_release(root: Path, repo_url: str) -> Path:
    """The latest release: already here, freshly downloaded, or -- offline --
    the newest one already here."""
    try:
        tag = latest_release(repo_url)
    except FETCH_ERRORS as exc:
        return _newest_or_refuse(root, f"could not ask for the latest release ({exc})")
    remember_latest(root, tag)
    dest = root / tag
    if (dest / ENTRY).is_file():
        os.utime(dest)
        say(f"up to date at {tag}")
        return dest
    url = tarball_url(repo_url, tag)
    try:
        data = download(url)
    except FETCH_ERRORS as exc:
        return _newest_or_refuse(root, f"could not download {url} ({exc})")
    fallback = _unpack_or_fall_back(root, data, dest, url)
    if fallback is not None:
        return fallback
    say(f"fetched release {tag}")
    return dest


def obtain_branch(root: Path, repo_url: str, name: str) -> Path:
    """A branch's head: freshly downloaded, or the newest copy already here."""
    url = tarball_url(repo_url, name)
    try:
        data = download(url)
    except FETCH_ERRORS as exc:
        return _newest_or_refuse(root, f"could not download {url} ({exc})")
    try:
        commit = commit_of(data)
    except Refused as exc:
        return _newest_or_refuse(root, str(exc))
    dest = root / commit[:12]
    if (dest / ENTRY).is_file():
        os.utime(dest)              # newest again, for the next offline run
        say(f"up to date at {commit[:12]}")
        return dest
    fallback = _unpack_or_fall_back(root, data, dest, url)
    if fallback is not None:
        return fallback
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
    os.environ.pop(FETCH_FAILED, None)       # said again below if it still applies
    try:
        check_environment()
        qt_path = ensure_pyqt()
        root = cache_root(name)
        if cached and copies(root):
            copy = preferred(root)[0]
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
    # The manager's own source, for its update check, under a name of its own.
    # The originals go: a branch left in AFFINITY_MANAGER_BRANCH would make a
    # restart from the manager start that branch instead of a release.
    os.environ["AFFINITY_MANAGER_SELF_REPO"] = repo()
    os.environ.pop("AFFINITY_MANAGER_REPO", None)
    os.environ.pop("AFFINITY_MANAGER_BRANCH", None)
    if launcher is not None:
        os.environ["AFFINITY_MANAGER_LAUNCHER"] = str(launcher)
    # PyQt6 from the manager's own folder, when that is where it is.
    if qt_path is not None:
        os.environ["PYTHONPATH"] = os.pathsep.join(
            p for p in (str(qt_path), os.environ.get("PYTHONPATH", "")) if p)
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
