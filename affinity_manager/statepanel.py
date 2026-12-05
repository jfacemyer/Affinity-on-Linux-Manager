"""The selected prefix's state panel: each component, its state, what to do.

Filled by the read-only checks (setup.checks) on a background thread -- they
take about a fifth of a second, which is a visible stutter on every click if
run inline. Results for a prefix that is no longer selected are dropped.

A row's Update, Install or Repair button, and Update all, ask the window to
run checks.fix through its usual operation lock (fix_requested); the panel
does no changing itself. A component that cannot install itself from the
manager yet shows its button switched off, saying so.

A prefix made by or from an AppImage gets one more row, AppImage: where it
came from, the install kept from its last upgrade, and an interrupted
upgrade. Its menu asks the window to upgrade, go back, delete the kept
install or locate the AppImage (appimage_requested).
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass
from pathlib import Path

from PyQt6.QtCore import QSize, Qt, QThread, pyqtSignal
from PyQt6.QtGui import QColor, QFont
from PyQt6.QtWidgets import (
    QApplication,
    QFrame,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QMenu,
    QPushButton,
    QTreeWidget,
    QTreeWidgetItem,
    QVBoxLayout,
    QWidget,
)

from . import affinityupdate, appimage, appimagerun, helpwindow, probe, ui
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

    @property
    def missing(self) -> bool:
        return self.linked and self.image is None

    def detail(self) -> str:
        if self.interrupted:
            return self.interrupted + " Finish it, or go back to how it was."
        if self.missing:
            return ("The AppImage it runs from is not where it was"
                    + (f" ({self.image_was})" if self.image_was else "") + ". Locate it.")
        parts = [f"From AppImage {self.version}" + (f", built {self.built[:10]}" if self.built else "")]
        parts.append("runs from it" if self.linked else "self-contained")
        if self.previous_affinity is not None:
            parts.append(f"Affinity {self.previous_affinity or '?'} kept to go back to "
                         f"({probe.human_size(self.previous_size)})")
        return " · ".join(parts)

    def tooltip(self) -> str:
        lines = [("Runs from its AppImage: Wine is inside the AppImage file, which "
                  "starts it and offers each newer AppImage's upgrade.") if self.linked else
                 ("Self-contained: the AppImage's Wine was copied in, so it runs "
                  "without the AppImage, like any managed prefix.")]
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
    # "resume", "upgrade", "switch", "remove-previous" or "locate"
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
        self._appimage = None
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
        out: dict = {"affinity_latest": affinityupdate.latest()}
        screen = QApplication.primaryScreen()
        if screen is not None:
            out["desktop_scale"] = screen.devicePixelRatio() or 1.0
        return out

    def planned(self) -> list[str]:
        """What Update all would do, from the last check: "Repair WinRT
        metadata", one line per row, in order (decision 18: it says first)."""
        out = []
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
        if self._results or self._appimage:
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
                color_key = COLOR_KEYS[st.state]
                if st.state is State.OK and st.advice:
                    glyph, word, color_key = "▲", st.advice, "warn"
                detail = st.detail + (f" → {st.available}" if st.available else "")
                item = QTreeWidgetItem([f"{glyph} {word}", comp.title, detail, ""])
                item.setData(1, Qt.ItemDataRole.UserRole, comp.title)
                color = QColor(c[color_key])
                item.setForeground(0, color)
                item.setFont(0, bold)
                tip = comp.summary + "\nDouble-click for more."
                item.setToolTip(1, tip)
                item.setToolTip(2, detail)
                self.tree.addTopLevelItem(item)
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
        problems += self._fill_appimage(c, bold)
        counted = [st for _, st in self._results if st.state is not State.OFF]
        ok = sum(1 for st in counted if st.state is State.OK)
        total = len(counted)
        parts = [f"{ok} of {total} OK"]
        if problems:
            parts.append(f"{problems} to update or repair")
        advice = [comp.title for comp, st in self._results if st.state is State.OK and st.advice]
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
        item.setToolTip(1, facts.tooltip())
        item.setToolTip(2, detail)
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
                menu.addSeparator()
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
            button.setMenu(menu)
            button.setToolTip("Upgrade this install from a newer AppImage, go back to the "
                              "install kept from the last upgrade, or delete that.")
        button.setStyleSheet("padding: 0 14px;")
        button.setFixedHeight(26)
        self._place(item, [button])
        return 1 if (facts.interrupted or facts.missing) else 0
