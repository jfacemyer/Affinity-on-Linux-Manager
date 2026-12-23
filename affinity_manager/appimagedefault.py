"""An AppImage install as the Default: what opens Affinity documents and takes
the Canva sign-in.

An AppImage on its own registers nothing, so on a machine with no other
install a double-clicked document opened nothing, file managers did not know
an Affinity document, and a Canva sign-in had no way back into Affinity. On
each start the AppImage now looks at who holds those jobs:

- nobody: it takes them, once, without asking. If they are later taken away
  by hand, it does not put them back; `--manage make-default` does.
- this install: the entries are rewritten when the AppImage file has moved,
  since they run it by its path.
- another install: it asks once whether to take them over, and remembers a
  "keep" until a different install holds them. The manager, or
  `--manage make-default`, changes it later. Kept or not, the AppImage gets
  a menu entry of its own, "Affinity — <name>", while another install is
  the Default: the menu's plain "Affinity" starts that one, and with no
  entry of its own the AppImage could only be started from its file
  (discussion #252). When the manager's sign-in router holds the Canva
  sign-in, the AppImage also lists itself with it (register_route), so
  signing in here works without its being the Default; the question says
  which of the two it is.

The entries are the manager's own Default entries (defaultentry), written by
the same code, so the manager reads an AppImage Default as one of its own and
can move it to any other prefix, and back. The document types and the
thumbnailer come from the image, which carries the installer's copies.
"""

from __future__ import annotations

import hashlib
import json
import shutil
import subprocess
from dataclasses import dataclass
from pathlib import Path

from . import appimage, defaultentry, desktopentry, registry, signinroute

NAME = "Affinity AppImage"   # what the manager calls ~/.affinity-appimage-wineprefix
KEPT = "default_kept"        # marker: the Default the user chose to keep
TAKEN = "default_taken"      # marker: this install has made itself the Default once
OWN_ENTRY = "menu_entry"     # marker: this install's own menu entry was written once
NOBODY, THIS, OTHER = "nobody", "this", "other"
MIME_DIR = "usr/share/affinity-manager/mime"
THUMBNAILER = "affinity-on-linux.thumbnailer"


@dataclass
class Holder:
    kind: str
    label: str = ""          # who, for the question; also what "keep" remembers
    by_manager: bool = False


def install_name(P) -> str:
    """The manager's name for this install, if it has one; else NAME."""
    P = Path(P).expanduser()
    try:
        data = json.loads(registry.registry_path().read_text())
        entries = data.get("prefixes", []) if isinstance(data, dict) else []
    except (OSError, ValueError):
        entries = []
    for e in entries:
        try:
            if isinstance(e, dict) and e.get("path") and \
                    Path(e["path"]).expanduser().resolve() == P.resolve():
                return str(e.get("name") or NAME)
        except OSError:
            continue
    return NAME


def holder(P) -> Holder:
    """Who opens Affinity documents and takes the sign-in now."""
    name = defaultentry.current()
    if name:
        if name == install_name(P):
            return Holder(THIS, name)
        return Holder(OTHER, name, by_manager=True)
    for entry in (defaultentry.main_entry(), defaultentry.url_handler()):
        # The manager's sign-in router holds the link for every install, not
        # for another one.
        if entry.is_file() and not (entry == defaultentry.url_handler()
                                    and defaultentry.is_router(entry)):
            where = defaultentry.launched_prefix(entry)
            return Holder(OTHER, f"the Affinity in {where}" if where else
                          f"another Affinity install ({entry.name})")
    return Holder(NOBODY)


def _data_home() -> Path:
    return desktopentry.applications_dir().parent


def install_definitions(image_root) -> list[str]:
    """The Affinity document types and the thumbnailer, from the image: the
    installer's own files, under the installer's names, so either one
    replaces the other's copy rather than adding a second. Problems, for the
    notes."""
    src = Path(image_root) / MIME_DIR
    if not src.is_dir():
        return ["This AppImage carries no Affinity document types."]
    share = _data_home()
    packages = share / "mime" / "packages"
    thumbnailers = share / "thumbnailers"
    try:
        packages.mkdir(parents=True, exist_ok=True)
        thumbnailers.mkdir(parents=True, exist_ok=True)
        for f in sorted(src.iterdir()):
            if f.name == THUMBNAILER:
                dest = thumbnailers / f.name
            elif f.suffix == ".xml":
                dest = packages / f"affinity-{f.name}"
            else:
                continue
            part = dest.with_name(dest.name + ".part")
            shutil.copyfile(f, part)
            part.replace(dest)
    except OSError as exc:
        return [f"The Affinity document types were not installed: {exc}"]
    update_mime(share / "mime")
    return []


def update_mime(mime_dir: Path) -> None:
    if shutil.which("update-mime-database"):
        try:
            subprocess.run(["update-mime-database", str(mime_dir)],
                           stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                           timeout=120, check=False)
        except (OSError, subprocess.TimeoutExpired):
            pass


def _icon(image_root) -> None:
    """The AppImage's own icon, under the name the entries look for, when the
    desktop has none: an AppImage-only machine has no installer to put one
    there."""
    if desktopentry.find_icon():
        return
    src = Path(image_root) / "affinity.svg"
    if not src.is_file():
        return
    dest = _data_home() / "icons" / "hicolor" / "scalable" / "apps" / "affinity.svg"
    try:
        dest.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(src, dest)
    except OSError:
        pass


