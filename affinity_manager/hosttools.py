"""The few programs an install needs from the computer itself, and the one
command that installs them on this distribution.

The manager installs nothing on the system (decision 3): when something is
missing it names it and gives the command to copy into a terminal. Without
these, an install got as far as the Visual C++ runtime -- after ten minutes
of .NET -- and stopped with "winetricks failed twice": winetricks unpacks
the Visual C++ runtime, MSXML and the core fonts with cabextract, and stops
without it (w_die "Cannot find cabextract"). The old installer installed it
with the distribution's packages; nothing in the manager checked for it.

Package names, by distribution family. Arch's (7zip, since 2024) is
measured on Manjaro. dnf and zypper are given the file /usr/bin/7z rather
than a package name, because their 7-Zip package has been renamed (p7zip,
p7zip-plugins, 7zip) and both install by file. Debian and Ubuntu's
p7zip-full is the long-standing name (a transitional package where 7zip
replaced it).

Measured in clean containers on 2026-12-15: each family's command, as
command() writes it, installed working tools on Ubuntu 24.04, Debian 13,
Fedora 45, openSUSE Tumbleweed and Arch. /usr/bin/7z resolved to the 7zip
package on Fedora and openSUSE, and p7zip-full brought 7-Zip 23 (Ubuntu)
and 25 (Debian 13).
"""

from __future__ import annotations

import shutil
from dataclasses import dataclass
from pathlib import Path


@dataclass(frozen=True)
class Tool:
    commands: tuple[str, ...]     # any one of them will do
    why: str
    packages: dict[str, str]      # family -> package (or file) to install


DOWNLOADER = Tool(("curl", "wget", "aria2c"), "winetricks downloads .NET and the Visual C++ "
                  "runtime with it", {"apt": "curl", "dnf": "curl", "zypper": "curl",
                                      "pacman": "curl"})
CABEXTRACT = Tool(("cabextract",), "winetricks unpacks the Visual C++ runtime, MSXML and the "
                  "core fonts with it", {"apt": "cabextract", "dnf": "cabextract",
                                         "zypper": "cabextract", "pacman": "cabextract"})
SEVEN_ZIP = Tool(("7z",), ".NET's WinRT facades come out of Microsoft's installer with it, "
                 "and so does Affinity when its setup window fails",
                 {"apt": "p7zip-full", "dnf": "/usr/bin/7z", "zypper": "/usr/bin/7z",
                  "pacman": "7zip"})

ZSTD = Tool(("zstd",), "vkd3d-proton comes as a .tar.zst, which this Python can unpack only "
            "with the zstd program (Python 3.14 can by itself)",
            {"apt": "zstd", "dnf": "zstd", "zypper": "zstd", "pacman": "zstd"})

FOR_INSTALL = (CABEXTRACT, DOWNLOADER, SEVEN_ZIP)
FOR_WINETRICKS = (CABEXTRACT, DOWNLOADER)

# Read-only systems, where a package command fails or the next system
# update takes it away. The same list as the bootstrap's (a test keeps
# them equal): affinity-on-linux-manager.py cannot import this module.
IMMUTABLE_IDS = {"steamos", "bazzite", "aurora", "bluefin", "silverblue", "kinoite"}
OSTREE_BOOTED = Path("/run/ostree-booted")


def needs_zstd() -> bool:
    """store unpacks .tar.zst with Python's own zstd from 3.14 (when it was
    built with it), else with the zstd program."""
    try:
        import compression.zstd  # noqa: F401
    except ImportError:
        return True
    return False


def _words(os_release: Path) -> list[str]:
    try:
        lines = os_release.read_text().splitlines()
    except OSError:
        return []
    words: list[str] = []
    for key in ("ID", "ID_LIKE"):
        for line in lines:
            if line.startswith(key + "="):
                words += line.split("=", 1)[1].strip().strip('"').lower().split()
    return words


def read_only(os_release: Path = Path("/etc/os-release"), ostree: Path = OSTREE_BOOTED) -> bool:
    """SteamOS or one of Fedora's atomic desktops: no package command to offer."""
    return ostree.exists() or any(w in IMMUTABLE_IDS for w in _words(os_release))


def for_install() -> tuple[Tool, ...]:
    return FOR_INSTALL + ((ZSTD,) if needs_zstd() else ())

COMMANDS = {
    "apt": "sudo apt install {}",
    "dnf": "sudo dnf install {}",
    "zypper": "sudo zypper install {}",
    "pacman": "sudo pacman -S --needed {}",
}
# os-release ID and ID_LIKE words -> family.
FAMILIES = {
    "debian": "apt", "ubuntu": "apt", "linuxmint": "apt", "pop": "apt", "elementary": "apt",
    "zorin": "apt", "kali": "apt", "raspbian": "apt", "neon": "apt",
    "fedora": "dnf", "rhel": "dnf", "centos": "dnf", "rocky": "dnf", "almalinux": "dnf",
    "nobara": "dnf", "ultramarine": "dnf",
    "opensuse": "zypper", "suse": "zypper", "opensuse-tumbleweed": "zypper",
    "opensuse-leap": "zypper", "sles": "zypper",
    "arch": "pacman", "manjaro": "pacman", "endeavouros": "pacman", "garuda": "pacman",
    "cachyos": "pacman", "artix": "pacman",
}


def missing(tools=None, which=None) -> list[Tool]:
    tools = for_install() if tools is None else tools
    which = which or shutil.which
    return [t for t in tools if not any(which(c) for c in t.commands)]


def family(os_release: Path = Path("/etc/os-release"),
           ostree: Path = OSTREE_BOOTED) -> str | None:
    """apt, dnf, zypper or pacman, from /etc/os-release; None when unknown,
    and on a read-only system (SteamOS, Fedora's atomic desktops), where no
    package command is the right one to offer."""
    words = _words(os_release)
    if not words or read_only(os_release, ostree):
        return None
    for word in words:
        if word in FAMILIES:
            return FAMILIES[word]
        for name, fam in FAMILIES.items():
            if word.startswith(name):
                return fam
    return None


def command(tools: list[Tool], fam: str | None) -> str | None:
    """The one command to copy into a terminal, or None for a distribution
    the manager does not know (immutable ones included: Silverblue, SteamOS)."""
    if fam not in COMMANDS:
        return None
    return COMMANDS[fam].format(" ".join(dict.fromkeys(t.packages[fam] for t in tools)))


def _listed(words: list[str], last: str) -> str:
    return words[0] if len(words) == 1 else f"{', '.join(words[:-1])} {last} {words[-1]}"


def names(tools: list[Tool]) -> str:
    """"cabextract and 7z"; a choice reads "curl (or wget or aria2c)"."""
    return _listed([t.commands[0] + (f" (or {' or '.join(t.commands[1:])})"
                                     if len(t.commands) > 1 else "") for t in tools], "and")


def advice(tools: list[Tool], fam: str | None = None) -> str:
    """What is missing, why, and how to install it, for a message."""
    fam = family() if fam is None else fam
    why = "; ".join(f"{t.commands[0]}: {t.why}" for t in tools)
    run = command(tools, fam)
    how = (f"Install it with:\n\n{run}" if run else
           "Install them the way this system adds programs; on a read-only system "
           "(SteamOS, Fedora Silverblue and the like) that may be a toolbox or "
           "distrobox the manager runs in.")
    return f"This computer is missing {names(tools)} ({why}). {how}"


def require(tools, error=RuntimeError, which=None) -> None:
    """Raise error(advice) when any of the tools is missing."""
    gone = missing(tools, which)
    if gone:
        raise error(advice(gone))
