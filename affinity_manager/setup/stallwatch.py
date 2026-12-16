"""Telling a Wine program that is stuck from one that is only slow.

A Windows setup run by winetricks can hang for good: on 2026-12-11 the
Visual C++ runtime's setup (vc_redist.x86.exe, a WiX Burn bundle) stopped one
second after it started, before it had looked at the prefix, and sat with
its threads waiting and no CPU for minutes. Stopped and run again, it was
done in seconds. The only limit then was 45 minutes a run.

So a step's Wine run is watched while it goes. Activity is what the step's
own programs do: CPU they use, files they write in the places setups write
to, and lines added to the prefix's aolm-wine.log. Wine's background
programs do not count, and neither does .NET's background compiler
(mscorsvw.exe), which Wine starts with the prefix once .NET is in and which
keeps a core busy for many minutes while the step it runs beside is
stuck; the old installer counted it, and would have waited the hang out.
For the .NET setups it counts: they wait on it.

With no activity for STALL_LIMIT seconds the run is taken to be stuck: what
each program was waiting on is written to aolm-wine.log, Wine is stopped,
and the step's retry runs it again from a quiet prefix. Halfway there the
window says that it is waiting. AFFINITY_STALL_TIMEOUT (seconds) overrides
the limit, as it did in the old installer.

Only runs with nobody to click anything are watched: Affinity's own setup
window waits for the user, and its quiet is not a hang.

Read from /proc and file dates only; nothing is attached to any program.
"""

from __future__ import annotations

import os
import time
from collections.abc import Callable, Iterable
from dataclasses import dataclass
from pathlib import Path

from .. import liveness

STALL_LIMIT = 300            # seconds without activity: stuck
CPU_STEP = 1.0               # CPU seconds since the last activity that count as more
PROBE_EVERY = 10.0           # seconds between samples

# Wine's background programs, as /proc/<pid>/comm spells them, besides
# liveness.SERVICE_NAMES. They run for whatever else runs; their CPU is not
# the step's.
BACKGROUND = frozenset(liveness.SERVICE_NAMES | {"wineserver", "lsass.exe", "mscorsvw.exe"})
COMPILER = "mscorsvw.exe"

# Where setups write, relative to the prefix: each folder's own entries are
# looked at, not what lies deeper.
WATCHED = (
    "drive_c/windows/temp",
    "drive_c/windows/system32",
    "drive_c/windows/syswow64",
    "drive_c/windows/Installer",
    "drive_c/Program Files",
    "drive_c/Program Files (x86)",
)
# Where .NET's compiler writes as well as its setups: watched for the .NET
# steps only, or its writes would hide another step that is stuck.
WATCHED_NET = (
    "drive_c/windows/Microsoft.NET",
    "drive_c/windows/Microsoft.NET/Framework/v4.0.30319",
    "drive_c/windows/Microsoft.NET/Framework64/v4.0.30319",
    "drive_c/windows/Microsoft.NET/assembly",
    "drive_c/windows/assembly",
)
USER_TEMP = "drive_c/users/*/AppData/Local/Temp"

WARN, STALLED = "warn", "stalled"


def limit() -> float:
    try:
        value = int(os.environ.get("AFFINITY_STALL_TIMEOUT", ""))
    except ValueError:
        return STALL_LIMIT
    return value if value > 0 else STALL_LIMIT


@dataclass(frozen=True)
class Sample:
    cpu: float                       # CPU seconds of the step's own programs
    newest: float                    # the newest change in the watched places
    programs: tuple[str, ...] = ()   # the step's Windows programs, for messages


def _cpu(pid: int, proc_root: str, hz: int) -> float:
    try:
        fields = Path(proc_root, str(pid), "stat").read_text(errors="replace").rsplit(")", 1)[1].split()
        return (int(fields[11]) + int(fields[12])) / hz
    except (OSError, IndexError, ValueError):
        return 0.0


