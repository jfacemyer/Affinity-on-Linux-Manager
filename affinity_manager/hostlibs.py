"""The system libraries our Wine needs, by library, and the one command that
installs what is missing on this distribution (decision 3, "by library and
tool"; hosttools has the tools).

Measured on 2026-12-15 by running the 12.0-rc1-r5 release in clean
containers of Ubuntu 24.04, Debian 12 and 13, Fedora 45, openSUSE Tumbleweed
and Arch, with test programs for a console (64- and 32-bit), a window that
draws text, a TLS handshake, Vulkan on an Intel GPU and OpenCL. What that
found:

- Our builds are new-style WoW64: Wine's Unix side is 64-bit only, so no
  32-bit host library is ever needed, and 32-bit programs ran on every
  distribution with none installed.
- Every release since 11.21 needs glibc 2.38 or newer (it calls glibc's C23
  __isoc23_* functions). Debian 12 (2.36), Ubuntu 22.04 and Mint 21 (2.35)
  cannot start it at all: "version GLIBC_2.38 not found". A build made
  with the builder's glibc235.h needs only 2.35 and ran on Ubuntu 22.04,
  Debian 12 and 13; the catalog says so per build ("glibc", R87).
- A bare image runs console programs. A window needs libX11 and libXext
  (winex11 links them) plus the X extensions it loads at run time, and
  FreeType to draw text. Vulkan needs the loader and a driver for the GPU;
  without them Wine's Vulkan, and so Affinity's renderer, is gone.
- gnutls is what Wine's TLS (schannel) runs on: the Canva sign-in and the
  Help window need it. Every image had it except openSUSE's.
- OpenCL needs the loader and the GPU maker's runtime. It is optional:
  Affinity runs without it. Intel's current runtime (26.x) has dropped
  Gen9 to Gen11 GPUs, and Debian 13 has no Intel runtime at all.

The manager installs nothing (decision 3): it names what is missing and
gives the command to copy into a terminal, as hosttools does.
"""

from __future__ import annotations

import os
import shutil
import subprocess
from dataclasses import dataclass, field
from functools import lru_cache
from pathlib import Path

from . import gpus as gpus_mod
from . import hosttools

# What a build needs when its catalog entry does not say: every release
# from 11.21 to 12.0-rc1-r5. Builds made with the builder's glibc235.h need
# only 2.35 (R87) and say so in the catalog ("glibc": "2.35").
GLIBC_MIN = (2, 38)


def parse_glibc(text: str) -> tuple[int, int]:
    """"2.35" -> (2, 35); ValueError for anything else."""
    major, minor = text.strip().split(".")
    return int(major), int(minor)


@dataclass(frozen=True)
class Library:
    soname: str
    what: str                       # what it is, for a message
    why: str                        # what fails without it
    packages: dict[str, str]        # family -> package
    required: bool = True           # False: recommended (an install goes ahead)


def _x(soname: str, apt: str, rpm: str, suse: str, arch: str, what: str) -> Library:
    return Library(soname, what, "Wine's windows (winex11) need it", {
        "apt": apt, "dnf": rpm, "zypper": suse, "pacman": arch})


LIBRARIES: tuple[Library, ...] = (
    _x("libX11.so.6", "libx11-6", "libX11", "libX11-6", "libx11", "Xlib"),
    _x("libXext.so.6", "libxext6", "libXext", "libXext6", "libxext", "the X extension library"),
    _x("libXrender.so.1", "libxrender1", "libXrender", "libXrender1", "libxrender", "XRender"),
    _x("libXi.so.6", "libxi6", "libXi", "libXi6", "libxi", "XInput (mouse, pen and wheel)"),
    _x("libXrandr.so.2", "libxrandr2", "libXrandr", "libXrandr2", "libxrandr", "XRandR (displays)"),
    _x("libXcursor.so.1", "libxcursor1", "libXcursor", "libXcursor1", "libxcursor", "Xcursor"),
    _x("libXinerama.so.1", "libxinerama1", "libXinerama", "libXinerama1", "libxinerama", "Xinerama"),
    _x("libXcomposite.so.1", "libxcomposite1", "libXcomposite", "libXcomposite1", "libxcomposite",
       "XComposite"),
    _x("libXfixes.so.3", "libxfixes3", "libXfixes", "libXfixes3", "libxfixes", "XFixes"),
    Library("libfreetype.so.6", "FreeType", "Wine draws no text without it",
            {"apt": "libfreetype6", "dnf": "freetype", "zypper": "libfreetype6", "pacman": "freetype2"}),
    Library("libfontconfig.so.1", "Fontconfig", "Wine finds the system's fonts with it",
            {"apt": "libfontconfig1", "dnf": "fontconfig", "zypper": "libfontconfig1",
             "pacman": "fontconfig"}),
    Library("libgnutls.so.30", "GnuTLS", "Wine's secure connections (the Canva sign-in, the Help "
            "window) run on it", {"apt": "libgnutls30t64", "dnf": "gnutls", "zypper": "libgnutls30",
                                  "pacman": "gnutls"}),
    Library("libvulkan.so.1", "the Vulkan loader", "Affinity draws through Vulkan",
            {"apt": "libvulkan1", "dnf": "vulkan-loader", "zypper": "libvulkan1",
             "pacman": "vulkan-icd-loader"}),
    Library("libOpenCL.so.1", "the OpenCL loader", "Affinity's GPU filters use OpenCL; it runs "
            "without, more slowly", {"apt": "ocl-icd-libopencl1", "dnf": "ocl-icd",
                                     "zypper": "libOpenCL1", "pacman": "ocl-icd"}, required=False),
    Library("libcups.so.2", "CUPS", "printing from Affinity", {
        "apt": "libcups2t64", "dnf": "cups-libs", "zypper": "libcups2", "pacman": "libcups"},
        required=False),
)

