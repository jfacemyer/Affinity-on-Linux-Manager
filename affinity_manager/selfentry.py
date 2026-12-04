"""A menu entry for the manager itself. Opt-in, offered once.

It runs the launcher run.py kept in ~/.local/share with --cached, so the
manager opens at once from the copy already downloaded and then checks for a
newer release itself (selfupdate). Only offered to a manager started by run.py
as a release: a clone has no kept launcher, and an entry pointing into a
development checkout would break the day that checkout moves.
"""

from __future__ import annotations

import sys
from pathlib import Path

from . import desktopentry, selfupdate, settings

FILE_NAME = "affinity-on-linux-manager.desktop"
OFFERED_KEY = "offered_manager_menu_entry"
MARKER = "X-AffinityManager-Self"


def path() -> Path:
    return desktopentry.applications_dir() / FILE_NAME


def exists() -> bool:
    return is_ours(path())


def is_ours(p: Path) -> bool:
    try:
        return f"{MARKER}=true" in p.read_text(encoding="utf-8").splitlines()
    except OSError:
        return False


def should_offer() -> bool:
    """Once, to a release with a kept launcher, and not if it is already there."""
    return (selfupdate.launcher() is not None and not exists()
            and not settings.get(OFFERED_KEY))


def mark_offered() -> None:
    settings.set(OFFERED_KEY, True)


def build(launcher: Path) -> str:
    args = [sys.executable, str(launcher), "--cached"]
    # A manager installed from somewhere other than the public repository (a
    # testing Forgejo) keeps checking there, not on GitHub.
    if selfupdate.repo() != selfupdate.DEFAULT_REPO:
        args = ["env", f"AFFINITY_MANAGER_REPO={selfupdate.repo()}", *args]
    command = " ".join(desktopentry.exec_quote(a) for a in args)
    lines = [
        "[Desktop Entry]",
        "Type=Application",
        "Name=Affinity on Linux Manager",
        "Comment=Install Affinity, keep several installs side by side, back them up and upgrade safely",
        f"Exec={command}",
        "Terminal=false",
        "Categories=Graphics;Settings;",
        "StartupNotify=true",
        f"{MARKER}=true",
    ]
    icon = desktopentry.find_icon()
    if icon:
        lines.insert(4, f"Icon={icon}")
    return "\n".join(lines) + "\n"


def write() -> Path:
    """Write the entry. Raises RuntimeError when there is no kept launcher, and
    refuses to replace a file of the same name that is not ours."""
    launcher = selfupdate.launcher()
    if launcher is None:
        raise RuntimeError("The manager was not started from its launcher, so "
                           "there is nothing for a menu entry to run.")
    target = path()
    if target.exists() and not is_ours(target):
        raise RuntimeError(f"{target} exists and was not written by the manager.")
    target.parent.mkdir(parents=True, exist_ok=True)
    partial = target.with_name(target.name + ".partial")
    partial.write_text(build(launcher), encoding="utf-8")
    partial.replace(target)
    desktopentry.refresh_menu()
    return target


def remove() -> bool:
    """Remove the entry if it is ours. True if something was removed."""
    target = path()
    if not is_ours(target):
        return False
    target.unlink()
    desktopentry.refresh_menu()
    return True
