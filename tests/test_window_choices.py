"""A state panel row's choices, from the main window.

Change Wine (decision 17): a newer revision in place, another version on a
copy by default, in place only after a second yes. Update Affinity (decision
16): in place after a backup, or on a copy; Undo update asks first."""
import os
import sys
import types
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import pytest
from PyQt6.QtWidgets import QApplication, QMessageBox

import AffinityLinuxManager as app

QAPP = QApplication.instance() or QApplication(sys.argv)
ENTRY = {"name": "Work", "path": "/nowhere/Work"}
YES, CANCEL = QMessageBox.StandardButton.Yes, QMessageBox.StandardButton.Cancel


@pytest.fixture
def win():
    calls = []
    w = types.SimpleNamespace(calls=calls)
    w._change_wine_in = lambda name, path, build, copy_of=None: calls.append(("change", name, build, copy_of))
    w.clone_selected = lambda entry, **kw: calls.append(("clone", entry["name"], kw))
    return w


def pick(monkeypatch, which):
    """message_box answers by clicking the button whose text starts with which."""
    def fake(parent, icon, title, text):
        box = QMessageBox()
        box.setText(text)

        def exec_():
            for b in box.buttons():
                if which and b.text().startswith(which):
                    box.clickedButton = lambda b=b: b
                    return 0
            box.clickedButton = lambda: None
            return 0
        box.exec = exec_
        return box
    monkeypatch.setattr(app, "message_box", fake)


def test_a_newer_revision_changes_in_place_without_asking(win, monkeypatch):
    monkeypatch.setattr(app, "message_box", lambda *a: pytest.fail("asked"))
    app.ManagerWindow.change_wine(win, ENTRY, "build", {"id": "11.22-r4", "kind": "revision"})
    assert win.calls == [("change", "Work", "11.22-r4", None)]


def test_another_version_defaults_to_a_copy_and_changes_the_copy(win, monkeypatch):
    pick(monkeypatch, "Change a copy")
    app.ManagerWindow.change_wine(win, ENTRY, "build",
                                  {"id": "11.21-r6", "kind": "version", "from": "11.22-r3"})
    (kind, name, kw), = win.calls
    assert (kind, name, kw["suggested_name"]) == ("clone", "Work", "Work Wine 11.21-r6")
    assert "11.22-r3" in kw["purpose"]
    kw["then"]("Work Wine 11.21-r6", "/nowhere/copy")
    assert win.calls[-1] == ("change", "Work Wine 11.21-r6", "11.21-r6", "Work")


def test_in_place_needs_a_second_yes(win, monkeypatch):
    pick(monkeypatch, "Change this prefix")
    monkeypatch.setattr(QMessageBox, "warning", staticmethod(lambda *a, **k: CANCEL))
    app.ManagerWindow.change_wine(win, ENTRY, "build", {"id": "11.21-r6", "kind": "version"})
    assert win.calls == []
    monkeypatch.setattr(QMessageBox, "warning", staticmethod(lambda *a, **k: YES))
    app.ManagerWindow.change_wine(win, ENTRY, "build", {"id": "11.21-r6", "kind": "version"})
    assert win.calls == [("change", "Work", "11.21-r6", None)]


def test_cancel_changes_nothing(win, monkeypatch):
    pick(monkeypatch, None)
    app.ManagerWindow.change_wine(win, ENTRY, "build", {"id": "11.21-r6", "kind": "version"})
    assert win.calls == []


def test_undo_asks_then_points_back(win, monkeypatch):
    monkeypatch.setattr(QMessageBox, "question", staticmethod(lambda *a, **k: YES))
    app.ManagerWindow.change_wine(win, ENTRY, "undo", {"to": "11.22-r3"})
    assert win.calls == [("change", "Work", None, None)]


# ── Update Affinity from the window (decision 16) ───────────────────────────

@pytest.fixture
def upd(monkeypatch):
    calls = []
    w = types.SimpleNamespace(calls=calls)
    w._update_affinity_in = lambda name, path, backup, copy_of=None, installer=None: calls.append(
        ("update", name, backup, copy_of) + ((installer,) if installer else ()))
    w._update_affinity_from_file = lambda entry, version: \
        app.ManagerWindow._update_affinity_from_file(w, entry, version)  # ty: ignore[invalid-argument-type]
    w._undo_affinity_update = lambda name, path: calls.append(("undo", name))
    w.clone_selected = lambda entry, **kw: calls.append(("clone", entry["name"], kw))
    w._update_affinity_copy = lambda entry, target, version: app.ManagerWindow._update_affinity_copy(
        w, entry, target, version)
    monkeypatch.setattr(app.probe, "affinity_version", lambda _p: "3.3.3.5004")
    monkeypatch.setattr(app.backups, "default_location", lambda: Path("/backups"))
    return w


def test_update_backs_up_and_runs_in_place(upd, monkeypatch):
    pick(monkeypatch, "Update")
    app.ManagerWindow.update_affinity(upd, ENTRY, "update", "3.3.4.5100")
    assert upd.calls == [("update", "Work", True, None)]


def test_update_a_copy_instead_clones_then_updates_the_copy_without_a_backup(upd, monkeypatch):
    pick(monkeypatch, "Update a copy instead")
    app.ManagerWindow.update_affinity(upd, ENTRY, "update", "3.3.4.5100")
    (kind, name, kw), = upd.calls
    assert (kind, name, kw["suggested_name"]) == ("clone", "Work", "Work 3.3.4.5100")
    kw["then"]("Work 3.3.4.5100", "/nowhere/copy")
    assert upd.calls[-1] == ("update", "Work 3.3.4.5100", False, "Work")


def test_the_menus_update_a_copy_goes_straight_to_the_clone(upd, monkeypatch):
    monkeypatch.setattr(app, "message_box", lambda *a: pytest.fail("asked"))
    app.ManagerWindow.update_affinity(upd, ENTRY, "update-copy", "3.3.4.5100")
    assert upd.calls[0][0] == "clone"


def test_undo_update_asks_first(upd, monkeypatch):
    monkeypatch.setattr(QMessageBox, "question", staticmethod(lambda *a, **k: CANCEL))
    app.ManagerWindow.update_affinity(upd, ENTRY, "undo", "3.3.3.5004")
    assert upd.calls == []
    monkeypatch.setattr(QMessageBox, "question", staticmethod(lambda *a, **k: YES))
    app.ManagerWindow.update_affinity(upd, ENTRY, "undo", "3.3.3.5004")
    assert upd.calls == [("undo", "Work")]


def test_update_from_an_installer_file_of_his_own(upd, monkeypatch):
    """R26: the old Update and AffinityUpdater.sh took a file he had."""
    monkeypatch.setattr(app.QFileDialog, "getOpenFileName",
                        staticmethod(lambda *a, **k: ("/dl/affinity-x64-3.3.5.exe", "")))
    monkeypatch.setattr(app.uistate, "remember_dir", lambda *a: None)
    monkeypatch.setattr(QMessageBox, "question", staticmethod(lambda *a, **k: YES))
    app.ManagerWindow.update_affinity(upd, ENTRY, "update-file", None)
    assert upd.calls == [("update", "Work", True, None, "/dl/affinity-x64-3.3.5.exe")]
