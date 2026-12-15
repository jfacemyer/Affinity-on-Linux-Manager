"""Menu entries for a prefix's commands.

Any of the configurations in commands.py can be worth reaching from the
application menu -- a second Affinity on a different Wine, a shortcut to the
registry editor for the prefix you keep poking at. Writing those .desktop files
by hand means getting Exec quoting and environment right every time, which is
exactly the sort of thing that silently produces a menu entry that does nothing.

Entries written here are marked with an X-AffinityManager-Prefix key, so this
can tell its own entries from the ones AffinityOnLinux installs and never edit
or remove somebody else's.
"""

from __future__ import annotations

import hashlib
import os
import re
import shutil
import subprocess
from pathlib import Path

MARKER = "X-AffinityManager-Prefix"
# The affinity:// handler that routes the Canva sign-in (signinroute). It is the
# manager's, but no prefix's: removing a prefix leaves it.
SIGNIN_MARKER = "X-AffinityManager-SignIn"
COMMAND_MARKER = "X-AffinityManager-Command"
# The Wine row an entry was made from (Command.wine), when not the prefix's own.
WINE_MARKER = "X-AffinityManager-Wine"


def applications_dir() -> Path:
    data_home = os.environ.get("XDG_DATA_HOME", "").strip()
    root = Path(data_home).expanduser() if data_home else Path.home() / ".local" / "share"
    return root / "applications"


def _slug(text: str) -> str:
    return re.sub(r"[^a-z0-9]+", "-", text.lower()).strip("-") or "entry"


def _markers(path: Path) -> dict[str, str]:
    try:
        text = path.read_text(errors="replace")
    except OSError:
        return {}
    out = {}
    for line in text.splitlines():
        key, sep, value = line.partition("=")
        if sep:
            out.setdefault(key.strip(), value.strip())
    return out


def entry_path(prefix_name: str, command_label: str, wine: str = "") -> Path:
    """This prefix's entry for one command, found by what it says inside, or
    the file name a new one gets.

    Found by its markers, not its name: the name is a slug, and slugs collide.
    "Affinity 3.3" and "Affinity 3-3" both became affinity-3-3 (R76), and every
    Wine's row of one command shared one file (R52), so writing one replaced
    the other and removing either removed both. A new entry takes the plain
    name when that is free, which is what every entry so far has, and a name
    made unique by a hash of the prefix and the Wine when another of ours has
    it. A file there that is not ours is still returned, for write() to refuse."""
    directory = applications_dir()
    plain = directory / f"affinity-manager-{_slug(prefix_name)}-{_slug(command_label)}.desktop"
    if directory.is_dir():
        for path in sorted(directory.glob("affinity-manager-*.desktop")):
            m = _markers(path)
            if (m.get(MARKER) == prefix_name and m.get(COMMAND_MARKER) == command_label
                    and m.get(WINE_MARKER, "") == wine):
                return path
    if not plain.exists() or not is_ours(plain):
        return plain            # free, or somebody else's: write() refuses that
    m = _markers(plain)
    if m.get(MARKER) == prefix_name and COMMAND_MARKER not in m and not wine:
        return plain            # this prefix's, from before entries named their command
    tag = hashlib.sha256(f"{prefix_name}\0{wine}".encode()).hexdigest()[:8]
    extra = f"-{_slug(wine)}" if wine else ""
    return directory / f"affinity-manager-{_slug(prefix_name)}-{_slug(command_label)}{extra}-{tag}.desktop"


def find_icon() -> str | None:
    """An icon name already present on this system, or None.

    Only ever a name, never a bundled file: the Affinity artwork is Serif's and
    is not ours to ship. The old installer's download counts, and so does the
    one exeicon takes out of the user's own Affinity.exe when an entry is
    written; without either, the entry goes without."""
    names = ("Affinity", "affinity", "AffinityPhoto", "affinity-photo")
    roots = [
        Path.home() / ".local" / "share" / "icons",
        Path("/usr/share/icons"),
        Path("/usr/share/pixmaps"),
    ]
    for root in roots:
        if not root.is_dir():
            continue
        for name in names:
            for ext in (".png", ".svg", ".xpm"):
                if list(root.rglob(f"{name}{ext}")):
                    return name
    return None


def exec_line(command) -> str:
    """Exec= for a command that needs environment.

    Desktop entries have no syntax for VAR=value before the program, so this
    goes through env(1). Every argument is quoted the way the Desktop Entry
    spec wants, because a prefix path with a space in it otherwise produces an
    entry that fails silently."""
    parts = []
    if command.env:
        parts.append("env")
        parts += [exec_quote(f"{k}={v}") for k, v in sorted(command.env.items())]
    parts += [exec_quote(a) for a in command.argv]
    return " ".join(parts)


# Characters the Desktop Entry spec reserves in Exec; an argument holding one
# has to be quoted. The spec has only double quotes: single quotes (shlex) are
# read by KDE and GLib, but not by stricter launchers, and desktop-file-validate
# rejects them.
EXEC_RESERVED = set(" \t\n\"'\\><~|&;$*?#()`")


