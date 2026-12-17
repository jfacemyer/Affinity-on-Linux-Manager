"""The selected prefix's state panel: each component, its state, what to do.

Filled by the read-only checks (setup.checks) on a background thread -- they
take about a fifth of a second, which is a visible stutter on every click if
run inline. Results for a prefix that is no longer selected are dropped.

A row's Update, Install or Repair button, and Update all, ask the window to
run checks.fix through its usual operation lock (fix_requested); the panel
does no changing itself. A component that cannot install itself from the
manager yet shows its button switched off, saying so.

While a new prefix installs, the panel showing it is in install mode
(begin_install): Pause and Cancel replace the header's buttons, a status
area above the rows says what is happening, with a thick bar for the whole
install, rows still to come read To-do rather than Missing, and the row being
worked on shows what it is doing with a spinner and a thin bar of its own.
No row has a button. The window drives all of it; end_install puts the
ordinary words and buttons back.

A prefix made by or from an AppImage gets one more row, AppImage: where it
came from, the install kept from its last upgrade, and an interrupted
upgrade. Its menu asks the window to upgrade, go back, delete the kept
install or locate the AppImage (appimage_requested).
"""

from __future__ import annotations

import html
import time
from dataclasses import dataclass
from pathlib import Path

from PyQt6.QtCore import QRect, QSize, Qt, QThread, QTimer, pyqtSignal
from PyQt6.QtGui import QColor, QFont
from PyQt6.QtWidgets import (
    QAbstractItemView,
    QApplication,
    QFrame,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QMenu,
    QProgressBar,
    QPushButton,
    QStyledItemDelegate,
    QTreeWidget,
    QTreeWidgetItem,
    QVBoxLayout,
    QWidget,
)

from . import (
    affinityupdate,
    appimage,
    appimagerun,
    helpwindow,
    installlog,
    opener,
    probe,
    signincopy,
    ui,
)
from .setup import checks
from .setup.engine import Context, State, Status, survey

WORDS = {State.OK: ("●", "OK"), State.OUTDATED: ("▲", "Update"), State.MISSING: ("○", "Missing"),
         State.BROKEN: ("✕", "Needs repair"), State.UNKNOWN: ("?", "Unknown"),
         State.OFF: ("○", "Not installed")}
COLOR_KEYS = {State.OK: "ok", State.OUTDATED: "warn", State.MISSING: "bad",
              State.BROKEN: "bad", State.UNKNOWN: "dim", State.OFF: "dim"}
ACTIONS = {State.OUTDATED: "Update", State.MISSING: "Install", State.BROKEN: "Repair",
           State.OFF: "Install"}
# For System, which has no color table: readable on light and dark desktops alike.
SYSTEM_COLORS = {"ok": "#2E9D5B", "warn": "#B07800", "bad": "#D0342C", "dim": "#808080",
                 "blue_text": ""}
NOT_YET = "The manager cannot set this up yet."
TO_DO = ("◌", "To-do")
# Rows an install cannot do, only the person at the screen (the Canva
# sign-in): not counted in an install's progress, and shown as coming after
# it. They are the prefix's own, so an AppImage install keeps their buttons.
AFTER_INSTALL = frozenset({"signin"})
SPINNER = "⠋⠙⠹⠸⠼⠴⠦⠧⠇⠏"
# The row being worked on keeps its progress here: a fraction, or -1 for
# work whose length cannot be told (a bar that moves rather than fills).
PROGRESS_ROLE = Qt.ItemDataRole.UserRole + 1

# Install mode's states, as set_install_state takes them.
RUNNING, PAUSING, PAUSED, CANCELLING = "running", "pausing", "paused", "cancelling"


