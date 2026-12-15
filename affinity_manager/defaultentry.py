"""The Default Affinity: the menu's "Affinity" entry, and what opens documents.

There is one fixed-name Affinity.desktop, one default handler for each Affinity
document type and one for affinity:// (the Canva sign-in callback), system-wide.
AffinityOnLinux used to rewrite all of them on every install, so setting up a
second prefix took them away from the prefix being worked in. Hosted by the
manager it no longer writes them; the manager does, here, for whichever managed
prefix the user makes the Default -- rule 3 of docs/prefix-separation.md: a
global choice is only ever changed by being asked for.

Every other managed prefix can still have a menu entry of its own, named after
it (desktopentry). Those never take the document types: click-to-open always
goes to the Default.

Entries written here carry both markers: DEFAULT_MARKER, so the Default can be
read back, and desktopentry.MARKER, so removing that prefix knows the entries
are its own. A copy written by somebody else -- AffinityOnLinux run on its own,
a hand-made launcher -- is moved aside into the manager's directory before it
is replaced, never deleted.
"""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import sys
import time
from dataclasses import dataclass
from pathlib import Path

from . import commands, desktopentry, exeicon, hoststate, probe, registry

DEFAULT_MARKER = "X-AffinityManager-Default"
MAIN = "Affinity.desktop"
URL_HANDLER = "affinity-url-handler.desktop"
URL_SCHEME = "x-scheme-handler/affinity"
DOCUMENT_TYPES = hoststate.DOCUMENT_TYPES
MENU_LABEL = "Affinity"     # the command label behind each prefix's named entry
ROUTER = "affinity_sign_in.py"
ROUTES = "routes.json"


def main_entry() -> Path:
    return desktopentry.applications_dir() / MAIN


def url_handler() -> Path:
    return desktopentry.applications_dir() / URL_HANDLER


def router_dir() -> Path:
    """The sign-in router, the liveness module it uses, and its routes."""
    return registry.manager_dir() / "sign-in"


def backup_dir() -> Path:
    return registry.manager_dir() / "host-backups"


def _marker(path: Path, key: str) -> str | None:
    try:
        text = path.read_text(errors="replace")
    except OSError:
        return None
    match = re.search(rf"^{re.escape(key)}=(.+)$", text, re.M)
    return match.group(1).strip() if match else None


def current() -> str | None:
    """The managed prefix that is the Default, or None."""
    return _marker(main_entry(), DEFAULT_MARKER)


def launched_prefix(path: Path) -> str | None:
    """The WINEPREFIX a desktop entry runs, as written, or None."""
    exec_line = _marker(path, "Exec") or ""
    match = re.search(r"""(?:"WINEPREFIX=([^"]+)"|WINEPREFIX=(?:"([^"]+)"|'([^']+)'|(\S+)))""",
                      exec_line)
    return next((g for g in match.groups() if g), None) if match else None


# ── what to run ──────────────────────────────────────────────────────────────

def launch_command(prefix) -> tuple[commands.Command, bool]:
    """How this prefix's Affinity is started from a menu, and whether that
    command takes documents.

    affinity-on-linux.exe first: it converts a document's path and hands it to a
    running instance, and loads the Affinity on Linux fixes into a new one.
    Then AffinityPluginLoader's AffinityHook.exe, on an install from before the
    fixes, then Affinity.exe. Wine is
    the prefix's ElementalWarriorWine link, so switching the prefix's Wine build
    does not leave the entry on the old one."""
    prefix = Path(prefix).expanduser()
    from . import appimage, appimagerun
    inst = appimage.inspect(prefix)
    if inst is not None and inst.kind == appimage.LINKED:
        command = appimagerun.launch_command(prefix)
        command.group, command.label = "Menu", MENU_LABEL
        return command, appimagerun.takes_documents(prefix)
    app = probe.affinity_dir(prefix)
    build, wine = commands.launch_wine(prefix)
    for exe_name in ("affinity-on-linux.exe", "AffinityHook.exe", "Affinity.exe"):
        exe = app / exe_name
        if exe.is_file():
            break
    else:
        raise FileNotFoundError(f"Affinity is not installed in {prefix}")
    command = commands.Command(
        group="Menu",
        label=MENU_LABEL,
        detail=f"Affinity in {prefix.name}",
        argv=[wine, exe],
        env=commands.launch_env(prefix, build),
    )
    return command, exe.name == "affinity-on-linux.exe"


