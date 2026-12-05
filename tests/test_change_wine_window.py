"""Change Wine from the main window (decision 17): a newer revision in place,
another version on a copy by default, in place only after a second yes."""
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