class RowProgress(QStyledItemDelegate):
    """A thin bar along the bottom of the row being worked on, across every
    column: each cell paints its own share of it."""

    HEIGHT = 3

    def __init__(self, panel: StatePanel):
        super().__init__(panel.tree)
        self.panel = panel

    def paint(self, painter, option, index):
        super().paint(painter, option, index)
        value = index.siblingAtColumn(0).data(PROGRESS_ROLE)
        if value is None or painter is None:
            return
        viewport = self.panel.tree.viewport()
        width = viewport.width() if viewport is not None else option.rect.width()
        cell = option.rect
        strip = QRect(cell.left(), cell.bottom() - self.HEIGHT + 1, cell.width(), self.HEIGHT)
        colors = self.panel._colors()
        track = QColor(colors.get("dim") or "#808080")
        track.setAlpha(60)
        painter.fillRect(strip, track)
        if value < 0:                      # no telling how far: a moving block
            span = max(40, width // 5)
            start = int((self.panel._tick * 12) % (width + span)) - span
            fill = QRect(start, strip.top(), span, self.HEIGHT)
        else:
            fill = QRect(0, strip.top(), int(width * min(1.0, float(value))), self.HEIGHT)
        painter.fillRect(fill.intersected(strip), QColor(colors.get("ok") or "#2E9D5B"))

_running: set[QThread] = set()

APPIMAGE = "AppImage"


@dataclass
class AppImageFacts:
    """What the AppImage row shows, read off the UI thread: the kept
    install's size means walking a whole prefix."""
    linked: bool                    # runs from its AppImage, rather than a copy of its Wine
    image: str | None               # the AppImage file, when it can be found
    image_was: str | None           # where it was, when it cannot
    version: str
    built: str
    affinity: str | None
    previous_affinity: str | None   # the install kept from the last upgrade
    previous_size: int
    interrupted: str | None
    snapshots: int
    wine: str = ""                  # the Wine inside the AppImage, as its manifest says

    @property
    def missing(self) -> bool:
        return self.linked and self.image is None

    def detail(self) -> str:
        if self.interrupted:
            return self.interrupted + " Finish it, or go back to how it was."
        if self.missing:
            return ("The AppImage it runs from is not where it was"
                    + (f" ({self.image_was})" if self.image_was else "")
                    + ". Locate it, upgrade from another AppImage, or manage it as a "
                    "regular prefix (Manage).")
        parts = [f"From AppImage {self.version}" + (f", built {self.built[:10]}" if self.built else "")]
        parts.append("runs from it" if self.linked else "self-contained")
        if self.previous_affinity is not None:
            parts.append(f"Affinity {self.previous_affinity or '?'} kept to go back to "
                         f"({probe.human_size(self.previous_size)})")
        return " · ".join(parts)

    def tooltip(self) -> str:
        lines = [("Runs from its AppImage: Wine and the fixes are inside the AppImage "
                  "file, which starts it and offers each newer AppImage's upgrade. The "
                  "pieces above are shown, not changed: an upgrade would replace them. "
                  "Manage > Manage as a regular prefix hands them to the manager.")
                 if self.linked else
                 ("Self-contained: runs without the AppImage, on the Wine linked into "
                  "it, and the manager updates it like any other prefix.")]
        if self.linked:
            lines.append(f"AppImage: {self.image or 'not found'}")
        lines.append(f"Affinity {self.affinity or 'not installed'}")
        lines.append(f"Kept from the last upgrade: Affinity {self.previous_affinity or '?'}. "
                     "Going back swaps the two, so the newer one is kept in its place."
                     if self.previous_affinity is not None else
                     "No install is kept from an earlier upgrade.")
        if self.snapshots:
            lines.append(f"{self.snapshots} settings snapshot(s): see Snapshots… in Backup / Snapshot….")
        return "\n".join(lines) + "\nDouble-click for more."


def row_tooltip(title: str, summary: str, note: str = "") -> str:
    """A row's hover text: its one line, what the piece is and why Affinity
    needs it (the lead of its section in help/components.md), and where to
    read more. Rich text, so Qt wraps it."""
    lead, project, _url = helpwindow.about(title)
    parts = [f"<b>{summary}</b>"] if summary else []
    parts += [p for p in (lead, note) if p]
    more = "Double-click for the whole section; right-click for links"
    parts.append(f"<i>{more}" + (f", including {project}'s project page" if project else "") + ".</i>")
    return "<p>" + "</p><p>".join(parts) + "</p>"


def appimage_row(st) -> tuple[str, str, str, str]:
    """(glyph, word, color key, detail) for a row of an install that runs
    from its AppImage: what the AppImage brought, never a problem to fix."""
    if st.state in (State.MISSING, State.BROKEN, State.OFF):
        return "○", "Not in the AppImage", "dim", st.detail
    if st.state is State.OK and st.advice == checks.OPENCL_OFF:
        return "▲", st.advice, "warn", st.detail      # the host's driver, not the AppImage's
    if st.state is State.UNKNOWN:
        return ("–", "Not checked here", "dim",
                "the AppImage starts Affinity with its own Wine; Start and check reports it")
    detail = st.detail
    if st.state is State.OUTDATED and st.available:
        detail += f"; a newer AppImage brings {st.available}"
    return "●", "In the AppImage", "ok", detail


def appimage_facts(prefix) -> AppImageFacts | None:
    """The AppImage row's facts, or None for a prefix no AppImage made."""
    inst = appimage.inspect(prefix)
    if inst is None:
        return None
    linked = inst.kind == appimage.LINKED
    image = appimagerun.image_for(inst) if linked else None
    prev = inst.previous
    return AppImageFacts(
        linked=linked,
        image=str(image) if image else None,
        image_was=str(inst.image_path) if inst.image_path else None,
        version=inst.image_version,
        built=inst.built,
        affinity=inst.affinity,
        previous_affinity=(prev.affinity or "") if prev else None,
        previous_size=probe.disk_usage(prev.path) if prev else 0,
        interrupted=appimage.interrupted(inst.path),
        snapshots=len(appimage.list_snapshots(inst.path)),
        wine=inst.wine if inst.image.get("wine") else "",
    )


class CheckThread(QThread):
    done = pyqtSignal(str, list, object)  # ty: ignore[missing-argument] (the stub's quirk)

    def __init__(self, prefix: Path, options: dict | None = None):
        super().__init__()
        self.prefix = Path(prefix)
        self.options = dict(options or {})
        self.changed_from: str | None = None
        self.version: str | None = None

    def run(self):
        try:
            results = survey(checks.components(), Context(prefix=self.prefix, options=self.options))
        except Exception as exc:  # noqa: BLE001 -- shown in the panel
            results = [("error", str(exc))]
        try:
            facts = appimage_facts(self.prefix)
        except Exception:  # noqa: BLE001 -- the row is left out, the rest still shows
            facts = None
        # A version unlike the one seen last: Affinity's own updater (or
        # anything else) changed it. Said once, in the summary.
        for comp, st in results:
            if getattr(comp, "key", None) == "affinity" and isinstance(st, Status):
                self.version = st.values.get("version")
                self.changed_from = affinityupdate.seen(self.prefix, self.version)
        self.done.emit(str(self.prefix), results, facts)


class StatePanel(QFrame):
    fix_requested = pyqtSignal(object)  # ty: ignore[missing-argument] -- a list of keys, or None for all
    start_requested = pyqtSignal()  # ty: ignore[missing-argument] -- the stubs mark arguments required
    pause_requested = pyqtSignal()  # ty: ignore[missing-argument] -- Pause, or Resume when paused
    cancel_requested = pyqtSignal()  # ty: ignore[missing-argument]
    release_requested = pyqtSignal()  # ty: ignore[missing-argument] -- the lock's Release
    # "resume", "upgrade", "switch", "remove-previous", "locate" or "regular"
    appimage_requested = pyqtSignal(str)  # ty: ignore[missing-argument]
    # (component key, choice key, payload): one of a row's own choices
    choice_requested = pyqtSignal(str, str, object)  # ty: ignore[missing-argument]

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setObjectName("statusCard")
        self._prefix: Path | None = None
        self._results: list = []
        self._appimage: AppImageFacts | None = None
        self.reports: Path | None = None      # where Start and check keeps its results
        self.busy = False                     # an operation holds the manager's lock
        self._centered: str | None = None     # the step the list last scrolled to
        # Install mode (begin_install): the prefix being installed into, what
        # is left out, the row being worked on and what it is doing.
        self._install: Path | None = None
        self._install_skip: set[str] = set()
        self._install_state = RUNNING
        self._current: str | None = None
        self._activity = ("", -1)
        self._tick = 0
        # Each step's time, per prefix, kept after the run for reference
        # until the manager closes (the install log keeps them for good).
        self._times: dict[Path, dict[str, float]] = {}
        self._step_t0: float | None = None
        self._name: str | None = None
        self._spin = QTimer(self)
        self._spin.setInterval(100)
        self._spin.timeout.connect(self._animate)

        lay = QVBoxLayout(self)
        lay.setContentsMargins(16, 12, 16, 12)
        lay.setSpacing(8)
        head = QHBoxLayout()
        self.title = QLabel("")
        self.title.setObjectName("sectionTitle")
        head.addWidget(self.title)
        head.addStretch(1)
        self.check_button = QPushButton("Check now")
        self.check_button.setToolTip("Read the prefix again. Changes nothing.")
        self.check_button.clicked.connect(self.refresh)
        self.start_button = QPushButton("Start and check…")
        self.start_button.setToolTip("Start Affinity, see what it really uses (GPU, Vulkan, "
                                     "vkd3d-proton, OpenCL, the loader), and leave it open.")
        self.start_button.setEnabled(False)
        self.start_button.clicked.connect(self.start_requested.emit)
        self.update_all = QPushButton("Update all")
        self.update_all.setProperty("class", "primary")
        self.update_all.setToolTip("Install, repair or update everything listed that the manager can.")
        self.update_all.setEnabled(False)
        self.update_all.clicked.connect(lambda: self.fix_requested.emit(None))
        self.pause_button = QPushButton("Pause")
        self.pause_button.setToolTip("Stop after the step that is running, and wait there.")
        self.pause_button.clicked.connect(self.pause_requested.emit)
        self.cancel_button = QPushButton("Cancel")
        self.cancel_button.setToolTip("Stop the install. The prefix is kept; Update all carries "
                                      "the install on later.")
        self.cancel_button.clicked.connect(self.cancel_requested.emit)
        self.log_button = QPushButton("Install log…")
        self.log_button.setToolTip("Every install and update run on this prefix: what each step "
                                   "did and how long it took.")
        self.log_button.clicked.connect(self._show_log)
        self.log_button.hide()
        for b in (self.log_button, self.check_button, self.start_button, self.update_all,
                  self.pause_button, self.cancel_button):
            head.addWidget(b)
        self.pause_button.hide()
        self.cancel_button.hide()
        lay.addLayout(head)

        # Install mode's status area, above the rows: the operation and its
        # clock (the line the window's lock bar shows otherwise), the step,
        # then the whole install's bar at the bottom.
        self.install_box = QFrame()
        self.install_box.setObjectName("installBox")
        box = QVBoxLayout(self.install_box)
        box.setContentsMargins(0, 0, 0, 0)
        box.setSpacing(4)
        top = QHBoxLayout()
        self.install_line = QLabel("")
        self.install_line.setWordWrap(True)
        bold = QFont(self.install_line.font())
        bold.setBold(True)
        self.install_line.setFont(bold)
        top.addWidget(self.install_line, 1)
        self.release_button = QPushButton("Release")
        self.release_button.setToolTip("Stop waiting for this operation, if it has stopped "
                                       "without saying so. It does not stop the work.")
        self.release_button.clicked.connect(self.release_requested.emit)
        top.addWidget(self.release_button)
        box.addLayout(top)
        self.step_label = QLabel("")
        self.step_label.setWordWrap(True)
        box.addWidget(self.step_label)
        self.install_bar = QProgressBar()
        self.install_bar.setTextVisible(False)
        self.install_bar.setFixedHeight(12)
        box.addWidget(self.install_bar)
        self.install_box.hide()
        lay.addWidget(self.install_box)

        self.banner = QLabel("")
        self.banner.setObjectName("cautionText")
        self.banner.setWordWrap(True)
        bold = QFont(self.banner.font())
        bold.setBold(True)
        self.banner.setFont(bold)
        self.banner.hide()
        lay.addWidget(self.banner)

        self.summary = QLabel("")
        self.summary.setObjectName("descriptionLabel")
        self.summary.setWordWrap(True)
        lay.addWidget(self.summary)

        self.tree = QTreeWidget()
        self.tree.setColumnCount(5)
        self.tree.setHeaderLabels(["", "Component", "State", "", "Time"])
        self.tree.setRootIsDecorated(False)
        self.tree.setIndentation(0)
        self.tree.setSelectionMode(QTreeWidget.SelectionMode.NoSelection)
        self.tree.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        header = self.tree.header()
        assert header is not None
        header.setSectionResizeMode(0, QHeaderView.ResizeMode.Fixed)
        self.tree.setColumnWidth(0, 150)   # "✕ Needs repair", not the group headings
        header.setSectionResizeMode(1, QHeaderView.ResizeMode.ResizeToContents)
        header.setSectionResizeMode(2, QHeaderView.ResizeMode.Stretch)
        header.setSectionResizeMode(3, QHeaderView.ResizeMode.ResizeToContents)
        header.setSectionResizeMode(4, QHeaderView.ResizeMode.Fixed)
        self.tree.setColumnWidth(4, 72)     # "12m 05s"
        self.tree.setColumnHidden(4, True)  # until a run on this prefix has times
        header.setStretchLastSection(False)
        self.tree.setItemDelegate(RowProgress(self))
        self.tree.itemDoubleClicked.connect(self._more_about)
        self.tree.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        self.tree.customContextMenuRequested.connect(self._links_menu)
        lay.addWidget(self.tree, 1)
        self.hide()

    # ── what is shown ────────────────────────────────────────────────────────

    def show_prefix(self, name: str | None, path) -> None:
        """Follow the selection: one prefix shows its state, none hides it."""
        if name is None or path is None:
            self._prefix = None
            self.hide()
            return
        self.title.setText(name)
        self._name = name
        self._resumable = False
        self._prefix = Path(path)
        self._show_log_button()
        self._show_install_mode()
        self._results = []
        self._appimage = None
        self.tree.clear()
        self.show()
        self.refresh()

    def set_resumable(self, resumable: bool) -> None:
        """The prefix's own install has not finished (paused, stopped or
        interrupted, in this session or an earlier one): Update all becomes
        Resume install, which carries it on with the choices it began with."""
        was, self._resumable = getattr(self, "_resumable", False), resumable
        if was and not resumable and not self.installing():
            self.refresh()                  # Update all, as the check finds it
        self._show_resume()

    def _show_resume(self) -> None:
        if not getattr(self, "_resumable", False) or self.installing():
            return
        self.update_all.setText("Resume install")
        self.update_all.setEnabled(not self.busy)
        self.update_all.setToolTip(
            "Carry the install on from where it stopped, with the choices it was "
            "started with. The steps already done are not done again.")

    def refresh(self) -> None:
        if self._prefix is None:
            return
        self.summary.setText("Checking…")
        self.check_button.setEnabled(False)
        self.update_all.setEnabled(False)
        self.start_button.setEnabled(False)
        thread = CheckThread(self._prefix, self.check_options())
        thread.done.connect(lambda *a, t=thread: self._note_change(t))
        thread.done.connect(self._checked)
        _running.add(thread)
        thread.finished.connect(lambda: _running.discard(thread))
        thread.start()

    @staticmethod
    def check_options() -> dict:
        """What the checks compare against: the main screen's scale, which the
        interface size is matched to (decision 14; mixed-scale desktops get the
        primary screen's), and the Affinity release the daily check found
        (decision 16)."""
        from . import registry
        out: dict = {"affinity_latest": affinityupdate.latest(),
                     "startchecks": registry.manager_dir() / "startchecks"}
        screen = QApplication.primaryScreen()
        if screen is not None:
            out["desktop_scale"] = screen.devicePixelRatio() or 1.0
        return out

    def appimage_owned(self) -> bool:
        """The prefix runs from its AppImage, which owns Wine and the pieces:
        its rows are shown, never acted on, since the next upgrade replaces
        whatever the manager would change."""
        return self._appimage is not None and self._appimage.linked

    def planned(self) -> list[str]:
        """What Update all would do, from the last check: "Repair WinRT
        metadata", one line per row, in order (decision 18: it says first)."""
        out: list[str] = []
        if self.appimage_owned():
            return out
        for comp, st in self._results or []:
            if not isinstance(st, Status) or st.state is State.OFF or not st.action:
                continue
            if st.state in ACTIONS and checks.fixable(comp):
                label = comp.action_label(st) or ACTIONS[st.state]
                out.append(f"{label} {comp.title}" + (f" (to {st.available})" if st.available else ""))
        return out

    def _note_change(self, thread) -> None:
        before = getattr(thread, "changed_from", None)
        self._changed: str | None = (f"Affinity changed from {before} to {thread.version} since the last "
                         "check, so everything was checked again") if before else None

    def _checked(self, prefix: str, results: list, facts=None) -> None:
        if self._prefix is None or prefix != str(self._prefix):
            return                      # a prefix that is no longer selected
        self.check_button.setEnabled(True)
        self._appimage = facts
        if results and results[0][0] == "error":
            self.summary.setText(f"Could not check this prefix: {results[0][1]}")
            self.tree.clear()
            return
        self._results = results
        self._fill()

    def recheck_sign_in(self) -> None:
        """Re-read only the Canva sign-in row, when it says Not signed in: the
        window calls this as it comes back to the front, which is when
        somebody who has just signed in from Affinity looks. One file read,
        not the whole check, and nothing while the manager is busy."""
        if self._prefix is None or self.busy or self.installing() or not self._results:
            return
        for i, (comp, st) in enumerate(self._results):
            if getattr(comp, "key", None) == "signin" and isinstance(st, Status) and st.advice:
                if not signincopy.signed_in(self._prefix):
                    return                  # still not: this prefix's file only
                now = comp.status(Context(prefix=Path(self._prefix), options={}))
                self._results = [*self._results[:i], (comp, now), *self._results[i + 1:]]
                self._fill()
                return

    def _links_menu(self, pos) -> None:
        """Right-click on a row: its help section here or online, and the
        project the piece comes from."""
        item = self.tree.itemAt(pos)
        title = item.data(1, Qt.ItemDataRole.UserRole) if item is not None else None
        if not title:
            return
        _lead, project, url = helpwindow.about(title)
        menu = QMenu(self)
        menu.addAction(f"About {title}", lambda: helpwindow.show(
            self.window(), "components.md", helpwindow.slug(title)))
        menu.addAction("Read it online", lambda: opener.open_url(helpwindow.online("components.md", title)))
        if url:
            menu.addSeparator()
            menu.addAction(f"Project page: {project}", lambda: opener.open_url(url))
        viewport = self.tree.viewport()
        menu.exec(viewport.mapToGlobal(pos) if viewport is not None else pos)

    def _more_about(self, item, _column) -> None:
        title = item.data(1, Qt.ItemDataRole.UserRole)
        if title:
            helpwindow.show(self.window(), "components.md", helpwindow.slug(title))

    def set_busy(self, busy: bool) -> None:
        """While an operation runs (an install, say) nothing here may start
        another: the buttons are disabled, and given back afterwards."""
        if busy == self.busy:
            return
        self.busy = busy
        if self._results or self._appimage:
            self._fill()
        elif busy:
            self.update_all.setEnabled(False)
            self.start_button.setEnabled(False)

    # ── install mode ─────────────────────────────────────────────────────────

    def installing(self) -> bool:
        """Whether this panel is showing the prefix being installed into."""
        return self._install is not None and self._install == self._prefix

    def _show_log_button(self) -> None:
        self.log_button.setVisible(bool(self._name) and installlog.has_runs(self._name or ""))

    def _show_log(self) -> None:
        if self._name:
            from .installlogview import InstallLogDialog
            InstallLogDialog(self.window(), self._name).exec()

    def begin_run(self, path) -> None:
        """A run's step times start again for this prefix (an install, or Update)."""
        self._times[Path(path)] = {}
        self._step_t0 = None

    def step_timing(self, path, key: str | None) -> None:
        """The step now running on path (None: none). Closes the one before."""
        times = self._times.setdefault(Path(path), {})
        now = time.monotonic()
        current = getattr(self, "_timed_key", None)
        if current is not None and self._step_t0 is not None:
            times[current] = now - self._step_t0
        self._timed_key = key
        self._step_t0 = now if key is not None else None
        if Path(path) == self._prefix and (self._results or self._appimage):
            self._fill()

    def end_run(self, path) -> None:
        self.step_timing(path, None)
        self._show_log_button()

    def _elapsed(self, key: str) -> float | None:
        if self._prefix is None:
            return None
        if key == getattr(self, "_timed_key", None) and self._step_t0 is not None:
            return time.monotonic() - self._step_t0
        return self._times.get(self._prefix, {}).get(key)

    def begin_install(self, path, skip=()) -> None:
        self._state_title = ""
        self.begin_run(path)
        self._install = Path(path)
        self._install_skip = set(skip)
        self._install_state = RUNNING
        self._current = None
        self._activity = ("", -1)
        self._show_install_mode()

    def end_install(self) -> None:
        if self._install is not None:
            self.end_run(self._install)
        self._install = None
        self._current = None
        self._spin.stop()
        self._show_install_mode()
        self.refresh()

    def install_step(self, key: str | None, word: str = "Installing", pct: int = -1) -> None:
        """The row being worked on, and what it is doing: a word and a
        percentage, or -1 when there is no telling."""
        if self._install is not None and key != self._current:
            self.step_timing(self._install, key)
        self._current = key
        self._activity = (word, pct)
        if key is not None and not self._spin.isActive():
            self._spin.start()
        if self._results:
            self._fill()

    def install_activity(self, word: str, pct: int = -1) -> None:
        if self._current is None:
            return
        self._activity = (word, pct)
        self._paint_current()

    def set_install_line(self, text: str) -> None:
        """The operation and its clock: "Installing into X (2m 10s) -- ..."."""
        self.install_line.setText(text)

    def set_install_state(self, state: str, step_title: str = "") -> None:
        """RUNNING, PAUSING, PAUSED or CANCELLING; the buttons and the
        status line say which, and why a pause or cancel waits."""
        self._install_state = state
        self._state_title = step_title or getattr(self, "_state_title", "")
        self.pause_button.setText({PAUSED: "Resume", PAUSING: "Pausing…"}.get(state, "Pause"))
        self.pause_button.setEnabled(state in (RUNNING, PAUSED))
        self.cancel_button.setEnabled(state != CANCELLING)
        self.cancel_button.setText("Cancelling…" if state == CANCELLING else "Cancel")
        self._show_step_line(step_title)
        if self._results:
            self._fill()

    def _show_step_line(self, step_title: str = "") -> None:
        title = step_title or self._current_title() or getattr(self, "_state_title", "")
        state = self._install_state
        if state == PAUSING:
            text = (f"Pausing after {title} finishes. A step is never stopped halfway: "
                    "leaving Wine's setup half done can break the prefix." if title else
                    "Pausing before the next step.")
        elif state == PAUSED:
            text = ("Paused" + (f" after {title}" if title else "") + ". Nothing is running "
                    "now. Resume carries on from here; Cancel stops the install.")
        elif state == CANCELLING:
            text = (f"Cancelling after {title} finishes. A step is never stopped halfway "
                    "(a download stops at once): leaving Wine's setup half done can break "
                    "the prefix." if title else "Cancelling…")
        else:
            word, pct = self._activity
            text = (f"{title}: {word.lower()}" + (f" {pct}%" if pct >= 0 else "") + "…"
                    if title and word else title)
        self.step_label.setText(text)

    def _current_title(self) -> str:
        for comp, _st in self._results or []:
            if getattr(comp, "key", None) == self._current:
                return comp.title
        return ""

    def _show_install_mode(self) -> None:
        on = self.installing()
        for b in (self.check_button, self.start_button, self.update_all):
            b.setVisible(not on)
        for b in (self.pause_button, self.cancel_button):
            b.setVisible(on)
        self.install_box.setVisible(on)
        self.summary.setVisible(not on)
        if on:
            self.set_install_state(self._install_state)
        elif self._spin.isActive() and self._install is None:
            self._spin.stop()

    def _overall(self) -> tuple[int, int]:
        rows = [(comp, st) for comp, st in self._results or []
                if isinstance(st, Status) and getattr(comp, "key", None) not in self._install_skip
                and getattr(comp, "key", None) not in AFTER_INSTALL]
        return sum(1 for _, st in rows if st.state is State.OK), len(rows)

    def _row_for(self, key: str | None):
        if key is None:
            return None
        for i in range(self.tree.topLevelItemCount()):
            item = self.tree.topLevelItem(i)
            if item is not None and item.data(0, Qt.ItemDataRole.UserRole) == key:
                return item
        return None

    def _paint_current(self) -> None:
        item = self._row_for(self._current)
        word, pct = self._activity
        if item is not None:
            item.setText(4, installlog.duration(self._elapsed(self._current or "")))
            glyph = SPINNER[self._tick % len(SPINNER)]
            if self._install_state in (PAUSED,):
                glyph = "⏸"
            item.setText(0, f"{glyph} {word}" + (f" {pct}%" if pct >= 0 else ""))
            item.setData(0, PROGRESS_ROLE, pct / 100 if pct >= 0 else -1)
        if self.installing():
            self._show_step_line()

    def _animate(self) -> None:
        if not self.installing() or self._current is None:
            return
        self._tick += 1
        self._paint_current()
        viewport = self.tree.viewport()
        if viewport is not None:
            viewport.update()

    def set_banner(self, text: str) -> None:
        """A line that must not be missed, such as Serif's setup window
        waiting for a click; empty hides it."""
        self.banner.setText(text)
        self.banner.setVisible(bool(text))

    def last_start_check(self) -> str:
        """"Last started and checked 2026-12-04 18:02: all OK", from the newest
        saved result for this prefix, or ""."""
        if self.reports is None or self._prefix is None:
            return ""
        from . import startcheck
        found = startcheck.saved(self._prefix, self.reports)
        if not found:
            return ""
        data = found[-1][1]
        states = {f.get("state") for f in data.get("findings", [])}
        word = ("problems found" if "problem" in states else
                "some things unknown" if "unknown" in states else "all OK")
        when = str(data.get("started", "")).replace("T", " ")[:16]
        return f"Last started and checked {when}: {word}"

    def restyle(self) -> None:
        """After a theme change: the state colors come from the theme."""
        if self._results or self._appimage:
            self._fill()

    def _colors(self) -> dict[str, str]:
        return ui.colors() or SYSTEM_COLORS

    def _fill(self) -> None:
        c = self._colors()
        installing = self.installing()
        owned = not installing and self.appimage_owned()
        self.tree.setColumnHidden(4, not (self._prefix is not None and self._prefix in self._times))
        bar = self.tree.verticalScrollBar()
        scrolled = bar.value() if bar is not None else 0
        self.tree.clear()
        bold = QFont(self.tree.font())
        bold.setBold(True)
        problems = fixable = 0
        # An AppImage install's own rows first: the AppImage is what it runs
        # from, and what changes it (Manage: upgrade, locate, convert).
        problems += 0 if installing else self._fill_appimage(c, bold)
        for group in checks.GROUPS:
            rows = [(comp, st) for comp, st in self._results if getattr(comp, "group", "") == group]
            if not rows:
                continue
            heading = QTreeWidgetItem([group])
            heading.setFont(0, bold)
            if c.get("blue_text"):
                heading.setForeground(0, QColor(c["blue_text"]))
            self.tree.addTopLevelItem(heading)
            heading.setFirstColumnSpanned(True)     # only takes once the item is in the tree
            for comp, st in rows:
                glyph, word = WORDS[st.state]
                color_key = COLOR_KEYS[st.state]
                if st.state is State.OK and st.advice:
                    glyph, word, color_key = "▲", st.advice, "warn"
                if installing and comp.key == self._current:
                    glyph, word, color_key = SPINNER[0], self._activity[0], "blue"
                elif installing and comp.key in AFTER_INSTALL and st.state is not State.OK:
                    glyph, word, color_key = "–", "After install", "dim"
                elif installing and st.state is not State.OK:
                    # Not missing: not got to yet, or switched off for this install.
                    glyph, word = ("–", "Left out") if comp.key in self._install_skip else TO_DO
                    color_key = "dim"
                detail = st.detail + (f" → {st.available}" if st.available else "")
                if owned and comp.key == "wine":
                    glyph, word, color_key = "●", "In the AppImage", "ok"
                    detail = ("Wine " + (f"{self._appimage.wine} " if self._appimage and self._appimage.wine
                                         else "") + "inside the AppImage, which starts Affinity")
                elif owned and comp.key != "signin":    # the sign-in is the prefix's own
                    # The AppImage supersedes the manager's own idea of each
                    # piece: what is there is what the AppImage brought, and
                    # only an upgrade from a newer AppImage changes it.
                    glyph, word, color_key, detail = appimage_row(st)
                item = QTreeWidgetItem([f"{glyph} {word}", comp.title, detail, "",
                                        installlog.duration(self._elapsed(comp.key))])
                item.setTextAlignment(4, Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
                item.setForeground(4, QColor(c.get("dim") or SYSTEM_COLORS["dim"]))
                item.setData(0, Qt.ItemDataRole.UserRole, comp.key)
                item.setData(1, Qt.ItemDataRole.UserRole, comp.title)
                color = QColor(c.get(color_key) or c.get("blue_text") or SYSTEM_COLORS["ok"])
                item.setForeground(0, color)
                item.setFont(0, bold)
                tip = row_tooltip(comp.title, comp.summary,
                                  "This comes with the AppImage; an upgrade from a newer "
                                  "AppImage changes it." if owned else "")
                # Every column: the detail is the widest, and where the
                # pointer usually is.
                for col in range(self.tree.columnCount()):
                    item.setToolTip(col, (f"<p>{html.escape(detail)}</p>" + tip)
                                    if col == 2 and detail else tip)
                self.tree.addTopLevelItem(item)
                if installing or (owned and comp.key not in AFTER_INSTALL):
                    continue                    # no buttons while installing, or for the AppImage's
                # An optional piece that is not installed has a button, but is
                # no problem, and Update all leaves it out.
                optional = st.state is State.OFF
                widgets: list[QPushButton] = []
                if st.state in ACTIONS and not st.action:
                    problems += not optional    # no button: the detail says what to do
                elif st.state in ACTIONS:
                    problems += not optional
                    label = comp.action_label(st) or ACTIONS[st.state]
                    button = self._row_button(label, f"{label} {comp.title}")
                    if checks.fixable(comp):
                        fixable += not optional
                        button.setEnabled(not self.busy)
                        button.setToolTip(f"{label} {comp.title}"
                                          + (f" to {st.available}" if st.available else ""))
                        button.clicked.connect(lambda _=False, k=comp.key: self.fix_requested.emit([k]))
                    else:
                        button.setEnabled(False)
                        button.setToolTip(NOT_YET)
                    widgets.append(button)
                widgets += self._choice_buttons(comp, st)
                self._place(item, widgets)
        counted = [st for _, st in self._results if st.state is not State.OFF]
        ok = sum(1 for st in counted if st.state is State.OK)
        total = len(counted)
        parts = [f"{ok} of {total} OK"]
        if owned:
            parts = [("Runs from its AppImage: the pieces come with it and change when "
                      "it is upgraded (AppImage row, Manage)")]
        if problems:
            parts.append(f"{problems} to update or repair")
        advice = [] if owned else [comp.title for comp, st in self._results
                                   if st.state is State.OK and st.advice]
        if advice:
            parts.append(f"a suggestion for {advice[0]}" if len(advice) == 1
                         else f"{len(advice)} suggestions")
        last = self.last_start_check()
        if last:
            parts.append(last)
        changed = getattr(self, "_changed", None)
        if changed:
            parts.append(changed)
        self.summary.setText(" · ".join(parts))
        has_affinity = any(comp.key == "affinity" and st.state is State.OK for comp, st in self._results)
        self.start_button.setEnabled(has_affinity and not self.busy)
        self.update_all.setText(f"Update all ({fixable})" if fixable else "Update all")
        self.update_all.setEnabled(fixable > 0 and not self.busy)
        self.update_all.setToolTip(
            "This install runs from its AppImage, which brings its own Wine and fixes. "
            "Upgrade it from a newer AppImage, or Manage > Manage as a regular prefix."
            if owned else "Install, repair or update everything listed that the manager can.")
        self._show_resume()
        if installing:
            done, total = self._overall()
            self.install_bar.setRange(0, max(1, total))
            self.install_bar.setValue(done)
            self.install_bar.setToolTip(f"{done} of {total} done")
            self._paint_current()
        self._keep_scroll(scrolled)

    def _keep_scroll(self, scrolled: int) -> None:
        """Clearing the list scrolls it to the top. Put back where it was,
        and when the install moves on to another step, center that row, so
        the step at work stays in sight without undoing scrolling of the
        user's own while a step runs."""
        bar = self.tree.verticalScrollBar()
        if bar is not None:
            bar.setValue(scrolled)
        if not self.installing():
            self._centered = None
            return
        if self._current is None or self._current == self._centered:
            return
        item = self._row_for(self._current)
        if item is not None:
            self.tree.scrollToItem(item, QAbstractItemView.ScrollHint.PositionAtCenter)
            self._centered = self._current

    @staticmethod
    def _row_button(label: str, tip: str) -> QPushButton:
        button = QPushButton(label)
        button.setToolTip(tip)
        button.setStyleSheet("padding: 0 14px;")
        button.setFixedHeight(26)
        return button

    def _place(self, item: QTreeWidgetItem, widgets: list) -> None:
        """A row's buttons in its last column, right-aligned at their own
        width: a lone button would otherwise stretch to the widest row's."""
        if not widgets:
            return
        holder = QWidget()
        holder.setObjectName("rowButtons")
        holder.setStyleSheet("#rowButtons { background: transparent; }")   # not the app's panel fill
        holder.setFixedHeight(28)           # the row's own height, or the buttons sit low and clip
        lay = QHBoxLayout(holder)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(6)
        lay.setAlignment(Qt.AlignmentFlag.AlignVCenter)
        lay.addStretch(1)
        for w in widgets:
            lay.addWidget(w)
        holder.setEnabled(not self.busy)
        item.setSizeHint(3, QSize(holder.sizeHint().width() + 8, 34))
        self.tree.setItemWidget(item, 3, holder)

    def _choice_buttons(self, comp, st) -> list[QPushButton]:
        """A component's own choices (Check.choices): the primary one as a
        button of its own, one click; all of them in the menu of a button
        beside it."""
        choices = comp.choices(st)
        if not choices:
            return []
        ask = self.choice_requested.emit
        out = []
        primary = next((ch for ch in choices if ch.primary and ch.enabled), None)
        if primary is not None:
            first = self._row_button(primary.label, primary.tooltip or primary.label)
            first.setProperty("class", "primary")
            first.clicked.connect(lambda _=False, k=comp.key, ch=primary: ask(k, ch.key, ch.payload))
            out.append(first)
        more = self._row_button("More" if primary is not None else comp.choices_label(st),
                                f"{comp.title}: the choices")
        menu = QMenu(more)
        last_key = None
        for ch in choices:
            if last_key is not None and ch.key != last_key:
                menu.addSeparator()
            last_key = ch.key
            action = menu.addAction(ch.label)
            if action is None:
                continue
            action.setCheckable(ch.checked)
            action.setChecked(ch.checked)
            action.setEnabled(ch.enabled)
            if ch.tooltip:
                action.setToolTip(ch.tooltip)
            action.triggered.connect(lambda _=False, k=comp.key, ch=ch: ask(k, ch.key, ch.payload))
        menu.setToolTipsVisible(True)
        more.setMenu(menu)
        out.append(more)
        return out

    def _fill_appimage(self, c: dict, bold: QFont) -> int:
        """The AppImage row, for a prefix an AppImage made. 1 when it needs
        doing something about, else 0."""
        facts = self._appimage
        if facts is None:
            return 0
        heading = QTreeWidgetItem([APPIMAGE])
        heading.setFont(0, bold)
        if c.get("blue_text"):
            heading.setForeground(0, QColor(c["blue_text"]))
        self.tree.addTopLevelItem(heading)
        heading.setFirstColumnSpanned(True)
        if facts.interrupted:
            glyph, word, key = "✕", "Interrupted", "bad"
        elif facts.missing:
            glyph, word, key = "▲", "Not found", "warn"
        else:
            glyph, word, key = "●", "OK", "ok"
        detail = facts.detail()
        item = QTreeWidgetItem([f"{glyph} {word}", APPIMAGE, detail, ""])
        item.setData(1, Qt.ItemDataRole.UserRole, APPIMAGE)
        item.setForeground(0, QColor(c[key]))
        item.setFont(0, bold)
        tip = row_tooltip(APPIMAGE, "", facts.tooltip().replace("\n", "<br>")
                          .replace("<br>Double-click for more.", ""))
        for col in range(self.tree.columnCount()):
            item.setToolTip(col, (f"<p>{html.escape(detail)}</p>" + tip)
                            if col == 2 and detail else tip)
        self.tree.addTopLevelItem(item)

        ask = self.appimage_requested.emit
        if facts.interrupted:
            button = QPushButton("Finish or undo")
            button.setToolTip("An upgrade was interrupted: finish it, or go back to how it was.")
            button.clicked.connect(lambda _=False: ask("resume"))
        else:
            button = QPushButton("Manage")
            menu = QMenu(button)
            if facts.missing:
                menu.addAction("Locate the AppImage…", lambda: ask("locate"))
                menu.addAction("Download the newest AppImage…", lambda: ask("download"))
                menu.addAction("Upgrade from another AppImage…", lambda: ask("upgrade"))
                menu.addAction("Manage as a regular prefix…", lambda: ask("regular"))
                menu.addSeparator()
            else:
                menu.addAction("Download the newest AppImage…", lambda: ask("download"))
                menu.addAction("Upgrade from a newer AppImage…", lambda: ask("upgrade"))
            back = menu.addAction(
                f"Go back to Affinity {facts.previous_affinity or '?'}, kept from the last upgrade"
                if facts.previous_affinity is not None else "Go back to the previous install",
                lambda: ask("switch"))
            drop = menu.addAction(
                f"Delete the kept install ({probe.human_size(facts.previous_size)})"
                if facts.previous_affinity is not None else "Delete the kept install",
                lambda: ask("remove-previous"))
            for action in (back, drop):
                if action is not None:
                    action.setEnabled(facts.previous_affinity is not None)
            if facts.linked and not facts.missing:
                menu.addSeparator()
                menu.addAction("Locate the AppImage…", lambda: ask("locate"))
                menu.addAction("Manage as a regular prefix…", lambda: ask("regular"))
            menu.setToolTipsVisible(True)
            for action in menu.actions():
                if action.text() == "Manage as a regular prefix…":
                    action.setToolTip("Link the manager's Wine into it and look after its pieces "
                                      "like any other prefix's. It no longer needs the AppImage.")
            button.setMenu(menu)
            button.setToolTip("Upgrade this install from a newer AppImage, go back to the "
                              "install kept from the last upgrade, or delete that.")
        button.setStyleSheet("padding: 0 14px;")
        button.setFixedHeight(26)
        self._place(item, [button])
        return 1 if (facts.interrupted or facts.missing) else 0
