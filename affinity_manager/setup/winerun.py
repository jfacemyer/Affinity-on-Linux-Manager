"""Running Wine programs against a prefix: winetricks, winecfg, wineboot.

What is carried over from the old installer, each one learned the hard way:

- The prefix's C:\\windows\\temp must be the lower-case "temp". A "Temp" beside
  it is what Wine opens, while winetricks writes its .reg files into "temp",
  and every winetricks registry change then fails with "file not found"
  (.NET's mscoree override, renderer=vulkan). A stray copy is folded back.
- Wine's menu builder is off in the environment *and* in the registry:
  winetricks replaces WINEDLLOVERRIDES outright for the .NET installers, and
  those would otherwise write wine-extension-*.desktop files and claim the
  affinity:// sign-in callback.
- Every verb starts from a quiet prefix: leftovers from the previous one are
  what make Windows Installer queue and hang.
- The .NET verbs run without --force, so a verb winetricks can see is done is
  skipped rather than re-running the chain where Wine wedges (the 64-bit
  ngen.exe that never returns).
- Runs nobody types into have no input method (XMODIFIERS=@im=none). An X
  input method such as fcitx5 makes every Wine thread do a handshake with it
  as the thread starts; one vc_redist run hung at exactly that point
  (docs: the install-stalls notes, I1). Installers have no use for one;
  winecfg and the Winetricks window, which someone may type into, keep it.
- One retry after a failure, from a quiet prefix. A run that has stopped
  doing anything is taken to be stuck and stopped after a few minutes
  (stallwatch), and the retry runs it again; a hard limit of 45 minutes per
  run stays as the backstop.
"""

from __future__ import annotations

import contextlib
import os
import shutil
import subprocess
import time
from collections.abc import Callable
from pathlib import Path

from .. import hosttools, liveness, regfile
from . import stallwatch, store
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


def env(prefix: Path, wine: Path, unattended: bool = False) -> dict[str, str]:
    e = dict(os.environ)
    if unattended:
        e["XMODIFIERS"] = "@im=none"
    e.update(WINEPREFIX=str(prefix), WINEDEBUG="-all",
             WINE=str(wine / "bin" / "wine"), WINESERVER=str(wine / "bin" / "wineserver"),
             PATH=f"{wine / 'bin'}:{e.get('PATH', '')}",
             WINEDLLOVERRIDES="winemenubuilder.exe=d",
             WINETRICKS_GUI="none", W_OPT_UNATTENDED="1",
             # No "The Wine configuration is being updated" window over the
             # manager when a step's Wine start updates the prefix (patch 0148).
             WINEBOOT_HIDE_DIALOG="1")
    e.pop("WINEARCH", None)
    # winetricks reads only W_CACHE: name the cache the manager looks in
    # (WINETRICKS_DIR's, when that is how the user set it), so a download
    # is not made twice and the stall watch sees it (R7).
    from .. import managerfiles
    e["W_CACHE"] = str(managerfiles.winetricks_cache())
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


def run(ctx: Context, argv: list[str], *, timeout: int = HARD_LIMIT, watch: bool = True,
        extra: tuple[Path, ...] = (), count_compiler: bool = False, what: str = "") -> bool:
    """One Wine program, its output appended to the prefix's aolm-wine.log.
    True when it exited 0.

    With watch (for runs nobody has to click anything in), a run that does
    nothing for stallwatch's limit is stopped as stuck: False. extra are
    more places whose changes count as activity (winetricks' download);
    count_compiler is for the .NET setups, which wait on .NET's compiler."""
    wine = wine_dir(ctx.prefix)
    with _log_file(ctx.prefix) as log:
        log.write(f"\n$ {' '.join(argv)}\n")
        log.flush()
        if watch and not callable(ctx.options.get("run")):
            return _watched(ctx, argv, env(ctx.prefix, wine, unattended=True), log, timeout,
                            (Path(ctx.prefix) / LOG_NAME, *extra), count_compiler,
                            what or Path(argv[0]).name)
        try:
            result = _runner(ctx)(argv, env=env(ctx.prefix, wine, unattended=watch), timeout=timeout,
                                  stdout=log, stderr=subprocess.STDOUT, check=False)
        except subprocess.TimeoutExpired:
            log.write(f"(stopped after {timeout} s)\n")
            stop(ctx)
            return False
        except OSError as exc:
            log.write(f"(could not start: {exc})\n")
            return False
    return getattr(result, "returncode", 0) == 0


def _watched(ctx: Context, argv: list[str], environ: dict[str, str], log, timeout: int,
             extra: tuple[Path, ...], count_compiler: bool, what: str) -> bool:
    try:
        proc = subprocess.Popen(argv, env=environ, stdout=log, stderr=subprocess.STDOUT,
                                start_new_session=True)
    except OSError as exc:
        log.write(f"(could not start: {exc})\n")
        return False
    try:
        return _watch(ctx, proc, log, timeout, extra, count_compiler, what)
    except BaseException:
        # The run has a session of its own, so nothing else would ever stop
        # it: whatever went wrong here (a /proc read, the window's callbacks,
        # Ctrl+C), it must not go on changing the prefix behind the retry.
        with contextlib.suppress(OSError, ValueError):
            stallwatch.end_step(ctx.prefix)
        _reap(proc)
        raise


