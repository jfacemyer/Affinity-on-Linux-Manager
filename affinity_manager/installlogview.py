"""The Install log window: each install and update run on one prefix, and
for the chosen run, every step with what it did and how long it took."""

from __future__ import annotations

from datetime import datetime

from PyQt6.QtCore import Qt
from PyQt6.QtGui import QColor, QFont
from PyQt6.QtWidgets import (
    QDialog,
    QDialogButtonBox,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QListWidget,
    QListWidgetItem,
    QPushButton,
    QSplitter,
    QTreeWidget,
    QTreeWidgetItem,
    QVBoxLayout,
    QWidget,
)

from . import installlog, opener, prefixlog, ui
from .setup.engine import State

RESULTS = {installlog.DONE: ("●", "Done", "ok"), installlog.CANCELLED: ("–", "Cancelled", "warn"),
           installlog.FAILED: ("✕", "Failed", "bad"),
           installlog.PAUSED: ("‖", "Paused; resumed in a later run", "warn"),
           installlog.SKIPPED: ("▲", "Failed; optional, left out", "warn")}
COLORS = {"ok": "#2E9D5B", "warn": "#B07800", "bad": "#D0342C", "dim": "#808080"}


def state_word(value: str) -> str:
    """"missing" as the state panel says it: "Missing"."""
    from .statepanel import WORDS
    try:
        return WORDS[State(value)][1]
    except (ValueError, KeyError):
        return value


def when(iso: str) -> str:
    """"Dec 7, 14:05", in local time."""
    try:
        return datetime.fromisoformat(iso).astimezone().strftime("%b %-d, %H:%M")
    except (TypeError, ValueError):
        return iso or "?"


class InstallLogDialog(QDialog):
    def __init__(self, parent, prefix_name: str):
        super().__init__(parent)
        self.setWindowTitle(f"Install log: {prefix_name}")
        self.setModal(True)
        ui.apply(self)
        self.name = prefix_name
        self.runs = list(reversed(installlog.runs(prefix_name)))      # newest first

        lay = QVBoxLayout(self)
        intro = QLabel("Every install and update run on this prefix, newest first. Choose one "
                       "to see each step: what it did and how long it took.")
        intro.setObjectName("descriptionLabel")
        intro.setWordWrap(True)
        lay.addWidget(intro)

        split = QSplitter(Qt.Orientation.Horizontal)
        self.list = QListWidget()
        for run in self.runs:
            glyph, word, _ = RESULTS.get(run.get("result", ""), ("?", run.get("result", ""), "dim"))
            item = QListWidgetItem(f"{glyph} {when(run.get('started', ''))}  {run.get('operation', '')}\n"
                                   f"    {word} · {installlog.duration(run.get('seconds'))}")
            item.setForeground(QColor(COLORS[RESULTS.get(run.get("result", ""), ("", "", "dim"))[2]]))
            self.list.addItem(item)
        self.list.currentRowChanged.connect(self._show)
        split.addWidget(self.list)

        right = QWidget()
        rl = QVBoxLayout(right)
        rl.setContentsMargins(8, 0, 0, 0)
        self.heading = QLabel("")
        bold = QFont(self.heading.font())
        bold.setBold(True)
        bold.setPointSizeF(bold.pointSizeF() * 1.15)
        self.heading.setFont(bold)
        rl.addWidget(self.heading)
        self.facts = QLabel("")
        self.facts.setWordWrap(True)
        self.facts.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        rl.addWidget(self.facts)
        self.steps = QTreeWidget()
        self.steps.setColumnCount(4)
        self.steps.setHeaderLabels(["", "Step", "Result", "Time"])
        self.steps.setRootIsDecorated(False)
        self.steps.setIndentation(0)
        header = self.steps.header()
        assert header is not None
        header.setSectionResizeMode(0, QHeaderView.ResizeMode.ResizeToContents)
        header.setSectionResizeMode(1, QHeaderView.ResizeMode.ResizeToContents)
        header.setSectionResizeMode(2, QHeaderView.ResizeMode.Stretch)
        header.setSectionResizeMode(3, QHeaderView.ResizeMode.ResizeToContents)
        header.setStretchLastSection(False)
        rl.addWidget(self.steps, 1)
        split.addWidget(right)
        self.list.setMinimumWidth(300)
        split.setStretchFactor(0, 2)
        split.setStretchFactor(1, 5)
        lay.addWidget(split, 1)

        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Close)
        full = QPushButton("Open the full log")
        full.setToolTip("The text log: every line every operation on this prefix wrote.")
        full.clicked.connect(lambda: opener.open_url(prefixlog.path_for(self.name).as_uri()))
        full.setEnabled(prefixlog.path_for(self.name).is_file())
        buttons.addButton(full, QDialogButtonBox.ButtonRole.ActionRole)
        buttons.rejected.connect(self.reject)
        bottom = QHBoxLayout()
        bottom.addWidget(buttons)
        lay.addLayout(bottom)

        self.resize(920, 560)
        if self.runs:
            self.list.setCurrentRow(0)
        else:
            self.heading.setText("No runs recorded yet")

    def _show(self, row: int) -> None:
        self.steps.clear()
        if not 0 <= row < len(self.runs):
            return
        run = self.runs[row]
        _glyph, word, _color = RESULTS.get(run.get("result", ""), ("?", run.get("result", ""), "dim"))
        self.heading.setText(f"{run.get('operation', '')}: {word.lower()}")
        steps = run.get("steps") or []
        timed = sum(s.get("seconds") or 0 for s in steps)
        lines = [f"Started {when(run.get('started', ''))}, finished {when(run.get('finished', ''))}: "
                 f"{installlog.duration(run.get('seconds'))} in all"
                 + (f", {installlog.duration(timed)} of it in the steps"
                   if steps and (run.get("seconds") or 0) - timed > 5 else "") + "."]
        if run.get("error"):
            lines.append(f"Stopped: {run['error']}")
        if not steps:
            lines.append("No step ran: everything was already done, or it stopped before the first.")
        self.facts.setText("\n".join(lines))
        for s in steps:
            g, w, c = RESULTS.get(s.get("result", ""), ("?", s.get("result", ""), "dim"))
            change = ""
            if s.get("before") and s.get("after"):
                change = f"{state_word(s['before'])} → {state_word(s['after'])}"
            result = " · ".join(p for p in (w if s.get("result") != installlog.DONE else "", change,
                                            s.get("detail", "")) if p) or w
            item = QTreeWidgetItem([g, s.get("title", s.get("key", "")), result,
                                    installlog.duration(s.get("seconds"))])
            item.setForeground(0, QColor(COLORS[c]))
            item.setToolTip(2, result)
            item.setTextAlignment(3, Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
            self.steps.addTopLevelItem(item)