def sign_in_supported(prefix) -> bool:
    """Can this prefix's Wine take the Canva sign-in callback?

    Wine 9 and 10 can; on 11.x only a build that resolves WinRT namespaces --
    the builds with the Affinity patches, and upstream from 11.19. Elsewhere the
    callback crashes the running Affinity, so no handler is better."""
    from . import appimage
    inst = appimage.inspect(prefix)
    if inst is not None and inst.kind == appimage.LINKED:
        # The AppImages after 3.3.1 carry the Affinity patch set; 3.3.1 carries
        # upstream 11.19, which resolves WinRT namespaces too.
        return True
    command, _ = launch_command(prefix)
    wine = Path(command.argv[0])
    wintypes = wine.parent.parent / "lib" / "wine" / "x86_64-windows" / "wintypes.dll"
    try:
        data = wintypes.read_bytes()
        if any(n.encode("utf-16-le") in data for n in ("WinMetadata", "WinMetaData")):
            return True
    except OSError:
        pass
    version = commands.wine_build_version(wine.parent.parent.name)
    return version is not None and version[0] in (9, 10)


# ── the change ───────────────────────────────────────────────────────────────

@dataclass
class DefaultPlan:
    """What making a prefix the Default would change. Shown before applying."""
    to_name: str
    to_path: Path
    from_name: str | None           # the managed prefix that is Default now
    from_launches: str | None       # the prefix the current entry runs, if not ours
    foreign: bool                   # there is an entry, and we did not write it
    sign_in: bool                   # the affinity:// handler follows too

    @property
    def summary(self) -> str:
        if self.from_name == self.to_name:
            text = f"{self.to_name} is already the Default; its entries will be rewritten."
        elif self.from_name:
            text = (f"The Default is {self.from_name} now. The menu's Affinity entry and "
                    f"double-clicked documents would open {self.to_name} instead.")
        elif self.foreign:
            where = f", which runs {self.from_launches}" if self.from_launches else ""
            text = (f"The menu's Affinity entry was not written by the manager{where}. "
                    f"It would be moved aside, and the entry and double-clicked "
                    f"documents would open {self.to_name}.")
        else:
            text = f"The menu's Affinity entry and double-clicked documents will open {self.to_name}."
        if not self.sign_in:
            text += (f"\n\nCanva sign-in stays where it is: {self.to_name}'s Wine "
                     "cannot take the sign-in callback.")
        return text


def plan(name: str, path) -> DefaultPlan:
    entry = main_entry()
    exists = entry.is_file()
    ours = exists and _marker(entry, DEFAULT_MARKER) is not None
    return DefaultPlan(
        to_name=name,
        to_path=Path(path).expanduser(),
        from_name=_marker(entry, DEFAULT_MARKER),
        from_launches=None if ours else launched_prefix(entry),
        foreign=exists and not ours,
        sign_in=sign_in_supported(path),
    )


def _set_aside(path: Path, notes: list[str]) -> None:
    """Move somebody else's copy into the manager's directory, dated. Any of
    the manager's markers makes a file its own."""
    if not path.is_file() or any(_marker(path, key) is not None for key in
                                 (DEFAULT_MARKER, desktopentry.MARKER, desktopentry.SIGNIN_MARKER)):
        return
    dest = backup_dir() / f"{path.name}.{time.strftime('%Y%m%d-%H%M%S')}"
    dest.parent.mkdir(parents=True, exist_ok=True)
    path.replace(dest)
    notes.append(f"{path.name} was not the manager's; moved to {dest}")


# The old installer copied its menu entry to ~/Desktop when that folder
# exists, and new installs do so again (R6, his word 2026-12-15): the
# Default's entry, so Make Default moves it to the new Default. Laid once;
# deleted by the user, it stays deleted.
DESKTOP_LAID = "desktop_icon_laid"


def lay_desktop_copy(lines: list[str], notes: list[str]) -> None:
    """The Default's entry on the Desktop: written when ~/Desktop exists, and
    rewritten whenever the Default changes. Somebody else's copy there is set
    aside first; one the user deleted after it was laid is not put back."""
    from . import settings
    path = desktopentry.desktop_copy()
    if not path.parent.is_dir():
        return
    if not path.exists() and settings.get(DESKTOP_LAID):
        return
    try:
        _set_aside(path, notes)
        _write(path, lines)
        path.chmod(0o755)               # a launcher Plasma and GNOME trust
    except OSError as exc:
        notes.append(f"The Desktop icon was not written: {exc}")
        return
    settings.set(DESKTOP_LAID, True)


