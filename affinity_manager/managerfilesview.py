"""The Manager Files window: what the manager keeps outside the prefixes,
grouped, with what each thing is for, and removal of what is ticked."""

from __future__ import annotations

from collections.abc import Callable

from PyQt6.QtCore import Qt, QTimer
from PyQt6.QtGui import QColor, QFont
from PyQt6.QtWidgets import (
    QDialog,
    QDialogButtonBox,
    QHeaderView,
    QLabel,
    QMessageBox,
    QPushButton,
    QTreeWidget,
    QTreeWidgetItem,
    QVBoxLayout,
)

from . import managerfiles, opener, probe, ui
from .managerfiles import Entry

# Ticked by "Tick the spare ones": things nothing will miss.
SPARE = {"Already unpacked in the store", "A download that never finished",
         "An unpack that never finished", "An Affinity download that never finished",
         "Not in the catalog any more",
         ("Downloaded by an install that did not get to its Affinity step; a new install "
          "downloads the current release again")}

ITEM, SIZE, WHEN, WHAT = range(4)


class ManagerFilesDialog(QDialog):
    def __init__(self, parent, load: Callable[[], list[Entry]],
                 remove: Callable[[list[Entry]], tuple[int, list[str]] | None]):
        super().__init__(parent)
        self.setWindowTitle("Manager Files")
        self.setModal(True)
        ui.apply(self)
        self._load, self._remove = load, remove
        self.entries: list[Entry] = []

        lay = QVBoxLayout(self)
        intro = QLabel(
            "What the manager keeps outside the prefixes: the shared Wine builds and pieces, "
            "downloads, kept Affinity installers and the caches around them. Tick what to "
            "remove; anything still in use cannot be ticked, and hovering over it says why. "
            "Everything here can be downloaded again except an older Affinity installer: "
            "only Affinity's current release can be downloaded.")
        intro.setObjectName("descriptionLabel")
        intro.setWordWrap(True)
        lay.addWidget(intro)

        self.tree = QTreeWidget()
        self.tree.setColumnCount(4)
        self.tree.setHeaderLabels(["Item", "Size", "When", "What it is"])
        self.tree.setRootIsDecorated(False)
        self.tree.setIndentation(0)
        self.tree.setUniformRowHeights(True)
        header = self.tree.header()
        assert header is not None
        header.setSectionResizeMode(ITEM, QHeaderView.ResizeMode.ResizeToContents)
        header.setSectionResizeMode(SIZE, QHeaderView.ResizeMode.ResizeToContents)
        header.setSectionResizeMode(WHEN, QHeaderView.ResizeMode.ResizeToContents)
        header.setSectionResizeMode(WHAT, QHeaderView.ResizeMode.Stretch)
        header.setStretchLastSection(True)
        self.tree.itemChanged.connect(lambda *_: self._retotal())
        self.tree.currentItemChanged.connect(lambda *_: self._current_changed())
        lay.addWidget(self.tree, 1)

        self.total = QLabel()
        self.total.setObjectName("descriptionLabel")
        lay.addWidget(self.total)

        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Close)
        self.spare_button = QPushButton("Tick the spare ones")
        self.spare_button.setToolTip(
            "Downloads already unpacked, leftovers of downloads and unpacks that never "
            "finished, and downloads the manager no longer uses. Not Wine builds, "
            "installers or caches: those are yours to choose.")
        self.spare_button.clicked.connect(self._tick_spare)
        self.folder_button = QPushButton("Open folder")
        self.folder_button.setToolTip("Show the chosen item in the file manager.")
        self.folder_button.clicked.connect(self._open_folder)
        self.remove_button = QPushButton("Remove ticked…")
        self.remove_button.setToolTip(
            "Remove the ticked items, after asking. Each is checked again first: anything a "
            "prefix has started using since this list was made is kept.")
        self.remove_button.clicked.connect(self._remove_ticked)
        for b in (self.spare_button, self.folder_button, self.remove_button):
            buttons.addButton(b, QDialogButtonBox.ButtonRole.ActionRole)
        buttons.rejected.connect(self.reject)
        lay.addWidget(buttons)

        # A download going on is followed while the window is open: its size
        # and how far it has got, every second, and the list read again
        # when it finishes (its file is renamed or unpacked then).
        self.live = QTimer(self)
        self.live.setInterval(1000)
        self.live.timeout.connect(self._follow)

        self.resize(1100, 640)
        self.reload()

    # ── filling ──
    def reload(self) -> None:
        # A tick holds only while the row says the same: one whose status
        # changed (an install took the file meanwhile) comes back unticked.
        ticked = {(e.path, e.status) for e in self.ticked()} if self.entries else set()
        self.entries = self._load()
        self.tree.blockSignals(True)
        self.tree.clear()
        bold = QFont(self.tree.font())
        bold.setBold(True)
        colors = ui.colors() or {}
        for group in managerfiles.GROUPS:
            rows = [e for e in self.entries if e.group == group]
            if not rows:
                continue
            heading = QTreeWidgetItem([group, probe.human_size(sum(e.size for e in rows)), "", ""])
            heading.setFont(0, bold)
            heading.setFont(1, bold)
            if colors.get("blue_text"):
                heading.setForeground(0, QColor(colors["blue_text"]))
            heading.setFlags(Qt.ItemFlag.ItemIsEnabled)
            heading.setTextAlignment(1, Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
            self.tree.addTopLevelItem(heading)
            for e in rows:
                row = QTreeWidgetItem([e.title, probe.human_size(e.size), e.when, e.status])
                row.setData(0, Qt.ItemDataRole.UserRole, e)
                row.setTextAlignment(1, Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
                tip = str(e.path) + ("" if e.removable else f"\n\nKept: {e.kept_because}.")
                for col in range(4):
                    row.setToolTip(col, tip)
                if e.removable:
                    row.setCheckState(0, Qt.CheckState.Checked if (e.path, e.status) in ticked
                                      else Qt.CheckState.Unchecked)
                else:
                    row.setFlags(Qt.ItemFlag.ItemIsEnabled | Qt.ItemFlag.ItemIsSelectable)
                    row.setForeground(WHAT, QColor("#808080"))
                self.tree.addTopLevelItem(row)
        self.tree.blockSignals(False)
        self._retotal()
        self._current_changed()
        if any(e.live for e in self.entries):
            self.live.start()
        else:
            self.live.stop()

    def _follow(self) -> None:
        """Each download going on: its size now; the whole list again once
        one has finished."""
        for row in self._rows():
            e = row.data(0, Qt.ItemDataRole.UserRole)
            if not e.live:
                continue
            try:
                size = e.path.stat().st_size
            except OSError:
                self.reload()
                return
            row.setText(SIZE, probe.human_size(size))
            row.setText(WHEN, managerfiles.progress_text(e, size))

    def _rows(self) -> list[QTreeWidgetItem]:
        items = (self.tree.topLevelItem(i) for i in range(self.tree.topLevelItemCount()))
        return [r for r in items if r is not None and isinstance(r.data(0, Qt.ItemDataRole.UserRole), Entry)]

    def ticked(self) -> list[Entry]:
        return [r.data(0, Qt.ItemDataRole.UserRole) for r in self._rows()
                if r.data(0, Qt.ItemDataRole.UserRole).removable
                and r.checkState(0) == Qt.CheckState.Checked]

    def _retotal(self) -> None:
        everything = sum(e.size for e in self.entries)
        spare = sum(e.size for e in self.entries if e.removable)
        chosen = self.ticked()
        self.total.setText(
            f"{probe.human_size(everything)} in all, of which {probe.human_size(spare)} could be "
            f"removed. Ticked: {len(chosen)}, {probe.human_size(sum(e.size for e in chosen))}.")
        self.remove_button.setEnabled(bool(chosen))

    def _current_changed(self) -> None:
        item = self.tree.currentItem()
        self.folder_button.setEnabled(
            item is not None and isinstance(item.data(0, Qt.ItemDataRole.UserRole), Entry))

    # ── actions ──
    def _tick_spare(self) -> None:
        self.tree.blockSignals(True)
        for r in self._rows():
            e = r.data(0, Qt.ItemDataRole.UserRole)
            if e.removable and e.status in SPARE:
                r.setCheckState(0, Qt.CheckState.Checked)
        self.tree.blockSignals(False)
        self._retotal()

    def _open_folder(self) -> None:
        item = self.tree.currentItem()
        e = item.data(0, Qt.ItemDataRole.UserRole) if item is not None else None
        if isinstance(e, Entry):
            opener.open_folder(e.path if e.path.is_dir() else e.path.parent)

    def _remove_ticked(self) -> None:
        chosen = self.ticked()
        if not chosen:
            return
        size = probe.human_size(sum(e.size for e in chosen))
        wine = [e.title for e in chosen if e.group == managerfiles.WINE and e.kind == "store-wine"]
        extra = (f"\n\n{', '.join(wine)}: Change Wine and Undo download it again if it is "
                 "wanted later." if wine else "")
        kept = [e.title for e in chosen if e.group == managerfiles.INSTALLERS
                and e.kind == "kept-installer"]
        if kept:
            extra += (f"\n\n{', '.join(kept)}: only Affinity's current release can be "
                      "downloaded again. An older version removed here cannot be installed "
                      "again or gone back to.")
        if QMessageBox.question(
            self, "Remove these?",
            f"Permanently remove {len(chosen)} item(s), freeing about {size}.{extra}\n\n"
            "There is no undo.",
            QMessageBox.StandardButton.Ok | QMessageBox.StandardButton.Cancel,
            QMessageBox.StandardButton.Cancel,
        ) != QMessageBox.StandardButton.Ok:
            return
        result = self._remove(chosen)
        if result is None:              # refused: the caller said why
            return
        freed, problems = result
        self.reload()
        if problems:
            QMessageBox.warning(self, "Some items were kept",
                                f"Freed {probe.human_size(freed)}.\n\n" + "\n".join(problems[:8]))
