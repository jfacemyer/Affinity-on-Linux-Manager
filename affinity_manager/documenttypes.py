"""The Affinity document types, and thumbnails of them, for the desktop.

What .af, .afphoto, .afdesign and .afpub files are is the same whichever
prefix opens them, and a thumbnail comes from the document itself, with no
Wine and no prefix involved. So these are written once for the user, not
per prefix: without them a file manager does not recognise an Affinity
document at all -- no type, no thumbnail -- and a default handler set for
application/af has nothing to apply to.

The files ship with the manager (affinity_manager/mime). The thumbnailer is
the freedesktop format, which Dolphin, Nautilus, Nemo, Caja and Thunar all
read; its one Exec= line copies out the preview PNG every Affinity document
stores after a "Thmb" tag. It is inline rather than a script beside it,
because GNOME runs thumbnailers in a bubblewrap sandbox that shows them only
/usr and the file being read.
"""

from __future__ import annotations

import os
import re
import shutil
import subprocess
from pathlib import Path

SOURCE = Path(__file__).resolve().parent / "mime"
THUMBNAILER = "affinity-on-linux.thumbnailer"
TYPES = ("x-wine-extension-af.xml", "x-wine-extension-afphoto.xml",
         "x-wine-extension-afdesign.xml", "x-wine-extension-afpub.xml")
# KIO's id for the thumbnailer: the .thumbnailer file's name.
DOLPHIN_PREVIEW_ID = "affinity-on-linux"


def data_home() -> Path:
    base = os.environ.get("XDG_DATA_HOME", "").strip()
    return Path(base).expanduser() if base else Path.home() / ".local" / "share"


def _put(source: Path, dest: Path) -> None:
    """Copy under a temporary name and rename, so a reader never sees half."""
    partial = dest.with_name(dest.name + ".part")
    shutil.copyfile(source, partial)
    os.replace(partial, dest)


def dolphin_hint(config_home: Path | None = None) -> str | None:
    """What to tell a Dolphin user whose previews will skip Affinity files.

    Dolphin turns a new thumbnailer on by itself only until its preview
    settings have been saved once. After that, dolphinrc lists the enabled
    ones, and a thumbnailer installed later stays off until ticked."""
    if config_home is None:
        base = os.environ.get("XDG_CONFIG_HOME", "").strip()
        config_home = Path(base).expanduser() if base else Path.home() / ".config"
    try:
        text = (config_home / "dolphinrc").read_text(errors="replace")
    except OSError:
        return None
    section = re.search(r"^\[PreviewSettings\]\s*$(.*?)(?=^\[|\Z)", text, re.MULTILINE | re.DOTALL)
    plugins = section and re.search(r"^Plugins=(.*)$", section.group(1), re.MULTILINE)
    if not plugins or DOLPHIN_PREVIEW_ID in [p.strip() for p in plugins.group(1).split(",")]:
        return None
    return ("Dolphin will not show Affinity thumbnails until you turn them on: "
            "Configure Dolphin > Interface > Previews, tick \"Affinity File\", "
            "then close every Dolphin window and open it again.")


def install(share: Path | None = None) -> list[str]:
    """Write the document types and the thumbnailer, then rebuild the MIME
    database. Returns problems, for the notes; never raises."""
    share = share or data_home()
    packages, thumbnailers = share / "mime" / "packages", share / "thumbnailers"
    try:
        packages.mkdir(parents=True, exist_ok=True)
        thumbnailers.mkdir(parents=True, exist_ok=True)
        _put(SOURCE / THUMBNAILER, thumbnailers / THUMBNAILER)
        for name in TYPES:
            # Under a name winemenubuilder never writes: it puts
            # x-wine-extension-<ext>.xml in this same folder for every
            # association a prefix registers, and sharing its names means one
            # of us overwrites the other. Only the type inside matters.
            dest = packages / f"affinity-{name}"
            _put(SOURCE / name, dest)
            # A copy written under the old, shared name now declares the same
            # type twice; drop it when it is ours, so the two cannot disagree.
            old = packages / name
            if old.is_file() and old.read_bytes() == dest.read_bytes():
                old.unlink()
    except OSError as exc:
        return [f"Could not install the Affinity document types: {exc}"]
    problems = []
    hint = dolphin_hint()
    if hint:
        problems.append(hint)
    try:
        result = subprocess.run(["update-mime-database", str(share / "mime")],
                                capture_output=True, text=True, timeout=120, check=False)
    except (OSError, subprocess.TimeoutExpired) as exc:
        problems.append(f"update-mime-database could not run: {exc}")
        return problems
    if result.returncode != 0:
        err = result.stderr.strip().splitlines()
        problems.append(f"update-mime-database exited {result.returncode}"
                        + (f": {err[-1]}" if err else ""))
    return problems