def _exec(command, field: str) -> str:
    return f"{desktopentry.exec_line(command)} {field}".rstrip()


def _write(path: Path, lines: list[str]) -> None:
    tmp = path.with_name(path.name + ".new")
    tmp.write_text("\n".join(lines) + "\n")
    tmp.replace(path)


def _config_dir() -> Path:
    config = os.environ.get("XDG_CONFIG_HOME", "").strip()
    return Path(config).expanduser() if config else Path.home() / ".config"


MIMEAPPS_DEFAULTS = "[Default Applications]"


def mimeapps_default(mime: str) -> str:
    """The user's own default for a type in mimeapps.list, "" for none: what
    xdg-mime would answer, for a system without it."""
    try:
        lines = (_config_dir() / "mimeapps.list").read_text(encoding="utf-8").splitlines()
    except (OSError, UnicodeDecodeError):
        return ""
    section = ""
    for line in lines:
        text = line.strip()
        if text.startswith("["):
            section = text
        elif section == MIMEAPPS_DEFAULTS and text.partition("=")[0].strip() == mime:
            return text.partition("=")[2].split(";")[0].strip()
    return ""


def write_mimeapps_default(entry_name: str, mime: str) -> str | None:
    """Set one default in the user's mimeapps.list directly, as the old
    installer did: for a system without xdg-mime (R3). Other lines and
    sections are kept. An error message, or None."""
    path = _config_dir() / "mimeapps.list"
    try:
        lines = path.read_text(encoding="utf-8").splitlines() if path.is_file() else []
    except (OSError, UnicodeDecodeError) as exc:
        return f"{mime}: {exc}"
    line = f"{mime}={entry_name};"
    out, section, done = [], "", False
    for raw in lines:
        text = raw.strip()
        if text.startswith("["):
            if section == MIMEAPPS_DEFAULTS and not done:
                out.append(line)
                done = True
            section = text
        elif section == MIMEAPPS_DEFAULTS and text.partition("=")[0].strip() == mime:
            if not done:
                out.append(line)
                done = True
            continue
        out.append(raw)
    if not done:
        if section != MIMEAPPS_DEFAULTS:
            if out and out[-1].strip():
                out.append("")
            out.append(MIMEAPPS_DEFAULTS)
        out.append(line)
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        _write(path, out)
    except OSError as exc:
        return f"{mime}: {exc}"
    return None


def xdg_mime_default(entry_name: str, mime: str) -> str | None:
    """Set one default handler; an error message, or None.

    xdg-mime writes mimeapps.list in the config directory and, where that
    directory does not exist yet, fails while still exiting 0. Without
    xdg-mime (xdg-utils is not on every system) the file is written here."""
    if shutil.which("xdg-mime") is None:
        return write_mimeapps_default(entry_name, mime)
    try:
        _config_dir().mkdir(parents=True, exist_ok=True)
    except OSError:
        pass
    try:
        result = subprocess.run(["xdg-mime", "default", entry_name, mime],
                                capture_output=True, text=True, timeout=30)
    except (OSError, subprocess.SubprocessError) as exc:
        return f"{mime}: {exc}"
    if result.returncode != 0:
        return f"{mime}: xdg-mime exited {result.returncode}"
    return None


# ── the Canva sign-in ────────────────────────────────────────────────────────

def install_router() -> Path:
    """Copy the sign-in router, and liveness, which it uses, into the
    manager's directory: the handler must not depend on where the manager
    runs from (a cache that is pruned, an AppImage that is unmounted). Only
    what changed is rewritten."""
    from . import liveness, signinroute

    folder = router_dir()
    folder.mkdir(parents=True, exist_ok=True)
    for source, name in ((signinroute.__file__, ROUTER), (liveness.__file__, "liveness.py")):
        data = Path(source).read_bytes()
        dest = folder / name
        try:
            if dest.read_bytes() == data:
                continue
        except OSError:
            pass
        tmp = dest.with_name(dest.name + ".new")
        tmp.write_bytes(data)
        tmp.replace(dest)
    return folder / ROUTER


