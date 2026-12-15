"""Affinity's .NET code compiled to native images (queue O2, the old
installer's precompile_affinity).

Windows' .NET precompiles an installed application in the background; under
Wine nothing does, so Affinity compiles its own code as it runs, and the
first studio switch in a session took 1.3 to 1.4 s instead of 0.8 to 1.0 s
(measured with the old installer). ngen makes the images. They belong to
the Affinity they were made from: after an update .NET ignores them until
ngen runs again, so the row records the version it compiled and offers the
run again when Affinity changes.

Optional, like the document title: a new install makes the images, a
failure there is said and passed by, and Affinity runs the same without
them, only slower to warm up.
"""

from __future__ import annotations

from .. import probe, regfile
from . import checks, winerun
from .engine import Context, InstallError, State, Status

NGEN = "drive_c/windows/Microsoft.NET/Framework64/v4.0.30319/ngen.exe"
IMAGES = "drive_c/windows/assembly/NativeImages_v4.0.30319_64/Affinity"
MARK = "NativeImagesFor"           # the Affinity version ngen last compiled
TIMEOUT = 900


def images(prefix) -> list:
    folder = prefix / IMAGES
    return sorted(folder.glob("*/Affinity.ni.exe")) if folder.is_dir() else []


def _c_path(prefix, path) -> str:
    return "C:\\" + "\\".join(path.relative_to(prefix / "drive_c").parts)


class NativeImagesCheck(checks.Check):
    def status(self, ctx: Context) -> Status:
        exe = probe.affinity_dir(ctx.prefix) / "Affinity.exe"
        if not exe.is_file():
            return Status(State.OFF, "once Affinity is installed", action=False)
        if not (ctx.prefix / NGEN).is_file():
            return Status(State.OFF, ".NET's ngen is not in this prefix", action=False)
        made = images(ctx.prefix)
        if not made:
            return Status(State.OFF, "not precompiled: Affinity compiles its own code as it runs, "
                          "so the first studio switch in a session is slower")
        version = probe.affinity_version(ctx.prefix)
        recorded = checks._string(checks._reg(ctx.prefix, "user.reg", checks.MANAGER_KEY).get(MARK))
        if recorded is not None:
            stale = recorded != (version or "")
        else:       # made by the old installer, which kept no record: by date
            stale = max(p.stat().st_mtime for p in made) < exe.stat().st_mtime
        if stale:
            return Status(State.OUTDATED, "precompiled for an earlier Affinity, so .NET ignores "
                          "the images", available=version or "this Affinity")
        return Status(State.OK, f"precompiled for Affinity {version}" if version else "precompiled")

    def action_label(self, status: Status) -> str | None:
        return "Precompile" if status.state in (State.OFF, State.OUTDATED) else None

    def install(self, ctx: Context) -> None:
        checks.require_quiet(ctx.prefix)
        exe = probe.affinity_dir(ctx.prefix) / "Affinity.exe"
        if not exe.is_file() or not (ctx.prefix / NGEN).is_file():
            raise InstallError("Affinity and .NET's ngen must both be in the prefix first.")
        before = {p: p.stat().st_mtime for p in images(ctx.prefix)}
        ctx.log("Compiling Affinity's .NET code to native images (ngen), a minute or two")
        winerun.wine_program(ctx, _c_path(ctx.prefix, ctx.prefix / NGEN), "install",
                             _c_path(ctx.prefix, exe), allow_failure=True, timeout=TIMEOUT)
        after = {p: p.stat().st_mtime for p in images(ctx.prefix)}
        if not after or after == before:
            raise InstallError("ngen made no native images for Affinity; it runs the same "
                               f"without them, only slower to warm up. See {winerun.LOG_NAME}.")
        version = probe.affinity_version(ctx.prefix) or ""
        regfile.set_values(ctx.prefix / "user.reg", checks.MANAGER_KEY,
                           {f'"{MARK}"': f'"{MARK}"="{version}"'})
        ctx.log("Affinity's code is precompiled: it warms up faster")