def _watch(ctx: Context, proc: subprocess.Popen, log, timeout: int,
           extra: tuple[Path, ...], count_compiler: bool, what: str) -> bool:
    watch = stallwatch.Watch()
    started = time.monotonic()
    while True:
        try:
            return proc.wait(timeout=stallwatch.PROBE_EVERY) == 0
        except subprocess.TimeoutExpired:
            pass
        if time.monotonic() - started >= timeout:
            log.write(f"(stopped after {timeout} s)\n")
            log.flush()
            stallwatch.end_step(ctx.prefix)
            _reap(proc)
            return False
        try:
            sample = stallwatch.sample(ctx.prefix, extra, count_compiler=count_compiler)
        except (OSError, ValueError):
            continue
        verdict = watch.update(sample)
        name = ", ".join(sample.programs) or what
        if verdict == stallwatch.WARN:
            ctx.note(f"{name} has done nothing for {int(watch.idle // 60)} minutes. If that "
                     f"goes on, it is stopped at {int(watch.limit // 60)} minutes and run again.")
        elif verdict == stallwatch.STALLED:
            minutes = int(watch.idle // 60)
            log.write(f"(no activity for {int(watch.idle)} s: stopped as stuck. In the "
                      "prefix then:)\n" + "\n".join(stallwatch.snapshot(ctx.prefix)) + "\n")
            log.flush()
            ctx.log(f"{name} did nothing for {minutes} minutes, so it was taken to be stuck "
                    "and stopped")
            ctx.note("")
            stallwatch.end_step(ctx.prefix)
            _reap(proc)
            return False


def _reap(proc: subprocess.Popen) -> None:
    """The run's own process group, which ending the prefix's programs may
    have missed (a host tool winetricks was running)."""
    import signal
    for sig in (signal.SIGTERM, signal.SIGKILL):
        try:
            os.killpg(proc.pid, sig)
        except OSError:
            pass
        try:
            proc.wait(timeout=5)
            return
        except subprocess.TimeoutExpired:
            continue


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


# winetricks verbs the manager never runs, whoever asks (decision 5's
# never-list). crypt32 puts Microsoft's crypt32.dll in with a native-first
# override; it cannot check a certificate chain against Wine's registry
# stores, so every HTTPS handshake fails (12157): the Canva sign-in, update
# checks and Help. The crypt32 row repairs prefixes where it once ran.
NEVER = {"crypt32": "it breaks HTTPS in the prefix (the Canva sign-in, update checks, Help)"}


def winetricks(ctx: Context, verb: str, script: Path,
               installed: Callable[[], bool] | None = None) -> None:
    """One winetricks verb, from a quiet prefix, retried once. installed,
    when given, says whether what the verb puts in is there: a verb that
    fails with it there counts as done, with no second run (dotnet48's setup
    can report an error after installing .NET, queue O5), and so does one
    that fails twice with it there (the old installer counted it done too,
    R2)."""
    name = verb.split("=", 1)[0].strip().lower()
    if name in NEVER:
        raise InstallError(f"winetricks {verb} is never run: {NEVER[name]}.")
    hosttools.require(hosttools.FOR_WINETRICKS, InstallError)
    temp_dir(ctx.prefix)
    what = f"winetricks {verb}"
    stop_unless_affinity(ctx, what)
    menu_builder_off(ctx.prefix)
    argv = ["bash", str(script), "--unattended", "--no-isolate", "--optout"]
    if verb.split("=", 1)[0] not in NO_FORCE:
        argv.append("--force")
    argv.append(verb)
    ctx.log(f"Running winetricks {verb} (this can take several minutes)")
    # winetricks' download of the verb's files counts as activity.
    from .. import managerfiles
    cache = managerfiles.winetricks_cache()
    download = cache / verb.split("=", 1)[0]

    def attempt() -> bool:
        return run(ctx, argv, extra=(download,), count_compiler=verb.startswith("dotnet"),
                   what=what)
    if attempt():
        stop_unless_affinity(ctx, what)
        return
    stop_unless_affinity(ctx, what)
    if installed is not None and installed():
        ctx.log(f"winetricks {verb} reported a problem, but what it installs is there")
        return
    ctx.log(f"winetricks {verb} failed; trying once more")
    if attempt():
        stop_unless_affinity(ctx, what)
        return
    stop_unless_affinity(ctx, what)
    if installed is not None and installed():
        ctx.log(f"winetricks {verb} reported a failure twice, but what it installs is in the "
                "prefix, so it counts as done")
        return
    raise InstallError(f"winetricks {verb} failed twice. The details are in {LOG_NAME} "
                       "in the prefix folder.")


def wine_program(ctx: Context, *args: str, allow_failure: bool = False,
                 timeout: int = 1200, watch: bool = True) -> None:
    """A Wine program from a quiet prefix, everything it left running ended
    afterwards. allow_failure is for setups whose exit code means nothing
    (the caller checks what they installed instead). watch=False for a
    program that waits for the user (Affinity's setup window)."""
    wine = wine_dir(ctx.prefix)
    # Checked here, at the moment Wine is ended, not only when the step
    # began: a download of minutes comes between, and a document opened from
    # the desktop starts Affinity outside the manager's lock. Ending Wine
    # then closed it, unsaved work and all (R78).
    what = Path(args[0]).name if args else "a Wine program"
    stop_unless_affinity(ctx, what)
    ok = run(ctx, [str(wine / "bin" / "wine"), *args], timeout=timeout, watch=watch)
    if liveness.scan(ctx.prefix).state == liveness.RUNNING:
        # Started meanwhile, or by the program itself (a setup's Launch
        # button): left running, and the next step that needs a quiet
        # prefix says so.
        ctx.log(f"Affinity is running in this prefix now; Wine was left running after {what}")
    else:
        stop(ctx)
    if not ok and not allow_failure:
        raise InstallError(f"wine {' '.join(args)} failed; see {LOG_NAME} in the prefix folder.")
