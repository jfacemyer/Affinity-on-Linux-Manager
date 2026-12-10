"""The Windows user profile in a prefix: the folders Wine makes for a user.

wineboot makes them when it creates a prefix (shell32's
SHELL_RegisterShellFolders and create_extra_folders): C:\\users\\<name> with
Desktop, Documents, AppData\\Local\\Temp and the rest, and C:\\users\\Public.
An AppImage's prefix is built without C:\\users -- each user's profile is his
own -- and nothing runs wineboot on the user's machine, so an install from an
AppImage had none of them (3.3.3-4 to 3.3.3-6, discussion #252). Two things
break without them:

- Every Open and Save As dialog crashes Affinity. Wine's desktop folder asks
  for the Desktop folder without creating it (shfldr_desktop.c); with no
  Desktop, SHGetDesktopFolder fails and comdlg32 releases a NULL folder.
- With no AppData\\Local\\Temp (where HKCU\\Environment TEMP points), winspool
  adds no CUPS printers.

ensure() makes whatever is missing, the way wineboot would have: Desktop,
Documents, Downloads, Music, Pictures, Videos and Templates become links to
the user's own folders when those exist (Wine's create_link: the XDG folder,
else the one in $HOME), and everything else a plain folder. It never replaces
or empties anything that is there, and never makes a folder inside the
user's real home: a subfolder of a linked folder (Pictures\\Screenshots) is
left out rather than made in ~/Pictures.
"""

from __future__ import annotations

import os
import re
from pathlib import Path

from . import probe

# Relative to C:\users\<name>: the folders of _SHRegisterUserShellFolders,
# then create_extra_folders' ones, as Wine 12 lays them out (CSIDL_Data in
# dlls/shell32/shellpath.c). Parents come before their children.
USER_FOLDERS = (
    "AppData/Roaming",
    "AppData/Roaming/Microsoft/Windows/Start Menu",
    "AppData/Roaming/Microsoft/Windows/Start Menu/Programs",
    "AppData/Roaming/Microsoft/Windows/Start Menu/Programs/StartUp",
    "AppData/Roaming/Microsoft/Windows/Start Menu/Programs/Administrative Tools",
    "AppData/Roaming/Microsoft/Windows/Recent",
    "AppData/Roaming/Microsoft/Windows/SendTo",
    "AppData/Roaming/Microsoft/Windows/Network Shortcuts",
    "AppData/Roaming/Microsoft/Windows/Printer Shortcuts",
    "AppData/Roaming/Microsoft/Windows/Templates",
    "AppData/Roaming/Microsoft/Windows/Themes",
    "AppData/Roaming/Microsoft/Windows/AccountPictures",
    "AppData/Local",
    "AppData/Local/Temp",
    "AppData/Local/Microsoft/Windows/INetCache",
    "AppData/Local/Microsoft/Windows/INetCookies",
    "AppData/Local/Microsoft/Windows/History",
    "AppData/LocalLow",
    "Contacts",
    "Desktop",
    "Documents",
    "Downloads",
    "Favorites",
    "Links",
    "Music",
    "Pictures",
    "Pictures/Screenshots",
    "Saved Games",
    "Searches",
    "Videos",
)

# C:\users\Public: the common folders Wine registers under it.
PUBLIC_FOLDERS = ("Desktop", "Documents", "Music", "Pictures", "Videos")
PUBLIC = "Public"

# The folders Wine links into the user's home (_SHCreateSymbolicLink): the
# XDG user directory, else the folder in $HOME Wine names (Movies, not
# Videos: Wine's own default).
HOME_LINKS = {
    "Desktop": ("XDG_DESKTOP_DIR", "Desktop"),
    "Documents": ("XDG_DOCUMENTS_DIR", "Documents"),
    "Downloads": ("XDG_DOWNLOAD_DIR", "Downloads"),
    "Music": ("XDG_MUSIC_DIR", "Music"),
    "Pictures": ("XDG_PICTURES_DIR", "Pictures"),
    "Videos": ("XDG_VIDEOS_DIR", "Movies"),
    "AppData/Roaming/Microsoft/Windows/Templates": ("XDG_TEMPLATES_DIR", "Templates"),
}

# What the registry says TEMP and TMP are. Wine's create_extra_folders writes
# them only when absent, as the absolute path of the user who made the prefix:
# an AppImage built before the fixed user name kept the builder's own
# (C:\users\matt\...), which is nobody's on the user's machine.
TEMP_VALUE = "%USERPROFILE%\\AppData\\Local\\Temp"


def login_name() -> str:
    """The name Wine gives the Windows user when nothing fixes it: $USER, as
    Wine reads it, or the login name."""
    name = os.environ.get("USER", "").strip()
    if name:
        return name.rsplit("/", 1)[-1].rsplit("\\", 1)[-1]
    import pwd
    return pwd.getpwuid(os.getuid()).pw_name


def user_of(prefix) -> str:
    """The Windows user a prefix runs under: its fixed name, else the login."""
    return probe.windows_user(prefix) or login_name()


