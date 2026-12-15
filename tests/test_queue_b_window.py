"""Small main-window fixes from the 12-11 review queue (batch B). Offscreen."""
import os
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PyQt6.QtWidgets import QApplication

import AffinityLinuxManager as app

QAPP = QApplication.instance() or QApplication([])


def test_failure_titles_read_as_words():
    # R66: "Upgraded".rstrip("ed") made "Upgra failed".
    assert app.failed_title("Upgraded") == "Upgrade failed"
    assert app.failed_title("Installed") == "Install failed"
    assert app.failed_title("") == "Failed"


def test_an_exception_without_a_message_is_still_an_error():
    # R50: callers test the error text, so "" read as success.
    assert app.error_text(AssertionError()) == "AssertionError"
    assert app.error_text(ValueError("bad")) == "bad"


def test_task_thread_reports_a_bare_assert_as_failed():
    got = []

    def fn(_progress):
        raise AssertionError

    thread = app.TaskThread(fn)
    thread.done.connect(lambda result, error: got.append((result, error)))
    thread.run()                     # in this thread: the slot runs directly
    assert got == [(None, "AssertionError")]


def test_every_state_has_a_mark_in_the_command_line_survey():
    # R84: an optional row that is off raised KeyError.
    from affinity_manager.setup import __main__ as cli
    from affinity_manager.setup.engine import State
    assert {s.value for s in State} <= set(cli.MARKS)


def test_rename_during_an_operation_says_not_now(monkeypatch):
    # R54: held.operation raised AttributeError; Operation has label.
    import types

    from affinity_manager import oplock
    lock = oplock.OperationLock()
    lock.claim("Other", "Clone from Other")
    said = []
    monkeypatch.setattr(app.QMessageBox, "information",
                        lambda _parent, title, text: said.append((title, text)))
    win = types.SimpleNamespace(lock=lock, selected_entry=lambda: {"name": "P", "path": "/x"})
    app.ManagerWindow.rename_selected(win)
    assert said and said[0][0] == "Not now" and "Clone from Other" in said[0][1]
    assert "rename_button" in app.ManagerWindow.BUSY_BUTTONS


def test_a_move_is_logged(tmp_path, monkeypatch):
    # R65: entry is the registry's live dict, which the move updates in place.
    import types

    from affinity_manager import oplock, prefixlog, probe, registry, renaming
    reg = registry.Registry(tmp_path / "prefixes.json")
    reg.add("P", tmp_path / "old")
    entry = reg.by_name("P")

    class Dialog:
        def __init__(self, *_a):
            pass

        def exec(self):
            return app.QDialog.DialogCode.Accepted

        def result(self):
            return "P", tmp_path / "new"

    monkeypatch.setattr(app, "RenameMoveDialog", Dialog)
    monkeypatch.setattr(probe, "running_pids", lambda _p: [])
    monkeypatch.setattr(renaming, "move", lambda r, name, dest: (r.repoint(name, dest), [])[1])
    logged = []
    monkeypatch.setattr(prefixlog, "write", lambda name, text: logged.append((name, text)))
    status = types.SimpleNamespace(setText=lambda _t: None)
    win = types.SimpleNamespace(lock=oplock.OperationLock(), reg=reg, status=status,
                                selected_entry=lambda: entry, refresh=lambda: None)
    app.ManagerWindow.rename_selected(win)
    assert logged == [("P", f"Prefix moved to {tmp_path / 'new'}")]