def keep_router() -> bool:
    """When the manager's affinity:// entry is the router's, the router itself
    there, current, and with current routes. The entry outlives the router:
    with ~/.AffinityLinuxManager/Manager gone, the desktop runs python3 on a
    file that is not there, it exits without a word, and Affinity waits on its
    sign-in window for nothing. True when the entry is the router's."""
    entry = url_handler()
    if not (entry.is_file() and is_router(entry)):
        return False
    install_router()
    write_routes()
    lines = _router_entry()
    try:
        current = entry.read_text().splitlines()
    except OSError:
        current = []
    if current != lines:                    # an entry from an older manager
        _write(entry, lines)
        desktopentry.refresh_menu()
    return True


def is_router(path: Path) -> bool:
    return _marker(path, desktopentry.SIGNIN_MARKER) is not None


def router_installed() -> bool:
    return (router_dir() / ROUTER).is_file()


def write_routes(also: tuple[str, str | Path] | None = None) -> int:
    """routes.json for the router: each managed prefix's launch command,
    whether its Wine can take the sign-in, and which is the Default. `also`
    adds a prefix the registry does not list (an AppImage install making
    itself the Default); such a prefix stays listed while it is the Default.
    Returns how many prefixes can take the sign-in."""
    entries = [(e["name"], Path(e["path"]).expanduser()) for e in registry.Registry().entries]
    if also is None:
        also = _unlisted_default(entries)
    if also and all(p != Path(also[1]).expanduser() for _, p in entries):
        entries.append((also[0], Path(also[1]).expanduser()))
    routes = []
    for name, path in entries:
        try:
            command, _ = launch_command(path)
            takes = sign_in_supported(path)
        except OSError:                     # Affinity not installed there, or gone
            continue
        routes.append({"name": name, "path": str(path), "argv": command.argv,
                       "env": command.env, "sign_in": takes})
    default_name = current()
    default = next((r["path"] for r in routes if r["name"] == default_name), None)
    folder = router_dir()
    folder.mkdir(parents=True, exist_ok=True)
    tmp = folder / (ROUTES + ".new")
    tmp.write_text(json.dumps({"default": default, "prefixes": routes}, indent=1) + "\n")
    tmp.replace(folder / ROUTES)
    return sum(1 for r in routes if r["sign_in"])


def _unlisted_default(entries: list[tuple[str, Path]]) -> tuple[str, str] | None:
    """The Default, from the routes written last, when the registry does not
    list its prefix (an AppImage install that made itself the Default)."""
    try:
        old = json.loads((router_dir() / ROUTES).read_text())
        path = old.get("default")
        route = next(r for r in old.get("prefixes", []) if r.get("path") == path)
    except (OSError, ValueError, AttributeError, StopIteration):
        return None
    if not path or any(p == Path(path).expanduser() for _, p in entries):
        return None
    return (str(route.get("name") or path), str(path))


# The handler's command: the router, when it and python3 are there; else a
# notification. The entry outlives the router (the manager's directory
# deleted, python3 removed or moved), and the desktop would otherwise run a
# file that is not there, fail without a word, and leave Affinity waiting on
# its sign-in window. $0 is the router, $1 python3, $2 the link.
ROUTER_FALLBACK = (
    'if [ -f "$0" ] && [ -x "$1" ]; then exec "$1" -I "$0" "$2"; fi; '
    'exec notify-send --app-name="Affinity on Linux Manager" "Affinity sign-in" '
    '"The Affinity on Linux Manager\'s sign-in handler is missing, so this sign-in '
    'cannot reach Affinity. Open the manager once to put it back, then sign in again '
    'in Affinity."')


def _router_entry() -> list[str]:
    python = shutil.which("python3") or sys.executable
    argv = ("/bin/sh", "-c", ROUTER_FALLBACK, str(router_dir() / ROUTER), python)
    return [
        "[Desktop Entry]",
        "Type=Application",
        "Name=Affinity sign-in",
        "Comment=Hands the Canva sign-in to the Affinity that asked for it",
        "Exec=" + " ".join(desktopentry.exec_quote(a) for a in argv) + " %u",
        f"MimeType={URL_SCHEME};",
        "NoDisplay=true",
        "Terminal=false",
        f"{desktopentry.SIGNIN_MARKER}=router",
    ]


def _write_url_handler(notes: list[str]) -> None:
    """The affinity:// handler is the router (signinroute), which sends the
    link to the Affinity that asked for it. It belongs to no prefix."""
    install_router()
    _set_aside(url_handler(), notes)
    _write(url_handler(), _router_entry())