def make_default(P, image_root) -> list[str]:
    """Make this install the Default. Notes for the user."""
    P = Path(P).expanduser()
    _icon(image_root)
    plan = defaultentry.plan(install_name(P), P)
    notes = defaultentry.apply(plan, definitions=lambda: install_definitions(image_root))
    _remove_own_entry(P)
    _mark(P, **{TAKEN: True, KEPT: None, OWN_ENTRY: None})
    return notes


def own_entry_path(P) -> Path:
    return desktopentry.entry_path(install_name(P), defaultentry.MENU_LABEL)


def own_entry(P, image_root, image_path) -> list[str]:
    """This install's own menu entry, for while another install is the
    Default. Written once; rewritten when the AppImage has moved, since it
    runs the AppImage by its path; not put back if somebody deleted it.
    Notes for the user."""
    P = Path(P).expanduser()
    path = own_entry_path(P)
    if path.is_file():
        if not desktopentry.is_ours(path):
            return []
        try:
            if image_path and str(image_path) in path.read_text(errors="replace"):
                return []
        except OSError:
            return []
    elif (appimage.read_marker(P) or {}).get(OWN_ENTRY):
        return []
    _icon(image_root)
    try:
        written = defaultentry.add_menu_entry(install_name(P), P)
    except (OSError, FileExistsError) as exc:
        return [f"No menu entry was made for this AppImage: {exc}"]
    _mark(P, **{OWN_ENTRY: True})
    return [(f"Added {defaultentry.menu_name(install_name(P))} to the application menu "
             f"({written.name})")]


def _remove_own_entry(P) -> None:
    """Once this install is the Default, the menu's "Affinity" starts it: the
    entry of its own that it wrote earlier would be a second one."""
    if not (appimage.read_marker(P) or {}).get(OWN_ENTRY):
        return
    try:
        defaultentry.remove_menu_entry(install_name(P))
    except (OSError, PermissionError):
        pass


def runs_image(image_path) -> bool:
    """Do this install's Default entries start this AppImage file?"""
    try:
        text = defaultentry.main_entry().read_text(errors="replace")
    except OSError:
        return False
    return bool(image_path) and str(image_path) in text


def _mark(P, **values) -> None:
    inst = appimage.inspect(P)
    if inst is None:
        return
    data = dict(inst.marker)
    for k, v in values.items():
        if v is None:
            data.pop(k, None)
        else:
            data[k] = v
    appimage.write_marker(P, None, inst.kind, base=data)


def router_holds_sign_in() -> bool:
    """Is the manager's sign-in router the affinity:// handler? Then it can
    bring a sign-in back to this install without its being the Default, once
    register_route has listed it."""
    entry = defaultentry.url_handler()
    return entry.is_file() and defaultentry.is_router(entry) and defaultentry.router_installed()


def route_file(P) -> Path:
    key = hashlib.sha1(str(Path(P).expanduser().resolve()).encode()).hexdigest()[:12]
    return defaultentry.router_dir() / signinroute.ROUTES_DIR / f"appimage-{key}.json"


def register_route(P) -> bool:
    """List this install with the manager's sign-in router (routes.d), so a
    Canva sign-in started here comes back here while another install is the
    Default. Rewritten on each start, since the route runs the AppImage by
    its path. True when written."""
    if not router_holds_sign_in():
        return False
    P = Path(P).expanduser()
    command, _ = defaultentry.launch_command(P)
    route = {"name": install_name(P), "path": str(P), "argv": [str(a) for a in command.argv],
             "env": command.env, "sign_in": defaultentry.sign_in_supported(P)}
    path = route_file(P)
    text = json.dumps(route, indent=1) + "\n"
    try:
        if path.is_file() and path.read_text() == text:
            return True
    except OSError:
        pass
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".new")
    tmp.write_text(text)
    tmp.replace(path)
    return True


def keep(P, h: Holder) -> None:
    """Remember "keep the current Default", until a different one holds it."""
    _mark(P, **{KEPT: h.label})


def what_to_do(P, image_path) -> tuple[str, Holder]:
    """'take' (silently), 'refresh', 'ask' or 'nothing', and who holds it."""
    h = holder(P)
    marker = appimage.read_marker(P) or {}
    if h.kind == THIS:
        return ("nothing" if runs_image(image_path) else "refresh"), h
    if h.kind == NOBODY:
        return ("nothing" if marker.get(TAKEN) else "take"), h
    return ("nothing" if marker.get(KEPT) == h.label else "ask"), h


QUESTION = (
    "Affinity documents you double-click go to {who}.\n\n"
    "Make this AppImage the default instead?\n\n{signin}\n\n"
    "{later}"
)
# The Canva sign-in, for the question: what choosing Keep costs.
SIGNIN_EITHER_WAY = ("Signing in to Canva works from this AppImage either way: the "
                     "Affinity on Linux Manager brings the sign-in back to whichever "
                     "Affinity asked for it.")
SIGNIN_ONLY_DEFAULT = ("If you keep {who}, signing in to Canva from this AppImage will not "
                       "finish: the browser hands the sign-in to {who}, not to this AppImage.")


def signin_note(h: Holder) -> str:
    return SIGNIN_EITHER_WAY if router_holds_sign_in() else SIGNIN_ONLY_DEFAULT.format(who=h.label)
LATER_MANAGER = ("The Affinity on Linux Manager set {who} as the default, and can "
                 "switch it at any time: Make Default.")
LATER_OTHER = "To change it later: Affinity.AppImage --manage make-default"
