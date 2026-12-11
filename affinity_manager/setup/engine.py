"""The install engine: components that check themselves, and a runner.

An install is a list of components (Wine, Windows components, Affinity, the
loader...). Each one can say what state it is in and can bring itself to the
right state. The runner asks each in turn and installs only what is not
already there, so running an install again after a failure carries on where
it stopped, and running it on a finished prefix repairs whatever is missing.

There is no rollback. The manager always installs into a new prefix, so a
failed install is a folder to delete, and the install the user works in is
never touched.

The same status() answers drive the prefix's state panel: what each component
is, whether it is there, whether a newer one exists, and what to do about it.
Nothing here touches the user interface or the network; components do their
own work and report through the Context.
"""

from __future__ import annotations

import enum
from collections.abc import Callable, Iterable, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Protocol


class State(enum.Enum):
    OK = "ok"                # present and current
    OUTDATED = "outdated"    # present, a newer one is available
    MISSING = "missing"      # not there yet
    BROKEN = "broken"        # there, but not working (detail says how)
    UNKNOWN = "unknown"      # cannot tell, e.g. the prefix is not readable
    OFF = "off"              # optional and not installed: not a problem

    @property
    def needs_install(self) -> bool:
        """MISSING and BROKEN are what an install fixes. OUTDATED is left to
        the user: updating is offered, never done behind his back."""
        return self in (State.MISSING, State.BROKEN)


@dataclass(frozen=True)
class Status:
    state: State
    detail: str = ""                # one line: "Wine 11.22-r3"
    available: str | None = None    # the newer version, when OUTDATED
    # False when the manager cannot do this from here (the detail says what
    # to do instead): no button, and Update all passes it by.
    action: bool = True
    # A short word for something worth a look that is not a problem ("Differs"):
    # shown in the warning color, never counted, never part of Update all.
    advice: str = ""
    # Facts the component's choices are worked out from (Check.choices).
    values: dict = field(default_factory=dict)


@dataclass
class Choice:
    """One of a component's own choices, offered on its row: a size, a GPU, a
    Wine build. The primary one is what a plain click on the row's button
    does; the rest are in its menu."""
    label: str
    key: str
    payload: object = None
    primary: bool = False
    checked: bool = False
    enabled: bool = True
    tooltip: str = ""


@dataclass
class Context:
    """What a component gets to work with."""
    prefix: Path
    options: dict[str, object] = field(default_factory=dict)
    log: Callable[[str], None] = lambda _line: None
    cancelled: Callable[[], bool] = lambda: False
    # A yes/no question for the user, mid-install (title, text) -> yes. With
    # nobody to ask, the answer is no.
    ask: Callable[[str, str], bool] = lambda _title, _text: False
    # The one line the window shows while a step runs: how far a download
    # has got, or what the user has to do now. "" clears it.
    note: Callable[[str], None] = lambda _text: None
    # Between steps: may wait (the install is paused) or raise Cancelled.
    # Steps never call it halfway: stopping a Wine setup in the middle can
    # leave the prefix broken.
    checkpoint: Callable[[], None] = lambda: None
    # What the running step is doing, for its row: a word ("Downloading")
    # and a percentage, or -1 when there is no telling how far it has got.
    activity: Callable[[str, int], None] = lambda _word, _pct: None
    # What downloads in the background beside the steps (prefetch), for the
    # window's status line: one line, "" when nothing does.
    background: Callable[[str], None] = lambda _text: None


def download_note(ctx: Context, what: str) -> Callable[[int, int], None]:
    """A download's progress for ctx.note, at most once per whole percent
    (a download reports every megabyte, and each report crosses threads).

    A download is the one place a step may stop halfway: it raises
    Cancelled when the user cancels, and the partial file is deleted by the
    download itself, so nothing of it is left in the prefix."""
    shown = [-1]

    def progress(done: int, total: int) -> None:
        if ctx.cancelled():
            raise Cancelled(f"The download of {what} was cancelled.")
        if total <= 0:
            return
        pct = min(100, done * 100 // total)
        if pct != shown[0]:
            shown[0] = pct
            ctx.note(f"Downloading {what}: {done >> 20} of {total >> 20} MB")
            ctx.activity("Downloading", pct)
    return progress


class Component(Protocol):
    key: str                 # stable id: "wine", "affinity"
    title: str               # what the user sees: "Wine"
    summary: str             # the tooltip: one sentence
    details: str             # the in-depth help, for those who want it
    requires: tuple[str, ...]
    needs_interaction: bool  # a Windows dialog will need a click

    def status(self, ctx: Context) -> Status: ...
    def install(self, ctx: Context) -> None: ...


class InstallError(Exception):
    """A component could not be installed. The message is for the user."""


class Cancelled(Exception):
    pass


def ordered(components: Iterable[Component]) -> list[Component]:
    """Components in an order that puts each after what it requires.

    Stable: among components free to go, the given order is kept, so the list
    a caller writes is the order the user sees unless a requirement says
    otherwise."""
    pending = list(components)
    keys = {c.key for c in pending}
    for c in pending:
        unknown = [r for r in c.requires if r not in keys]
        if unknown:
            raise ValueError(f"{c.key} requires {', '.join(unknown)}, "
                             "which is not in this install")
    done: set[str] = set()
    out: list[Component] = []
    while pending:
        for c in pending:
            if all(r in done for r in c.requires):
                out.append(c)
                done.add(c.key)
                pending.remove(c)
                break
        else:
            raise ValueError("circular requirements: "
                             + ", ".join(c.key for c in pending))
    return out


class Event(enum.Enum):
    CHECKING = "checking"
    SKIPPED = "skipped"      # already in the right state
    INSTALLING = "installing"
    INSTALLED = "installed"
    FAILED = "failed"


Listener = Callable[[Event, Component, Status | None, str], None]


def survey(components: Sequence[Component], ctx: Context) -> list[tuple[Component, Status]]:
    """Every component's status, for the prefix's state panel. A component
    whose check itself fails is reported UNKNOWN rather than stopping the
    survey: one unreadable piece must not hide the state of the rest."""
    out = []
    for c in ordered(components):
        try:
            out.append((c, c.status(ctx)))
        except Exception as exc:  # noqa: BLE001 -- reported, not swallowed
            out.append((c, Status(State.UNKNOWN, f"could not check: {exc}")))
    return out


def run(components: Sequence[Component], ctx: Context,
        listener: Listener = lambda *_: None) -> None:
    """Bring every component to an installed state, in requirement order.

    A component already OK or OUTDATED is skipped. After installing, its
    status is checked again: a component that says it installed but still
    reports MISSING or BROKEN is a failure, not a success, because the next
    step would build on it. Raises InstallError on the first failure and
    Cancelled if ctx.cancelled() turns true between components."""
    for c in ordered(components):
        if ctx.cancelled():
            raise Cancelled()
        listener(Event.CHECKING, c, None, "")
        before = c.status(ctx)
        if not before.state.needs_install:
            listener(Event.SKIPPED, c, before, "")
            continue
        listener(Event.INSTALLING, c, before, "")
        try:
            c.install(ctx)
        except InstallError as exc:
            listener(Event.FAILED, c, before, str(exc))
            raise
        after = c.status(ctx)
        if after.state.needs_install:
            message = (f"{c.title} still reports {after.state.value} after "
                       f"installing" + (f": {after.detail}" if after.detail else ""))
            listener(Event.FAILED, c, after, message)
            raise InstallError(message)
        listener(Event.INSTALLED, c, after, "")
