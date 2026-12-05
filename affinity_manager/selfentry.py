"""A menu entry for the manager itself. Opt-in.

Offered the first time a release starts, and after that whenever it is
started by pasting the curl line again while there is no entry. Opened from
the menu or restarted after an update, it never asks.

It runs the launcher kept in ~/.local/share with --cached, so the
manager opens at once from the copy already downloaded and then checks for a
newer release itself (selfupdate). Only offered to a manager started by the launcher
as a release: a clone has no kept launcher, and an entry pointing into a
development checkout would break the day that checkout moves.
"""

from __future__ import annotations

import os
import shutil
import subprocess
import sys
from pathlib import Path

from . import desktopentry, selfupdate, settings

# The desktop file name, the application's desktop identity
# (QGuiApplication.setDesktopFileName) and the icon's theme name are one name,
# which is how a task bar connects a window to its entry and icon.
APP_ID = "affinity-on-linux-manager"
# The menu entry's Name, and the application name, which Qt writes as the
# class half of an X11 window's WM_CLASS: StartupWMClass has to repeat it.
APP_NAME = "Affinity on Linux Manager"
FILE_NAME = f"{APP_ID}.desktop"
# The window carries this file itself; with the menu entry it is also
# installed into the user's icon theme, and removed with it.
ICON_SOURCE = Path(__file__).resolve().parent / "icons" / f"{APP_ID}.svg"
OFFERED_KEY = "offered_manager_menu_entry"
MARKER = "X-AffinityManager-Self"


def path() -> Path:
    return desktopentry.applications_dir() / FILE_NAME


def exists() -> bool:
    return is_ours(path())


def icon_path() -> Path:
    return desktopentry.applications_dir().parent / "icons" / "hicolor" / "scalable" / "apps" / f"{APP_ID}.svg"


def _refresh_icons() -> None:
    """A GTK icon cache in the user's hicolor theme hides an icon added
    beside it until the cache is rebuilt. Best-effort, like refresh_menu."""
    theme = icon_path().parents[2]
    if (theme / "icon-theme.cache").exists() and shutil.which("gtk-update-icon-cache"):
        try:
            subprocess.run(["gtk-update-icon-cache", "-f", "-t", "-q", str(theme)],
                           stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                           timeout=30, check=False)
        except (OSError, subprocess.SubprocessError):
            pass


def _install_icon() -> bool:
    try:
        target = icon_path()
        target.parent.mkdir(parents=True, exist_ok=True)
        partial = target.with_name(target.name + ".partial")
        shutil.copyfile(ICON_SOURCE, partial)
        partial.replace(target)
    except OSError:
        return False
    _refresh_icons()
    return True


def is_ours(p: Path) -> bool:
    try:
        return f"{MARKER}=true" in p.read_text(encoding="utf-8").splitlines()
    except OSError:
        return False


def from_url() -> bool:
    """Started by pasting the curl line (the launcher says so)."""
    return os.environ.get("AFFINITY_MANAGER_FROM_URL") == "1"


def should_offer() -> bool:
    """To a release with a kept launcher and no entry: the first time, and
    again each time it is started from the URL."""
    if selfupdate.launcher() is None or exists():
        return False
    return from_url() or not settings.get(OFFERED_KEY)


def mark_offered() -> None:
    settings.set(OFFERED_KEY, True)


def build(launcher: Path, icon: bool = True) -> str:
    args = [sys.executable, str(launcher), "--cached"]
    # A manager installed from somewhere other than the public repository (a
    # testing Forgejo) keeps checking there, not on GitHub.
    if selfupdate.repo() != selfupdate.DEFAULT_REPO:
        args = ["env", f"AFFINITY_MANAGER_REPO={selfupdate.repo()}", *args]
    command = " ".join(desktopentry.exec_quote(a) for a in args)
    lines = [
        "[Desktop Entry]",
        "Type=Application",
        f"Name={APP_NAME}",
        "Comment=Install Affinity, keep several installs side by side, back them up and upgrade safely",
        f"Exec={command}",
        "Terminal=false",
        "Categories=Graphics;Settings;",
        "StartupNotify=true",
        f"StartupWMClass={APP_NAME}",
        f"{MARKER}=true",
    ]
    if icon:
        lines.insert(4, f"Icon={APP_ID}")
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
    partial.write_text(build(launcher, icon=_install_icon()), encoding="utf-8")
    partial.replace(target)
    desktopentry.refresh_menu()
    return target


def remove() -> bool:
    """Remove the entry if it is ours. True if something was removed."""
    target = path()
    if not is_ours(target):
        return False
    target.unlink()
    try:
        icon_path().unlink(missing_ok=True)
    except OSError:
        pass
    else:
        _refresh_icons()
    desktopentry.refresh_menu()
    return True