def query_default(mime: str) -> str | None:
    """The desktop entry the desktop opens a type with: its file name, "" for
    none, or None when xdg-mime cannot say. Without xdg-mime, the user's
    mimeapps.list says."""
    if shutil.which("xdg-mime") is None:
        return mimeapps_default(mime)
    try:
        result = subprocess.run(["xdg-mime", "query", "default", mime],
                                capture_output=True, text=True, timeout=30, check=False)
    except (OSError, subprocess.SubprocessError):
        return None
    return result.stdout.strip() if result.returncode == 0 else None


def _entry_file(name: str) -> Path | None:
    """A desktop entry's file, looked for where the desktop looks."""
    dirs = [desktopentry.applications_dir()]
    data_dirs = os.environ.get("XDG_DATA_DIRS", "").strip() or "/usr/local/share:/usr/share"
    dirs += [Path(d) / "applications" for d in data_dirs.split(":") if d]
    return next((d / name for d in dirs if (d / name).is_file()), None)


def claim_sign_in(name: str, path, query=None) -> list[str]:
    """Make sure the Canva sign-in can come back to Affinity in this prefix.
    Called before Affinity starts there; returns notes, empty when nothing
    changed. Raises FileNotFoundError when Affinity is not installed there.

    The sign-in ends with the browser handing Affinity an affinity:// link.
    That used to go to the Default prefix only, and a prefix becomes the
    Default without asking only when there is no Affinity menu entry at all.
    On iosephus (2026-12-10) the entry came from the older installer, which
    never registered the link, so signing in in a new prefix went nowhere; and
    with a Default, signing in anywhere else went to the Default.

    The router takes the link unless somebody else's handler works: when
    there is none, when its file or its prefix is gone, or when it is one the
    manager wrote for a single prefix before there was a router. A working
    handler of somebody else's is left alone: Make Default asks first."""
    handler = (query or query_default)(URL_SCHEME)
    if handler is None:
        return []                           # xdg-mime cannot say: change nothing on a guess
    file = _entry_file(handler) if handler else None
    if file is not None and _marker(file, desktopentry.SIGNIN_MARKER) is not None:
        install_router()                    # the router already: put it back if it is gone,
        write_routes()                      # bring it up to date, and its routes too
        return []
    if file is not None and not _managers(file) and _works(file):
        return []                           # somebody else's, and it works
    return take_sign_in(name, path)


def _managers(file: Path) -> bool:
    return any(_marker(file, key) is not None for key in
               (DEFAULT_MARKER, desktopentry.MARKER, desktopentry.SIGNIN_MARKER))


# Wine's menu builder writes this for a prefix whose Affinity registered
# affinity://. It runs `wine start`, which crashes on the long sign-in link,
# so it never counts as a working handler, and the router's taking the link
# sets it aside (R7; the old installer deleted it).
WINE_PROTOCOL_ENTRY = "wine-protocol-affinity.desktop"


def _works(file: Path) -> bool:
    if file.name.startswith("wine-protocol-"):
        return False
    target = launched_prefix(file)
    return target is None or Path(target).expanduser().is_dir()


def sign_in_elsewhere(query=None) -> str | None:
    """Who has the Canva sign-in instead of the manager, in words: a working
    handler somebody else wrote (an older installer, an AppImage on its own).
    None when the manager has it, nobody has it, or xdg-mime cannot say."""
    handler = (query or query_default)(URL_SCHEME)
    file = _entry_file(handler) if handler else None
    if file is None or _managers(file) or not _works(file):
        return None
    target = launched_prefix(file)
    return f"the Affinity in {target}" if target else f"another program ({handler})"


def take_sign_in(name: str, path) -> list[str]:
    """Make the router the affinity:// handler, whoever had it: claim_sign_in
    when nobody had it, or on the user's say when somebody else did (their
    file is kept aside, not deleted). Returns notes, empty when this prefix's
    Wine cannot take the sign-in."""
    if not sign_in_supported(Path(path).expanduser()):
        return []
    notes: list[str] = []
    desktopentry.applications_dir().mkdir(parents=True, exist_ok=True)
    write_routes()
    _write_url_handler(notes)
    _set_aside(desktopentry.applications_dir() / WINE_PROTOCOL_ENTRY, notes)
    problem = xdg_mime_default(URL_HANDLER, URL_SCHEME)
    desktopentry.refresh_menu()
    notes.append(f"Could not set a default: {problem}" if problem else
                 f"The Canva sign-in now comes back to whichever Affinity asked for it, "
                 f"{name} included")
    return notes


