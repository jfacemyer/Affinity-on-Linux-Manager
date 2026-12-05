"""The selected prefix's state panel: each component, its state, what to do.

Filled by the read-only checks (setup.checks) on a background thread -- they
take about a fifth of a second, which is a visible stutter on every click if
run inline. Results for a prefix that is no longer selected are dropped.

A row's Update, Install or Repair button, and Update all, ask the window to
run checks.fix through its usual operation lock (fix_requested); the panel
does no changing itself. A component that cannot install itself from the
manager yet shows its button switched off, saying so.
"""

from __future__ import annotations

import json
import re
from pathlib import Path

from PyQt6.QtCore import QSize, Qt, QThread, pyqtSignal
from PyQt6.QtGui import QColor, QFont
from PyQt6.QtWidgets import (
    QFrame,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QPushButton,
    QTreeWidget,
    QTreeWidgetItem,
    QVBoxLayout,
)

from . import helpwindow, ui
from .setup import checks
from .setup.engine import Context, State, survey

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

_running: set[QThread] = set()


class CheckThread(QThread):
    done = pyqtSignal(str, list)  # ty: ignore[missing-argument] (the stub's quirk)

    def __init__(self, prefix: Path):
        super().__init__()
        self.prefix = Path(prefix)

    def run(self):
        try:
            results = survey(checks.components(), Context(prefix=self.prefix))
        except Exception as exc:  # noqa: BLE001 -- shown in the panel
            results = [("error", str(exc))]
        self.done.emit(str(self.prefix), results)


class StatePanel(QFrame):
    fix_requested = pyqtSignal(object)  # ty: ignore[missing-argument] -- a list of keys, or None for all
    start_requested = pyqtSignal()  # ty: ignore[missing-argument] -- the stubs mark arguments required

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setObjectName("statusCard")
        self._prefix: Path | None = None
        self._results: list = []
        self.reports: Path | None = None      # where Start and check keeps its results
        self.busy = False                     # an operation holds the manager's lock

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
        for b in (self.check_button, self.start_button, self.update_all):
            head.addWidget(b)
        lay.addLayout(head)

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
        self.tree.setColumnCount(4)
        self.tree.setHeaderLabels(["", "Component", "State", ""])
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
        header.setStretchLastSection(False)
        self.tree.itemDoubleClicked.connect(self._more_about)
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
        self._prefix = Path(path)
        self._results = []
        self.tree.clear()
        self.show()
        self.refresh()

    def refresh(self) -> None:
        if self._prefix is None:
            return
        self.summary.setText("Checking…")
        self.check_button.setEnabled(False)
        self.update_all.setEnabled(False)
        self.start_button.setEnabled(False)
        thread = CheckThread(self._prefix)
        thread.done.connect(self._checked)
        _running.add(thread)
        thread.finished.connect(lambda: _running.discard(thread))
        thread.start()

    def _checked(self, prefix: str, results: list) -> None:
        if self._prefix is None or prefix != str(self._prefix):
            return                      # a prefix that is no longer selected
        self.check_button.setEnabled(True)
        if results and results[0][0] == "error":
            self.summary.setText(f"Could not check this prefix: {results[0][1]}")
            self.tree.clear()
            return
        self._results = results
        self._fill()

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
        if self._results:
            self._fill()
        elif busy:
            self.update_all.setEnabled(False)
            self.start_button.setEnabled(False)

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
        # Exactly <folder name>-<timestamp>.json: "Test-*" would also match
        # "Test-2-...". And the report names its prefix, which settles two
        # prefixes with the same folder name in different places.
        pattern = re.compile(re.escape(self._prefix.name) + r"-\d{4}-\d{2}-\d{2}T\d{6}\.json")
        saved = sorted(f for f in self.reports.glob(f"{self._prefix.name}-*.json")
                       if pattern.fullmatch(f.name))
        data = None
        for f in reversed(saved):
            try:
                candidate = json.loads(f.read_text())
            except (OSError, ValueError):
                continue
            if Path(str(candidate.get("prefix", ""))).expanduser().resolve() == self._prefix.expanduser().resolve():
                data = candidate
                break
        if data is None:
            return ""
        states = {f.get("state") for f in data.get("findings", [])}
        word = ("problems found" if "problem" in states else
                "some things unknown" if "unknown" in states else "all OK")
        when = str(data.get("started", "")).replace("T", " ")[:16]
        return f"Last started and checked {when}: {word}"

    def restyle(self) -> None:
        """After a theme change: the state colors come from the theme."""
        if self._results:
            self._fill()

    def _colors(self) -> dict[str, str]:
        return ui.colors() or SYSTEM_COLORS

    def _fill(self) -> None:
        c = self._colors()
        self.tree.clear()
        bold = QFont(self.tree.font())
        bold.setBold(True)
        problems = fixable = 0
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
                detail = st.detail + (f" → {st.available}" if st.available else "")
                item = QTreeWidgetItem([f"{glyph} {word}", comp.title, detail, ""])
                item.setData(1, Qt.ItemDataRole.UserRole, comp.title)
                color = QColor(c[COLOR_KEYS[st.state]])
                item.setForeground(0, color)
                item.setFont(0, bold)
                tip = comp.summary + "\nDouble-click for more."
                item.setToolTip(1, tip)
                item.setToolTip(2, detail)
                self.tree.addTopLevelItem(item)
                # An optional piece that is not installed has a button, but is
                # no problem, and Update all leaves it out.
                optional = st.state is State.OFF
                if st.state in ACTIONS and not st.action:
                    problems += not optional    # no button: the detail says what to do
                elif st.state in ACTIONS:
                    problems += not optional
                    label = comp.action_label(st) or ACTIONS[st.state]
                    button = QPushButton(label)
                    button.setStyleSheet("padding: 0 14px;")
                    button.setFixedHeight(26)
                    item.setSizeHint(3, QSize(button.sizeHint().width() + 8, 34))
                    if checks.fixable(comp):
                        fixable += not optional
                        button.setEnabled(not self.busy)
                        button.setToolTip(f"{label} {comp.title}"
                                          + (f" to {st.available}" if st.available else ""))
                        button.clicked.connect(lambda _=False, k=comp.key: self.fix_requested.emit([k]))
                    else:
                        button.setEnabled(False)
                        button.setToolTip(NOT_YET)
                    self.tree.setItemWidget(item, 3, button)
        counted = [st for _, st in self._results if st.state is not State.OFF]
        ok = sum(1 for st in counted if st.state is State.OK)
        total = len(counted)
        parts = [f"{ok} of {total} OK"]
        if problems:
            parts.append(f"{problems} to update or repair")
        last = self.last_start_check()
        if last:
            parts.append(last)
        self.summary.setText(" · ".join(parts))
        has_affinity = any(comp.key == "affinity" and st.state is State.OK for comp, st in self._results)
        self.start_button.setEnabled(has_affinity and not self.busy)
        self.update_all.setText(f"Update all ({fixable})" if fixable else "Update all")
        self.update_all.setEnabled(fixable > 0 and not self.busy)
