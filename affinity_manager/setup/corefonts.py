"""The core fonts installed directly, not through winetricks (queue R12,
decision 5: "the fonts (installed directly)").

Each of Microsoft's original installers comes from our release mirror first,
then from where winetricks gets it (the corefonts repository, SourceForge
for Tahoma), and is checked against the catalog's SHA-256 either way.
cabextract takes the .ttf files out of it into C:\\windows\\Fonts; the fonts
check then registers them, as it does any font file it finds. winetricks
waits for Wine to shut down after each font family and runs regedit twice
per name (about 90 s for corefonts, measured by the old installer); this
needs no Wine at all.

When it cannot (no cabextract, or a file to be had from neither place) the
caller falls back to winetricks, which is where the fonts came from before.
"""

from __future__ import annotations

import shutil
import subprocess
import tempfile
from pathlib import Path

from . import store
from .catalog import FontPackage
from .engine import Context


class Unavailable(RuntimeError):
    """Said in the log; the caller falls back to winetricks."""


def _fetch(ctx: Context, pkg: FontPackage) -> Path:
    fetch = ctx.options.get("fetch")
    problems = []
    for where, url in (("the mirror", pkg.mirror), ("its origin", pkg.origin)):
        try:
            art = pkg.artifact(url)
            return store.download(art, fetch=fetch) if callable(fetch) else store.download(art)
        except store.StoreError as exc:
            problems.append(f"{where}: {exc}")
    raise Unavailable(f"{pkg.file} could not be had ({'; '.join(problems)})")


def install(ctx: Context, packages: tuple[FontPackage, ...], fonts_dir: Path) -> list[str]:
    """Put every package's fonts into fonts_dir. Returns the .ttf names put
    there. Raises Unavailable, having added only whole packages' files."""
    which = ctx.options.get("which")
    cabextract = (which if callable(which) else shutil.which)("cabextract")
    if not cabextract:
        raise Unavailable("cabextract is not installed")
    run = ctx.options.get("run")
    runner = run if callable(run) else subprocess.run
    fonts_dir.mkdir(parents=True, exist_ok=True)
    placed: list[str] = []
    for pkg in packages:
        download = _fetch(ctx, pkg)
        with tempfile.TemporaryDirectory(prefix="aolm-fonts-") as work:
            try:
                runner([str(cabextract), "-q", "-L", "-d", work, str(download)],
                       capture_output=True, timeout=120, check=True)
            except (OSError, subprocess.SubprocessError) as exc:
                raise Unavailable(f"cabextract could not unpack {pkg.file}: {exc}") from exc
            found = {p.name.lower(): p for p in Path(work).rglob("*") if p.is_file()}
            missing = [f for f in pkg.fonts if f not in found]
            if missing:
                raise Unavailable(f"{pkg.file} does not hold {', '.join(missing)}")
            for name in pkg.fonts:
                for old in fonts_dir.iterdir():          # Arial.TTF beside arial.ttf
                    if old.name.lower() == name and old.name != name:
                        old.unlink()
                shutil.copyfile(found[name], fonts_dir / name)
                placed.append(name)
    return placed


def record(prefix: Path, packages: tuple[FontPackage, ...]) -> None:
    """winetricks.log, so winetricks (and anything reading its log) sees the
    fonts as installed, as the old installer did."""
    verbs = list(dict.fromkeys(p.verb for p in packages))
    if any(p.verb != "tahoma" for p in packages):
        verbs.append("corefonts")
    log = prefix / "winetricks.log"
    have = set(log.read_text(errors="replace").split()) if log.is_file() else set()
    with open(log, "a", encoding="utf-8") as out:
        for verb in verbs:
            if verb not in have:
                out.write(verb + "\n")