def install_document_definitions() -> list[str]:
    """Make sure the desktop knows the Affinity document types and can make
    thumbnails of them. Returns problems, for the notes.

    Run with every Default: a default handler for application/af means
    nothing to a file manager that has never heard of the type."""
    from . import documenttypes

    return documenttypes.install()


def apply(p: DefaultPlan, definitions=None) -> list[str]:
    """Make the prefix in the plan the Default. Returns notes for the user.

    `definitions` installs the document types and thumbnailer instead of the
    manager's own copies: an AppImage install carries its own."""
    command, takes_files = launch_command(p.to_path)
    lay_icon(p.to_path)
    notes: list[str] = (definitions or install_document_definitions)()
    apps = desktopentry.applications_dir()
    apps.mkdir(parents=True, exist_ok=True)
    markers = [f"{DEFAULT_MARKER}={p.to_name}", f"{desktopentry.MARKER}={p.to_name}"]

    _set_aside(main_entry(), notes)
    lines = [
        "[Desktop Entry]",
        "Type=Application",
        "Name=Affinity",
        f"Comment=Default Affinity: {p.to_name}",
        f"Exec={_exec(command, '%F' if takes_files else '')}",
        f"Path={p.to_path}",
        "Terminal=false",
        "Categories=Graphics;2DGraphics;RasterGraphics;VectorGraphics;",
        "StartupNotify=true",
        "StartupWMClass=affinity.exe",
    ]
    icon = desktopentry.find_icon()
    if icon:
        lines.insert(4, f"Icon={icon}")
    if takes_files:
        lines.append("MimeType=" + "".join(f"{t};" for t in DOCUMENT_TYPES))
    _write(main_entry(), lines + markers)
    lay_desktop_copy(lines + markers, notes)

    if p.sign_in or router_installed():
        write_routes(also=(p.to_name, p.to_path))      # it may be one the registry does not list
    if p.sign_in:
        _write_url_handler(notes)

    problems = []
    if takes_files:
        problems += [e for t in DOCUMENT_TYPES if (e := xdg_mime_default(MAIN, t))]
    else:
        notes.append(f"{p.to_name} has no affinity-on-linux.exe, so double-clicked "
                     "documents are not handed to it; its Launcher row's Install adds it.")
    if p.sign_in:
        problem = xdg_mime_default(URL_HANDLER, URL_SCHEME)
        if problem:
            problems.append(problem)
    notes += [f"Could not set a default: {x}" for x in problems]
    desktopentry.refresh_menu()
    return notes


# ── a named entry per prefix ─────────────────────────────────────────────────

def menu_name(prefix_name: str) -> str:
    return f"Affinity — {prefix_name}"


def has_menu_entry(prefix_name: str) -> bool:
    return desktopentry.entry_path(prefix_name, MENU_LABEL).is_file()


def lay_icon(path) -> None:
    """Affinity's icon from this prefix's own Affinity.exe, when the system
    has none yet (R25). Never in the way of writing the entry."""
    try:
        exeicon.install_from(path)
    except OSError:
        pass


def add_menu_entry(prefix_name: str, path) -> Path:
    """A launcher named after the prefix. It does not take document types."""
    lay_icon(path)
    command, _ = launch_command(path)
    return desktopentry.write(prefix_name, command, name=menu_name(prefix_name),
                              comment=f"Affinity in the {prefix_name} prefix")


def refresh_entries(prefix_name: str, path) -> list[str]:
    """Rewrite the entries that launch this prefix, after something its
    launch command carries changed (the renderer, the GPU): its own menu
    entry if it has one, and the Default's if it is the Default."""
    notes = []
    if has_menu_entry(prefix_name):
        add_menu_entry(prefix_name, path)
        notes.append(f"Its menu entry ({menu_name(prefix_name)}) was rewritten to match.")
    if current() == prefix_name:
        apply(plan(prefix_name, path), definitions=list)
        notes.append("The Default's menu entry was rewritten to match.")
    return notes


def remove_menu_entry(prefix_name: str) -> bool:
    command = commands.Command("Menu", MENU_LABEL, "", ["true"])
    return desktopentry.remove(prefix_name, command)

