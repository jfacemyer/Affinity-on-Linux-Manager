"""An install's downloads, fetched one after another in the background while
its steps run.

Without this, each step downloaded its own piece when it got to it: Wine,
then .NET's long setup, then the Affinity installer (nearly 1 GB), then WebView2,
each a wait of its own. Now the install starts this queue first, and while
Wine and .NET install, the rest arrives. A step that reaches a piece still
on its way waits for that download (store.claimed), shown its progress,
instead of fetching it again.

Only the manager's own downloads are queued: the catalog's pieces and
Affinity's installer. .NET is fetched by winetricks into its own cache when
its step runs, and so are the core fonts when they cannot be fetched directly.

A failure here is not the install's: it is noted, and the step downloads the
piece itself as before. Cancelling the install stops the queue at once.

What it is fetching, and how far it has got, goes to ctx.background: the
window shows it under the step, so the two things going on at once are both
in sight.
"""

from __future__ import annotations

import threading
from collections.abc import Callable, Collection

from .. import probe
from ..winename import titled
from . import affinity_setup, store
from .engine import Cancelled, Context

# In the order the install's steps need them.
# WebView2's is the Fixed Version runtime; the Evergreen setup, its fallback,
# is downloaded by its step only if it is needed.
ORDER = ("wine", "winetricks", "winmetadata", "affinity", "webview2-fixed",
         "vkd3d-proton", "loader", "document-title", "launcher")
# The install row a download belongs to, where the two names differ: leaving
# the row out (skip) leaves its download out too.
ROW = {"webview2-fixed": "webview2"}


class Stopped(Exception):
    """The queue was told to stop (the install ended or was cancelled)."""


def jobs(ctx: Context, skip: Collection[str] = ()) -> list[tuple[str, Callable]]:
    """[(what, fetch(progress))] still to download for this install, in order."""
    from .checks import (  # checks imports this module
        SHIPPED_WINMD,
        _base,
        _cat,
        shipped_winmd,
    )
    cat = _cat(ctx)
    base = _base(ctx)
    fetch = ctx.options.get("fetch")
    out: list[tuple[str, Callable]] = []
    wine_ships_winmd = shipped_winmd(ctx.prefix) is not None
    for key in ORDER:
        if key in skip or ROW.get(key, key) in skip:
            continue
        if key == "winmetadata" and wine_ships_winmd:
            continue        # the Wine build brings its own Windows.winmd
        if key == "affinity":
            if not probe.has_affinity(ctx.prefix):
                out.append(("Affinity's installer",
                            lambda progress: affinity_setup.prefetch_installer(ctx, progress)))
            continue
        if key == "wine":
            wanted = ctx.options.get("wine_build")
            art = (cat.wine_by_id(wanted) if isinstance(wanted, str) else None) \
                or cat.recommended_wine()
            name = titled(art.id)
            # A build whose catalog entry pins its generated Windows.winmd
            # brings it along: the third-party download is not needed.
            wine_ships_winmd = wine_ships_winmd or SHIPPED_WINMD.as_posix() in art.files
        else:
            art = cat.pieces.get(key)
            if art is None:
                continue
            name = f"{art.file_name} ({art.version})"
        if store.is_present(art, base) or store.is_downloaded(art):
            continue

        def job(progress, art=art):
            if callable(fetch):
                return store.download(art, progress, fetch=fetch)
            return store.download(art, progress)
        out.append((name, job))
    return out


class Queue:
    def __init__(self, ctx: Context, work: list[tuple[str, Callable]]):
        self.ctx = ctx
        self.work = work
        self._stop = threading.Event()
        self.thread = threading.Thread(target=self._run, name="prefetch", daemon=True)
        self.fetched: list[str] = []
        self._current = ""
        self._left = 0
        self._shown = -1

    def start(self) -> Queue:
        if self.work:
            self.ctx.log("Downloading in the background, one after another: "
                         + ", ".join(name for name, _ in self.work))
            self.thread.start()
        return self

    def stop(self, wait: float = 5.0) -> None:
        self._stop.set()
        if self.thread.is_alive():
            self.thread.join(wait)

    def _progress(self, done: int, total: int) -> None:
        if self._stop.is_set() or self.ctx.cancelled():
            raise Stopped
        # At most once a whole percent (or, with no size known, every 10 MB):
        # each report crosses to the window's thread.
        mark = done * 100 // total if total > 0 else (done >> 20) // 10
        if mark != self._shown:
            self._shown = mark
            self.ctx.background(line(self._current, done, total, self._left))

    def _run(self) -> None:
        try:
            for n, (name, job) in enumerate(self.work):
                if self._stop.is_set() or self.ctx.cancelled():
                    return
                self._current, self._left, self._shown = name, len(self.work) - n - 1, -1
                self.ctx.background(line(name, 0, 0, self._left))
                try:
                    job(self._progress)
                    self.fetched.append(name)
                except (Stopped, Cancelled):
                    return
                except Exception as exc:     # noqa: BLE001 -- the step fetches it itself
                    self.ctx.log(f"Background download of {name} did not finish ({exc}); "
                                 "its step downloads it")
        finally:
            self.ctx.background("")


def line(name: str, done: int, total: int, left: int) -> str:
    """The status line: "Downloading in the background: Affinity's installer,
    312 of 928 MB (2 more after it)"."""
    text = f"Downloading in the background: {name}"
    if total > 0:
        text += f", {done >> 20} of {total >> 20} MB"
    elif done > 0:
        text += f", {done >> 20} MB so far"
    if left:
        text += f" ({left} more after it)"
    return text


def start(ctx: Context, skip: Collection[str] = ()) -> Queue:
    try:
        work = jobs(ctx, skip)
    except Exception as exc:             # noqa: BLE001 -- a convenience, never a failure
        ctx.log(f"No background downloads ({exc})")
        work = []
    return Queue(ctx, work).start()