def _newest(places: Iterable[Path]) -> float:
    newest = 0.0
    for top in places:
        try:
            newest = max(newest, top.stat().st_mtime)
            with os.scandir(top) as entries:
                for entry in entries:
                    try:
                        newest = max(newest, entry.stat(follow_symlinks=False).st_mtime)
                    except OSError:
                        continue
        except OSError:
            continue
    return newest


def windows_program(pid: int, proc_root: str = "/proc") -> str:
    """The Windows program a process runs ("vc_redist.x86.exe"), or "" for a
    host one (winetricks' bash, cabextract). /proc/<pid>/comm cuts names at
    15 characters, so the command line is read."""
    try:
        first = Path(proc_root, str(pid), "cmdline").read_bytes().split(b"\0", 1)[0]
    except OSError:
        return ""
    text = first.decode("utf-8", "replace")
    name = text.replace("\\", "/").rsplit("/", 1)[-1]
    return name if name.lower().endswith(".exe") else ""


def sample(prefix: Path, extra: Iterable[Path] = (), *, count_compiler: bool = False,
           proc_root: str = "/proc") -> Sample:
    """What the step's programs have done so far, in the prefix."""
    try:
        hz = os.sysconf("SC_CLK_TCK")
    except (ValueError, OSError):
        hz = 100
    cpu = 0.0
    programs: list[str] = []
    for p in liveness.scan(prefix, proc_root, wine_only=False).procs:
        if p.comm in BACKGROUND and not (count_compiler and p.comm == COMPILER):
            continue
        cpu += _cpu(p.pid, proc_root, hz)
        name = windows_program(p.pid, proc_root)
        if name:
            programs.append(name)
    places = [Path(prefix) / rel for rel in WATCHED + (WATCHED_NET if count_compiler else ())]
    places += sorted(Path(prefix).glob(USER_TEMP))
    places += list(extra)
    return Sample(cpu, _newest(places), tuple(dict.fromkeys(programs)))


class Watch:
    """Samples in, a verdict out: None while there is activity, WARN once
    halfway to the limit, STALLED at it."""

    def __init__(self, stall_limit: float | None = None,
                 now: Callable[[], float] = time.monotonic):
        self.limit = stall_limit if stall_limit is not None else limit()
        self.now = now
        self.since = now()
        self.base: Sample | None = None
        self.warned = False

    @property
    def idle(self) -> float:
        return self.now() - self.since

    def update(self, s: Sample) -> str | None:
        if (self.base is None or s.cpu - self.base.cpu >= CPU_STEP
                or s.newest > self.base.newest or s.cpu < self.base.cpu):
            self.base = s
            self.since = self.now()
            self.warned = False
            return None
        if self.idle >= self.limit:
            return STALLED
        if not self.warned and self.idle >= self.limit / 2:
            self.warned = True
            return WARN
        return None


def _alive(pid: int, proc_root: str) -> bool:
    """Running: a zombie has ended, and only waits for its parent to notice."""
    try:
        return Path(proc_root, str(pid), "stat").read_text(errors="replace").rsplit(")", 1)[1].split()[0] != "Z"
    except (OSError, IndexError):
        return False


def end_step(prefix: Path, proc_root: str = "/proc", grace: float = 5.0) -> list[int]:
    """End the step's own programs in the prefix -- winetricks and what it
    started -- and leave Wine's services, and any Affinity started meanwhile,
    alone. The step's retry stops Wine itself, unless Affinity is running."""
    import signal
    procs = [p for p in liveness.scan(prefix, proc_root, wine_only=False).procs if p.group == liveness.OTHER]
    for sig in (signal.SIGTERM, signal.SIGKILL):
        left = []
        for p in procs:
            try:
                os.kill(p.pid, sig)
                left.append(p)
            except OSError:
                continue
        deadline = time.monotonic() + grace
        while left and time.monotonic() < deadline:
            left = [p for p in left if _alive(p.pid, proc_root)]
            if left:
                time.sleep(0.1)
        procs = left
        if not procs:
            break
    return [p.pid for p in procs]