def profile_dir(prefix, user: str | None = None) -> Path:
    prefix = Path(prefix).expanduser()
    return prefix / "drive_c" / "users" / (user or user_of(prefix))


def xdg_dir(var: str, home: Path, config: Path | None = None) -> Path | None:
    """One XDG user directory from user-dirs.dirs, read the way Wine reads it:
    only "$HOME/..." or an absolute path, in double quotes."""
    if config is None:
        value = os.environ.get("XDG_CONFIG_HOME", "").strip()
        config = Path(value) if value.startswith("/") else home / ".config"
    try:
        text = (config / "user-dirs.dirs").read_text(errors="replace")
    except OSError:
        return None
    for line in text.splitlines():
        m = re.match(rf'\s*{re.escape(var)}\s*=\s*"((?:[^"\\]|\\.)*)"', line)
        if not m:
            continue
        value = re.sub(r"\\(.)", r"\1", m.group(1))
        if value == "$HOME" or value.startswith("$HOME/"):
            return home / value[len("$HOME/"):] if value != "$HOME" else home
        return Path(value) if value.startswith("/") else None
    return None


def home_target(rel: str, home: Path) -> Path | None:
    """Where Wine would link this folder: an existing folder, or None."""
    var, default = HOME_LINKS[rel]
    for candidate in (xdg_dir(var, home), home / default):
        if candidate is not None and candidate.is_dir():
            return candidate
    return None


def _present(path: Path) -> bool:
    """There, as a folder or a link to one. A dangling link counts as missing
    (Wine sees no folder), a file as present (nothing replaces it)."""
    return path.exists()


def _under_link(root: Path, rel: str) -> bool:
    """Is any folder above this one, inside the profile, a link?"""
    path = root
    for part in Path(rel).parts[:-1]:
        path = path / part
        if path.is_symlink():
            return True
    return False


def holds_files(path: Path) -> bool:
    """Is there a file anywhere in this folder? Links are not followed and do
    not count: a profile of folders and Wine's links into the home has
    nothing of anybody's in it."""
    for _root, _dirs, files in os.walk(path, followlinks=False):
        if files:
            return True
    return False


def remove_empty_tree(path: Path) -> bool:
    """Remove a folder holding nothing but empty folders (the build's
    Pictures\\Screenshots, say). False, and nothing removed, if anything
    else is in it."""
    folders = []
    for root, dirs, files in os.walk(path, followlinks=False):
        if files or any(Path(root, d).is_symlink() for d in dirs):
            return False
        folders.append(Path(root))
    try:
        for folder in reversed(folders):
            folder.rmdir()
    except OSError:
        return False
    return True


def missing(prefix, user: str | None = None) -> list[str]:
    """The profile folders that are not there, as C:\\users-relative paths."""
    prefix = Path(prefix).expanduser()
    users = prefix / "drive_c" / "users"
    name = user or user_of(prefix)
    out = []
    for rel in USER_FOLDERS:
        if not _under_link(users / name, rel) and not _present(users / name / rel):
            out.append(f"{name}/{rel}")
    out += [f"{PUBLIC}/{rel}" for rel in PUBLIC_FOLDERS if not _present(users / PUBLIC / rel)]
    return out


def ensure(prefix, user: str | None = None, *, link_home: bool = True,
           relink_empty: bool = False, home: Path | None = None) -> list[str]:
    """Make the profile folders that are missing. Returns what was made.

    link_home: the folders Wine links into the home become links when the
    user has that folder, as wineboot makes them; else plain folders (the
    AppImage build, whose folders must name nobody's home).
    relink_empty: also turn those folders into links when they are empty
    plain folders, as Wine's mount manager does -- for a fresh install from
    an image, whose folders are the build's empty ones. Never for an install
    somebody has used: he may have unlinked them on purpose."""
    prefix = Path(prefix).expanduser()
    home = Path(home) if home is not None else Path.home()
    users = prefix / "drive_c" / "users"
    name = user or user_of(prefix)
    root = users / name
    made = []
    for rel in USER_FOLDERS:
        path = root / rel
        if _under_link(root, rel):
            continue
        target = home_target(rel, home) if link_home and rel in HOME_LINKS else None
        if path.is_symlink() and not path.exists():
            path.unlink()                       # dangling: a folder on another machine
        elif _present(path):
            if not (relink_empty and target and path.is_dir() and not path.is_symlink()):
                continue
            if not remove_empty_tree(path):    # only an empty one
                continue
        path.parent.mkdir(parents=True, exist_ok=True)
        if target:
            path.symlink_to(target)
        else:
            path.mkdir()
        made.append(f"{name}/{rel}")
    for rel in PUBLIC_FOLDERS:
        path = users / PUBLIC / rel
        if path.is_symlink() and not path.exists():
            path.unlink()
        if not _present(path):
            path.mkdir(parents=True)
            made.append(f"{PUBLIC}/{rel}")
    return made


def describe(made: list[str]) -> list[str]:
    """A note for the user about what ensure() made, or nothing."""
    if not made:
        return []
    return [(f"Made {len(made)} missing Windows folder(s) in C:\\users (Desktop, "
             "Documents, Temp and the like), which the file dialogs and printing need")]
