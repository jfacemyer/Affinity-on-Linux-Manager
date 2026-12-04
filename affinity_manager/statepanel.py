"""The selected prefix's state panel: each component, its state, what to do.

Filled by the read-only checks (setup.checks) on a background thread -- they
take about a fifth of a second, which is a visible stutter on every click if
run inline. Results for a prefix that is no longer selected are dropped.

Read-only for now: Check now works; the Update, Install and Repair buttons are
shown but off until each component can install itself.
"""

from __future__ import annotations

from pathlib import Path

from PyQt6.QtCore import Qt, QThread, pyqtSignal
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

from . import ui
from .setup import checks
from .setup.engine import Context, State, survey

WORDS = {State.OK: ("●", "OK"), State.OUTDATED: ("▲", "Update"), State.MISSING: ("○", "Missing"),
         State.BROKEN: ("✕", "Needs repair"), State.UNKNOWN: ("?", "Unknown")}
COLOR_KEYS = {State.OK: "ok", State.OUTDATED: "warn", State.MISSING: "bad",
              State.BROKEN: "bad", State.UNKNOWN: "dim"}
ACTIONS = {State.OUTDATED: "Update", State.MISSING: "Install", State.BROKEN: "Repair"}
# For System, which has no color table: readable on light and dark desktops alike.
SYSTEM_COLORS = {"ok": "#2E9D5B", "warn": "#B07800", "bad": "#D0342C", "dim": "#808080",
                 "blue_text": ""}
NOT_YET = "Not built yet: this panel only checks, for now."

_running: set[QThread] = set()


class CheckThread(QThread):
    done = pyqtSignal(str, list)  # ty: ignore[missing-argument]  (the stub's quirk)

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
    def __init__(self, parent=None):
        super().__init__(parent)
        self.setObjectName("statusCard")
        self._prefix: Path | None = None
        self._results: list = []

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
        self.start_button.setToolTip(NOT_YET)
        self.start_button.setEnabled(False)
        self.update_all = QPushButton("Update all")
        self.update_all.setProperty("class", "primary")
        self.update_all.setToolTip(NOT_YET)
        self.update_all.setEnabled(False)
        for b in (self.check_button, self.start_button, self.update_all):
            head.addWidget(b)
        lay.addLayout(head)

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
        problems = 0
        for group in checks.GROUPS:
            rows = [(comp, st) for comp, st in self._results if getattr(comp, "group", "") == group]
            if not rows:
                continue
            heading = QTreeWidgetItem(["", group])
            heading.setFirstColumnSpanned(True)
            heading.setFont(0, bold)
            if c.get("blue_text"):
                heading.setForeground(0, QColor(c["blue_text"]))
            self.tree.addTopLevelItem(heading)
            heading.setText(0, group)
            heading.setText(1, "")
            for comp, st in rows:
                glyph, word = WORDS[st.state]
                detail = st.detail + (f"  →  {st.available}" if st.available else "")
                item = QTreeWidgetItem([f"{glyph} {word}", comp.title, detail, ""])
                color = QColor(c[COLOR_KEYS[st.state]])
                item.setForeground(0, color)
                item.setFont(0, bold)
                tip = comp.summary
                item.setToolTip(1, tip)
                item.setToolTip(2, detail)
                self.tree.addTopLevelItem(item)
                if st.state in ACTIONS:
                    problems += 1
                    button = QPushButton(ACTIONS[st.state])
                    button.setEnabled(False)
                    button.setToolTip(NOT_YET)
                    button.setStyleSheet("padding: 2px 12px; margin: 2px 0;")
                    self.tree.setItemWidget(item, 3, button)
        ok = sum(1 for _, st in self._results if st.state is State.OK)
        total = len(self._results)
        parts = [f"{ok} of {total} OK"]
        if problems:
            parts.append(f"{problems} to update or repair")
        self.summary.setText(" · ".join(parts))
        self.update_all.setText(f"Update all ({problems})" if problems else "Update all")
