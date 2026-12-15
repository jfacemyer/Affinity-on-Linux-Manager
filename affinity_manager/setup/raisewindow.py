"""Bring Serif's setup window to the front (queue O6, the old installer's
_bring_setup_window_forward).

The setup waits for a click on Install, and it opens where Wine puts it,
often behind the manager's window or low in a corner, so an install looked
stalled for minutes. While the setup runs, a thread looks for its window
(an X window titled "Affinity" belonging to a process in this prefix) for
up to a minute, and activates it once with xdotool. xdotool is optional:
without it, or under Wine's Wayland driver, nothing happens and the step's
own note still says the setup is waiting for a click.
"""

from __future__ import annotations

import contextlib
import os
import shutil
import subprocess
import threading
import time
from collections.abc import Callable, Generator
from pathlib import Path

TITLE = "^Affinity$"
WAIT = 60.0

Runner = Callable[[list[str]], str]


def _run(argv: list[str]) -> str:
    return subprocess.run(argv, capture_output=True, text=True, timeout=5, check=False).stdout


def in_prefix(pid: int, prefix: Path) -> bool:
    """Whether process pid runs in this Wine prefix, by its WINEPREFIX."""
    try:
        variables = Path(f"/proc/{pid}/environ").read_bytes().split(b"\0")
    except OSError:
        return False
    wanted = (b"WINEPREFIX=" + os.fsencode(str(prefix))).rstrip(b"/")
    return any(v.rstrip(b"/") == wanted for v in variables)


def find(prefix: Path, run: Runner = _run, owns: Callable[[int, Path], bool] = in_prefix) -> str | None:
    """The X window id of the setup window in this prefix, or None."""
    for window in run(["xdotool", "search", "--name", TITLE]).split():
        pid = run(["xdotool", "getwindowpid", window]).strip()
        if pid.isdigit() and owns(int(pid), prefix):
            return window
    return None


def bring_forward(prefix: Path, stop: threading.Event, run: Runner = _run,
                  owns: Callable[[int, Path], bool] = in_prefix, wait: float = WAIT,
                  log: Callable[[str], None] = lambda _l: None) -> bool:
    """Look for the setup window until it shows, stop is set, or wait runs
    out; activate it once. True when it was raised."""
    deadline = time.monotonic() + wait
    while not stop.wait(1.0) and time.monotonic() < deadline:
        try:
            window = find(prefix, run, owns)
        except (OSError, subprocess.SubprocessError):
            return False
        if window:
            try:
                run(["xdotool", "windowactivate", window])
            except (OSError, subprocess.SubprocessError):
                return False
            log("Brought Affinity's setup window to the front")
            return True
    return False


@contextlib.contextmanager
def while_setup_runs(prefix: Path, log: Callable[[str], None] = lambda _l: None,
                     which: Callable[[str], str | None] = shutil.which) -> Generator[None]:
    """Raise the setup window, if it shows and xdotool is there, while the
    body runs Serif's setup."""
    if which("xdotool") is None:
        yield
        return
    stop = threading.Event()
    thread = threading.Thread(target=bring_forward, args=(Path(prefix), stop),
                              kwargs={"log": log}, daemon=True, name="raise-setup-window")
    thread.start()
    try:
        yield
    finally:
        stop.set()
        thread.join(timeout=10)


def has_window(pid: int, run: Runner = _run,
               which: Callable[[str], str | None] = shutil.which) -> bool | None:
    """Whether process pid shows a window (any visible X window with its
    _NET_WM_PID), or None when that cannot be told: no xdotool, or it
    failed. For Start and check's "running with no window" (queue O10)."""
    if which("xdotool") is None:
        return None
    try:
        return bool(run(["xdotool", "search", "--onlyvisible", "--pid", str(pid)]).split())
    except (OSError, subprocess.SubprocessError):
        return None