def exec_quote(arg: str) -> str:
    """One Exec argument: double-quoted if it needs it, with ", `, $ and \\
    escaped inside the quotes, then backslashes doubled for the string escape
    that the spec applies first, and % doubled so it is not a field code."""
    if arg and not any(c in EXEC_RESERVED for c in arg):
        return arg.replace("%", "%%")
    inner = re.sub(r'(["`$\\])', r"\\\1", arg)
    return ('"' + inner + '"').replace("\\", "\\\\").replace("%", "%%")


def build(prefix_name: str, command, *, name=None, comment=None, categories=None) -> str:
    icon = find_icon()
    lines = [
        "[Desktop Entry]",
        "Type=Application",
        f"Name={name or f'{command.label} ({prefix_name})'}",
        f"Comment={comment or command.detail}",
        f"Exec={exec_line(command)}",
        "Terminal=false",
        f"Categories={categories or 'Graphics;2DGraphics;RasterGraphics;VectorGraphics;'}",
        "StartupNotify=true",
        f"{MARKER}={prefix_name}",
        f"{COMMAND_MARKER}={command.label}",
    ]
    if getattr(command, "wine", ""):
        lines.append(f"{WINE_MARKER}={command.wine}")
    if icon:
        lines.insert(5, f"Icon={icon}")
    return "\n".join(lines) + "\n"


def is_ours(path: Path) -> bool:
    try:
        text = path.read_text(errors="replace")
        return MARKER in text or SIGNIN_MARKER in text
    except OSError:
        return False


def write(prefix_name: str, command, **kwargs) -> Path:
    path = entry_path(prefix_name, command.label, getattr(command, "wine", ""))
    if path.exists() and not is_ours(path):
        # Refuse rather than overwrite: a name clash with an entry somebody else
        # installed would silently replace their launcher.
        raise FileExistsError(
            f"{path} exists and was not written by this application; not touching it."
        )
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(build(prefix_name, command, **kwargs))
    path.chmod(0o755)
    refresh_menu()
    return path


def read_name(prefix_name: str, command) -> str | None:
    path = entry_path(prefix_name, command.label, getattr(command, "wine", ""))
    try:
        for line in path.read_text(errors="replace").splitlines():
            if line.startswith("Name="):
                return line[len("Name="):]
    except OSError:
        pass
    return None


def exists(prefix_name: str, command) -> bool:
    return entry_path(prefix_name, command.label, getattr(command, "wine", "")).is_file()


def remove(prefix_name: str, command) -> bool:
    path = entry_path(prefix_name, command.label, getattr(command, "wine", ""))
    if not path.is_file():
        return False
    if not is_ours(path):
        raise PermissionError(f"{path} was not written by this application.")
    path.unlink()
    refresh_menu()
    return True


def owner_of(path: Path) -> str | None:
    """The prefix a desktop entry names, exactly, or None."""
    try:
        text = path.read_text(errors="replace")
    except OSError:
        return None
    for line in text.splitlines():
        key, sep, value = line.partition("=")
        if sep and key.strip() == MARKER:
            return value.strip()
    return None


def desktop_copy() -> Path:
    """The Default's entry on the Desktop (defaultentry.lay_desktop_copy)."""
    return Path.home() / "Desktop" / "Affinity.desktop"


def entries_for(prefix_name: str) -> list[Path]:
    """Every entry this application wrote for ONE prefix.

    The whole line has to be read. Testing for the substring
    "X-AffinityManager-Prefix=Test" matched a file whose value is "Test 33",
    and prefix names may contain spaces -- so removing "Test" offered, and
    deleted, the menu entries belonging to "Test 33"."""
    out = []
    directory = applications_dir()
    if not directory.is_dir():
        return out
    # The Default's fixed-name entries too (defaultentry), when this prefix's
    # marker is in them: removing the prefix the menu's Affinity entry runs
    # would otherwise leave it starting a prefix that is gone.
    candidates = list(directory.glob("affinity-manager-*.desktop"))
    candidates += [directory / "Affinity.desktop", directory / "affinity-url-handler.desktop",
                   desktop_copy()]
    for path in candidates:
        if path.is_file() and owner_of(path) == prefix_name:
            out.append(path)
    return sorted(out)


def refresh_menu() -> None:
    """Make the menu notice.

    KDE caches desktop files in ksycoca and keeps using the old copy until
    kbuildsycoca runs, so a new entry appears only after a logout without this.
    Both commands are best-effort -- a missing one is not an error, it just
    means that desktop is not installed."""
    for command in (
        ["kbuildsycoca6"],
        ["kbuildsycoca5"],
        ["update-desktop-database", str(applications_dir())],
    ):
        if shutil.which(command[0]):
            try:
                subprocess.run(
                    command,
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL,
                    timeout=60,
                    check=False,
                )
            except (OSError, subprocess.TimeoutExpired):
                continue
