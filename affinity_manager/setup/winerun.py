"""Running Wine programs against a prefix: winetricks, winecfg, wineboot.

What is carried over from the old installer, each one learned the hard way:

- The prefix's C:\\windows\\temp must be the lower-case "temp". A "Temp" beside
  it is what Wine opens, while winetricks writes its .reg files into "temp",
  and every winetricks registry change then fails with "file not found"
  (vcrun2022's overrides, renderer=vulkan). A stray copy is folded back.
- Wine's menu builder is off in the environment *and* in the registry:
  winetricks replaces WINEDLLOVERRIDES outright for the .NET installers, and
  those would otherwise write wine-extension-*.desktop files and claim the
  affinity:// sign-in callback.
- Every verb starts from a quiet prefix: leftovers from the previous one are
  what make Windows Installer queue and hang.
- The .NET verbs run without --force, so a verb winetricks can see is done is
  skipped rather than re-running the chain where Wine wedges (the 64-bit
  ngen.exe that never returns).
- One retry after a failure, from a quiet prefix. A hard limit of 45 minutes
  per run; the old installer's finer stall detection (CPU and file activity)
  is not carried yet.
"""

from __future__ import annotations

import os
import shutil
import subprocess
from collections.abc import Callable
from pathlib import Path

from .. import liveness, regfile
from . import store
from .engine import Context, InstallError

HARD_LIMIT = 2700
NO_FORCE = {"dotnet20", "dotnet20sp1", "dotnet30", "dotnet30sp1", "dotnet35", "dotnet35sp1",
            "dotnet40", "dotnet45", "dotnet471", "dotnet472", "dotnet48"}
LOG_NAME = "aolm-wine.log"


def wine_dir(prefix: Path) -> Path:
    link = store.wine_link(prefix)
    target = link.resolve() if link is not None else None
    if target is None or not (target / "bin" / "wine").is_file():
        raise InstallError("This prefix has no working Wine yet; set up Wine first.")
    return target


def env(prefix: Path, wine: Path) -> dict[str, str]:
    e = dict(os.environ)
    e.update(WINEPREFIX=str(prefix), WINEDEBUG="-all",
             WINE=str(wine / "bin" / "wine"), WINESERVER=str(wine / "bin" / "wineserver"),
             PATH=f"{wine / 'bin'}:{e.get('PATH', '')}",
             WINEDLLOVERRIDES="winemenubuilder.exe=d",
             WINETRICKS_GUI="none", W_OPT_UNATTENDED="1")
    e.pop("WINEARCH", None)
    return e


def temp_dir(prefix: Path) -> Path:
    windows = Path(prefix) / "drive_c" / "windows"
    temp = windows / "temp"
    temp.mkdir(parents=True, exist_ok=True)
    for other in list(windows.iterdir()):
        if other.name.lower() != "temp" or other.name == "temp" or not other.is_dir():
            continue
        if other.samefile(temp):        # a case-insensitive filesystem: one folder
            continue
        for item in list(other.iterdir()):
            if not (temp / item.name).exists():
                shutil.move(str(item), str(temp / item.name))
        shutil.rmtree(other, ignore_errors=True)
    return temp


def menu_builder_off(prefix: Path) -> None:
    """The registry half (the environment half is in env()). Written with
    Wine stopped, so the wineserver cannot write over it."""
    reg = Path(prefix) / "user.reg"
    if reg.is_file():
        regfile.set_values(reg, r"Software\\Wine\\DllOverrides",
                           {'"winemenubuilder.exe"': '"winemenubuilder.exe"=""'})


Runner = Callable[..., object]


def _runner(ctx: Context) -> Runner:
    run = ctx.options.get("run")
    return run if callable(run) else subprocess.run


def _log_file(prefix: Path):
    return open(Path(prefix) / LOG_NAME, "a", encoding="utf-8")


def run(ctx: Context, argv: list[str], *, timeout: int = HARD_LIMIT) -> bool:
    """One Wine program, its output appended to the prefix's aolm-wine.log.
    True when it exited 0."""
    wine = wine_dir(ctx.prefix)
    with _log_file(ctx.prefix) as log:
        log.write(f"\n$ {' '.join(argv)}\n")
        log.flush()
        try:
            result = _runner(ctx)(argv, env=env(ctx.prefix, wine), timeout=timeout,
                                  stdout=log, stderr=subprocess.STDOUT, check=False)
        except subprocess.TimeoutExpired:
            log.write(f"(stopped after {timeout} s)\n")
            stop(ctx)
            return False
        except OSError as exc:
            log.write(f"(could not start: {exc})\n")
            return False
    return getattr(result, "returncode", 0) == 0


def stop(ctx: Context) -> None:
    """End everything Wine is doing in the prefix, and wait for it."""
    wine = wine_dir(ctx.prefix)
    server = str(wine / "bin" / "wineserver")
    for args in (["-k"], ["-w"]):
        try:
            _runner(ctx)([server, *args], env=env(ctx.prefix, wine), timeout=120,
                         stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, check=False)
        except (OSError, subprocess.SubprocessError):
            pass


def stop_unless_affinity(ctx: Context, what: str) -> None:
    """stop(), unless Affinity has been started in the prefix meanwhile.

    A verb can run for minutes, and the menu entry starts Affinity in the
    same prefix: ending Wine between verbs, after one, or before a retry
    would end that Affinity too, unsaved work and all. Stop the step and
    say so instead."""
    if liveness.scan(ctx.prefix).state == liveness.RUNNING:
        raise InstallError(f"Affinity was started in this prefix while {what} was running. "
                           "Ending Wine now would close it too, so setup stopped here. Close "
                           "Affinity, then run this step again.")
    stop(ctx)


def winetricks(ctx: Context, verb: str, script: Path) -> None:
    """One winetricks verb, from a quiet prefix, retried once."""
    temp_dir(ctx.prefix)
    what = f"winetricks {verb}"
    stop_unless_affinity(ctx, what)
    menu_builder_off(ctx.prefix)
    argv = ["bash", str(script), "--unattended", "--no-isolate", "--optout"]
    if verb.split("=", 1)[0] not in NO_FORCE:
        argv.append("--force")
    argv.append(verb)
    ctx.log(f"Running winetricks {verb} (this can take several minutes)")
    if run(ctx, argv):
        stop_unless_affinity(ctx, what)
        return
    ctx.log(f"winetricks {verb} failed; trying once more")
    stop_unless_affinity(ctx, what)
    if run(ctx, argv):
        stop_unless_affinity(ctx, what)
        return
    stop_unless_affinity(ctx, what)
    raise InstallError(f"winetricks {verb} failed twice. The details are in {LOG_NAME} "
                       "in the prefix folder.")


def wine_program(ctx: Context, *args: str, allow_failure: bool = False,
                 timeout: int = 1200) -> None:
    """A Wine program from a quiet prefix, everything it left running ended
    afterwards. allow_failure is for setups whose exit code means nothing
    (the caller checks what they installed instead)."""
    wine = wine_dir(ctx.prefix)
    stop(ctx)
    ok = run(ctx, [str(wine / "bin" / "wine"), *args], timeout=timeout)
    stop(ctx)
    if not ok and not allow_failure:
        raise InstallError(f"wine {' '.join(args)} failed; see {LOG_NAME} in the prefix folder.")