# x86-64 numbers of the calls a stuck thread is usually in.
SYSCALLS = {0: "read", 7: "poll", 16: "ioctl", 23: "select", 35: "nanosleep",
            45: "recvfrom", 47: "recvmsg", 61: "wait4", 202: "futex",
            230: "clock_nanosleep", 232: "epoll_wait", 270: "pselect6",
            271: "ppoll", 281: "epoll_pwait", 441: "epoll_pwait2"}
# Calls whose first argument is a file descriptor worth naming.
FD_CALLS = {"read", "ioctl", "recvfrom", "recvmsg", "epoll_wait", "epoll_pwait",
            "epoll_pwait2"}


def _unix_sockets(proc_root: str) -> dict[str, str]:
    """socket inode -> its path, for naming the X display or wineserver."""
    names: dict[str, str] = {}
    try:
        for line in Path(proc_root, "net", "unix").read_text(errors="replace").splitlines()[1:]:
            parts = line.split()
            if len(parts) >= 8:
                names[parts[6]] = parts[7]
    except OSError:
        pass
    return names


def thread_call(task: Path, fds: Path, sockets: dict[str, str]) -> str:
    """The system call a thread is in, read from /proc without stopping it
    (a parent may read its own descendants' under Yama scope 1). A wait on
    the X display tells an input-method or X hang from a Wine lock, which a
    wchan of futex_wait cannot. "" when it cannot be read."""
    try:
        fields = (task / "syscall").read_text(errors="replace").split()
    except OSError:
        return ""
    if not fields or fields[0] == "running":
        return "running" if fields else ""
    try:
        nr = int(fields[0])
    except ValueError:
        return ""
    if nr < 0:
        return "user"
    name = SYSCALLS.get(nr, f"sys{nr}")
    if name in FD_CALLS and len(fields) > 1:
        try:
            target = os.readlink(fds / str(int(fields[1], 16)))
        except (OSError, ValueError):
            return name
        if target.startswith("socket:["):
            target = sockets.get(target[8:-1], "socket")
        name += f"({_short(target)})"
    return name


def _short(target: str) -> str:
    """The last two parts of a path: .X11-unix/X0, dev/ntsync, wineserver's
    socket; anything else (pipe:[..]) as it is."""
    parts = [p for p in target.split("/") if p]
    return "/".join(parts[-2:]) if len(parts) > 1 else target


def snapshot(prefix: Path, proc_root: str = "/proc") -> list[str]:
    """Every program in the prefix, its CPU, and what its threads wait on
    (state, kernel wait channel and system call): for the log, so a stopped
    run says why."""
    try:
        hz = os.sysconf("SC_CLK_TCK")
    except (ValueError, OSError):
        hz = 100
    lines = []
    sockets = _unix_sockets(proc_root)
    for p in liveness.scan(prefix, proc_root, wine_only=False).procs:
        base = Path(proc_root, str(p.pid))
        try:
            command = (base / "cmdline").read_bytes().replace(b"\0", b" ").decode(
                "utf-8", "replace").strip()
        except OSError:
            continue
        waits: dict[str, int] = {}
        try:
            for tid in os.listdir(base / "task"):
                task = base / "task" / tid
                try:
                    state = (task / "stat").read_text(errors="replace").rsplit(")", 1)[1].split()[0]
                    chan = (task / "wchan").read_text(errors="replace").strip() or "-"
                except (OSError, IndexError):
                    continue
                call = thread_call(task, base / "fd", sockets)
                key = f"{state}:{chan}" + (f":{call}" if call else "")
                waits[key] = waits.get(key, 0) + 1
        except OSError:
            pass
        threads = ", ".join(f"{k} x{v}" for k, v in sorted(waits.items()))
        lines.append(f"  {p.pid} {command[:100]} (CPU {_cpu(p.pid, proc_root, hz):.1f} s; "
                     f"threads {threads or '?'})")
    return lines