# The Vulkan driver, by GPU maker: the loader alone draws nothing. NVIDIA's
# comes with its own driver, so there is no package to name for it.
VULKAN_DRIVERS = {
    "8086": ("intel", {"apt": "mesa-vulkan-drivers", "dnf": "mesa-vulkan-drivers",
                       "zypper": "libvulkan_intel", "pacman": "vulkan-intel"}),
    "1002": ("radeon", {"apt": "mesa-vulkan-drivers", "dnf": "mesa-vulkan-drivers",
                        "zypper": "libvulkan_radeon", "pacman": "vulkan-radeon"}),
    "10de": ("nvidia", {}),
}
NOUVEAU = "nouveau"
SOFTWARE_ICDS = ("lvp",)     # llvmpipe: Vulkan on the CPU, far too slow for Affinity
ICD_DIRS = ("/etc/vulkan/icd.d", "/usr/share/vulkan/icd.d", "/usr/local/share/vulkan/icd.d")

LIB_DIRS = ("/usr/lib/x86_64-linux-gnu", "/lib/x86_64-linux-gnu", "/usr/lib64", "/lib64",
            "/usr/lib", "/lib", "/usr/local/lib", "/usr/local/lib64")


@dataclass(frozen=True)
class VulkanDriver:
    """A missing Vulkan driver for one GPU."""
    gpu: str                                    # its name, for the message
    packages: dict[str, str] = field(default_factory=dict)
    required: bool = True

    @property
    def what(self) -> str:
        return f"a Vulkan driver for the {self.gpu}"

    why = "Affinity draws through Vulkan"


def glibc_version() -> tuple[int, int] | None:
    """(2, 39) on glibc; None on another C library (musl), where our Wine
    cannot run either."""
    try:
        text = os.confstr("CS_GNU_LIBC_VERSION") or ""
    except (ValueError, OSError, AttributeError):
        return None
    parts = text.split()
    if len(parts) != 2 or parts[0] != "glibc":
        return None
    try:
        major, minor = (int(x) for x in parts[1].split(".")[:2])
    except ValueError:
        return None
    return major, minor


_RUNNING = object()


def glibc_problem(version: tuple[int, int] | None | object = _RUNNING,
                  minimum: tuple[int, int] = GLIBC_MIN) -> str | None:
    """Why a Wine needing glibc minimum cannot run on this system's C
    library, or None. The running system's, unless a version (or None: not
    glibc) is given."""
    if version is _RUNNING:
        version = glibc_version()
    if not (version is None or isinstance(version, tuple)):
        raise TypeError(f"glibc version {version!r}")
    need = ".".join(map(str, minimum))
    if version is None:
        return (f"This system does not use glibc, and the manager's Wine needs glibc {need} "
                "or newer.")
    if version < minimum:
        have = ".".join(map(str, version))
        if minimum <= (2, 35):
            which = ("Ubuntu 22.04, Debian 12, Linux Mint 21 and later releases have it.")
        else:
            which = ("Ubuntu 24.04, Debian 13, Fedora 39, openSUSE Tumbleweed, Arch and later "
                     "releases have it. Debian 12, Ubuntu 22.04 and Linux Mint 21 are too old "
                     "to run it.")
        return (f"This system's C library is glibc {have}, and the manager's Wine needs {need} "
                f"or newer: {which}")
    return None


def _ldconfig_text() -> str:
    for exe in ("/sbin/ldconfig", "/usr/sbin/ldconfig", shutil.which("ldconfig")):
        if exe and Path(exe).is_file():
            try:
                return subprocess.run([exe, "-p"], capture_output=True, text=True,
                                      timeout=10, check=False).stdout
            except (OSError, subprocess.SubprocessError):
                continue
    return ""


@lru_cache(maxsize=1)
def _known() -> frozenset[str]:
    """64-bit sonames the dynamic linker knows (ldconfig's cache)."""
    names = set()
    for line in _ldconfig_text().splitlines():
        line = line.strip()
        if " => " in line and "x86-64" in line.split(" => ")[0]:
            names.add(line.split()[0])
    return frozenset(names)


