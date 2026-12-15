"""The Manager Files window's words about what cannot be had back (R17)."""
from pathlib import Path

from PyQt6.QtCore import Qt
from PyQt6.QtWidgets import QApplication, QMessageBox

from affinity_manager import managerfiles, managerfilesview
from affinity_manager.managerfiles import Entry

QAPP = QApplication.instance() or QApplication([])


def test_removing_an_older_installer_warns_that_it_cannot_be_downloaded_again(monkeypatch):
    entries = [Entry(managerfiles.INSTALLERS, "Affinity 3.2.0", Path("/k/a.exe"), 650 << 20,
                     "Kept to install this version again", "kept-installer")]
    dialog = managerfilesview.ManagerFilesDialog(None, lambda: entries, lambda chosen: (0, []))
    assert "except an older Affinity installer" in dialog.findChildren(
        managerfilesview.QLabel)[0].text()
    for i in range(dialog.tree.topLevelItemCount()):
        item = dialog.tree.topLevelItem(i)
        if item is not None and item.data(0, Qt.ItemDataRole.UserRole) is not None:
            item.setCheckState(0, Qt.CheckState.Checked)
    asked = []
    monkeypatch.setattr(managerfilesview.QMessageBox, "question",
                        lambda *a, **k: asked.append(a[2]) or QMessageBox.StandardButton.Cancel)
    dialog._remove_ticked()
    assert asked and "Affinity 3.2.0: only Affinity's current release can be downloaded again" in asked[0]