def present(soname: str, known: frozenset[str] | None = None,
            dirs: tuple[str, ...] = LIB_DIRS) -> bool:
    known = _known() if known is None else known
    return soname in known or any(Path(d, soname).exists() for d in dirs)


def _icd_dirs() -> list[Path]:
    data = os.environ.get("XDG_DATA_DIRS", "").split(":")
    home = Path(os.environ.get("XDG_DATA_HOME") or Path.home() / ".local/share")
    return [Path(d) for d in ICD_DIRS] + [Path(d, "vulkan/icd.d") for d in data if d] + \
        [home / "vulkan/icd.d"]


def icd_names(dirs: list[Path] | None = None) -> list[str]:
    """The Vulkan drivers installed: "intel_icd.x86_64.json" and the like.
    VK_DRIVER_FILES / VK_ICD_FILENAMES name them explicitly when set."""
    explicit = os.environ.get("VK_DRIVER_FILES") or os.environ.get("VK_ICD_FILENAMES")
    if explicit:
        return [Path(p).name for p in explicit.split(":") if p and Path(p).exists()]
    out = []
    for d in _icd_dirs() if dirs is None else dirs:
        try:
            out += [p.name for p in d.glob("*.json")]
        except OSError:
            continue
    return out


def vulkan_missing(gpus: list[gpus_mod.Gpu] | None = None,
                   icds: list[str] | None = None) -> list[VulkanDriver]:
    """A Vulkan driver for each GPU that has none. With no GPU found (a
    virtual machine, a container), any hardware driver will do."""
    gpus = gpus_mod.listing() if gpus is None else gpus
    icds = icd_names() if icds is None else icds
    hardware = [n for n in icds if not n.startswith(SOFTWARE_ICDS)]
    if not gpus:
        return [] if hardware else [VulkanDriver("graphics card")]
    out = []
    for gpu in gpus:
        prefix, packages = VULKAN_DRIVERS.get(gpu.vendor, ("", {}))
        prefixes = (prefix, NOUVEAU) if gpu.vendor == "10de" else (prefix,)
        if prefix and not any(n.startswith(prefixes) for n in hardware):
            out.append(VulkanDriver(gpu.name, packages))
    # Two GPUs need only one that draws: the other can be chosen.
    return [] if len(out) < len(gpus) else out


def missing(required: bool | None = True, known=None, dirs: tuple[str, ...] = LIB_DIRS) -> list[Library]:
    """The libraries missing: the required ones (True), the recommended
    ones (False) or all (None). Vulkan drivers are vulkan_missing's."""
    return [lib for lib in LIBRARIES if (required is None or lib.required == required)
            and not present(lib.soname, known, dirs)]


def require(error=RuntimeError, known=None, dirs: tuple[str, ...] = LIB_DIRS,
            glibc: tuple[int, int] = GLIBC_MIN) -> None:
    """Raise error(advice) when our Wine cannot run here: glibc too old, or
    a required library missing. A missing Vulkan driver does not stop an
    install (a virtual machine has none); the window warns of it."""
    problem = glibc_problem(_RUNNING, glibc)
    if problem:
        raise error(problem)
    gone = missing(True, known, dirs)
    if gone:
        raise error(advice(gone))


def names(items: list) -> str:
    words = [item.what for item in items]
    return words[0] if len(words) == 1 else f"{', '.join(words[:-1])} and {words[-1]}"


def command(items: list, fam: str | None) -> str | None:
    """The one command that installs them, or None where the manager knows
    no command (an unknown or read-only system, or only NVIDIA's driver)."""
    if fam not in hosttools.COMMANDS:
        return None
    pkgs = [item.packages[fam] for item in items if fam in item.packages]
    return hosttools.COMMANDS[fam].format(" ".join(dict.fromkeys(pkgs))) if pkgs else None


def advice(items: list, fam: str | None = None) -> str:
    fam = hosttools.family() if fam is None else fam
    run = command(items, fam)
    nvidia = any(isinstance(i, VulkanDriver) and not i.packages for i in items)
    how = (f"Install {'it' if len(items) == 1 else 'them'} with:\n\n{run}" if run else
           "Install them the way this system adds programs; on a read-only system (SteamOS, "
           "Fedora Silverblue and the like) they come with the system or a system update."
           if hosttools.read_only() else
           "Install them with your distribution's package manager.")
    if nvidia:
        how += "\n\nNVIDIA's Vulkan driver comes with NVIDIA's own driver package."
    return f"{describe(items)} {how}"


def describe(items: list) -> str:
    """"This computer is missing X (what fails without it)." """
    why = "; ".join(f"{i.what}: {i.why}" for i in items)
    return f"This computer is missing {names(items)} ({why})."
