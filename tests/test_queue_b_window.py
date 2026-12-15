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


def test_a_failed_update_is_said_with_a_way_to_try_again(monkeypatch):
    # R39 (Joshua: "An alert and option should be given").
    import types

    from affinity_manager import selfupdate

    class W:
        def __init__(self):
            self.text, self.enabled, self.visible = "", True, None

        def setText(self, t):
            self.text = t

        def setEnabled(self, e):
            self.enabled = e

        def setWordWrap(self, _w):
            pass

        def show(self):
            self.visible = True

        def hide(self):
            self.visible = False

    monkeypatch.setattr(selfupdate, "restart_command", lambda: ["py", "/kept/launcher.py"])
    win = types.SimpleNamespace(_update=None, update_label=W(), update_now=W(),
                                update_bar=W(), update_release_buttons=(W(), W()))
    app.ManagerWindow._offer_retry(win, "could not download (IncompleteRead)")
    assert win.update_bar.visible and win.update_now.text == "Try again" and win.update_now.enabled
    assert "IncompleteRead" in win.update_label.text
    assert all(b.visible is False for b in win.update_release_buttons)
    assert selfupdate.fetch_failed({"AFFINITY_MANAGER_FETCH_FAILED": " why "}) == "why"
    assert "AFFINITY_MANAGER_FETCH_FAILED" not in selfupdate.restart_env(
        {"AFFINITY_MANAGER_FETCH_FAILED": "why"})


def test_sign_in_help_refuses_a_wine_that_cannot_take_it(tmp_path, monkeypatch):
    # R43: a second launch on such a Wine kills the running Affinity.
    from affinity_manager import defaultentry, liveness, signinroute
    monkeypatch.setattr(liveness, "scan", lambda _p: type("A", (), {"state": liveness.RUNNING})())
    monkeypatch.setattr(defaultentry, "sign_in_supported", lambda _p: False)
    monkeypatch.setattr(signinroute, "has_facades", lambda _p: True)
    launched = []
    monkeypatch.setattr(defaultentry, "launch_command", lambda p: launched.append(p))
    dialog = app.SignInDialog(None, {"name": "Old", "path": str(tmp_path)})
    dialog.link.setText("affinity://auth?code=x")
    dialog.hand_over()
    assert launched == [] and "cannot take the Canva sign-in" in dialog.outcome.text()


def test_an_open_commands_window_waits_for_a_running_operation(monkeypatch):
    # R46: run_selected checked only for a running Affinity.
    import types

    from affinity_manager import oplock
    lock = oplock.OperationLock()
    lock.claim("P", "Installing")
    ran, said = [], []
    command = types.SimpleNamespace(risky=False, group="Wine tools", label="winecfg",
                                    run=lambda: ran.append(True), changes=False)
    monkeypatch.setattr(app.QMessageBox, "information",
                        lambda _p, title, text: said.append(title))
    dialog = types.SimpleNamespace(selected_command=lambda: command,
                                   parent=lambda: types.SimpleNamespace(lock=lock))
    app.CommandsDialog.run_selected(dialog)
    assert ran == [] and said == ["Something is running"]


def test_refresh_and_tasks_keep_their_threads_alive():
    # R59: replacing self.probe_thread or self._task_thread dropped the last
    # reference to a running QThread, and Qt aborted the manager. Both now go
    # through keep_until_finished, which holds one until the thread ends.
    assert "keep_until_finished" in app.ManagerWindow.refresh.__code__.co_names
    assert "keep_until_finished" in app.ManagerWindow._run_task.__code__.co_names


def test_closing_during_an_operation_waits_for_it(monkeypatch):
    # R60: only an install was guarded; a clone or a restore died mid-step.
    import types

    from affinity_manager import oplock
    lock = oplock.OperationLock()
    lock.claim("P", "Clone from P")

    class Box:
        def __init__(self, *_a):
            self.buttons = []

        def addButton(self, *a):
            self.buttons.append(object())
            return self.buttons[-1]

        def setDefaultButton(self, _b):
            pass

        def exec(self):
            pass

        def clickedButton(self):
            return self.buttons[0]              # "Close when it finishes"

    monkeypatch.setattr(app, "message_box", lambda *a: Box())
    event = types.SimpleNamespace(ignored=False, ignore=lambda: setattr(event, "ignored", True))
    closed = []
    win = types.SimpleNamespace(lock=lock, status=types.SimpleNamespace(setText=lambda _t: None),
                                close=lambda: closed.append(True))
    assert app.ManagerWindow._close_operation(win, event) is False and event.ignored
    assert win._close_when_free
    monkeypatch.setattr(app.QApplication, "activeModalWidget", staticmethod(lambda: None))
    app.ManagerWindow._close_if_free(win)
    assert closed == []                          # still running
    lock.release("P")
    app.ManagerWindow._close_if_free(win)
    assert closed == [True]


def test_a_restore_failing_after_the_swap_says_so_and_lists_what_it_set_aside(tmp_path, monkeypatch):
    # R61: it said "has not been moved", and the set-aside prefix was unlisted.
    import types

    from affinity_manager import backups, registry
    reg = registry.Registry(tmp_path / "prefixes.json")
    target, aside = tmp_path / "P", tmp_path / "P.before-restore-1"
    target.mkdir()
    aside.mkdir()
    plan = types.SimpleNamespace(moved_aside_to=aside, target=target, restore_prefix=True,
                                 backup=types.SimpleNamespace(prefix_name="P"))
    said = []
    monkeypatch.setattr(app.QMessageBox, "critical", lambda _p, title, text: said.append(text))
    win = types.SimpleNamespace(reg=reg, refresh=lambda: None)
    win._list_set_aside = lambda p: app.ManagerWindow._list_set_aside(win, p)
    app.ManagerWindow._restore_finished(win, plan, None, "copying a desktop file failed")
    assert "swapped before this failed" in said[0] and "has not been moved" not in said[0]
    listed = reg.by_path(aside)
    assert listed is not None and listed["name"] == backups.aside_name("P")


def test_copy_settings_asks_again_whether_affinity_runs(tmp_path, monkeypatch):
    # R67: Affinity started while the dialog was open overwrote the copy.
    import types

    path = tmp_path / "P"
    path.mkdir()
    running = iter([[], [4242]])            # before the dialog, then after it
    monkeypatch.setattr(app.probe, "running_pids", lambda _p: next(running))
    monkeypatch.setattr(app.prefsseed, "destination_for", lambda _p: tmp_path / "dest")
    monkeypatch.setattr(app.prefsseed, "sources", lambda *_a, **_k: [])
    monkeypatch.setattr(app, "_settings_source_dirs", lambda _r: [])
    monkeypatch.setattr(app.prefsseed, "seed",
                        lambda *a, **k: (_ for _ in ()).throw(AssertionError("copied")))

    class Dialog:
        def __init__(self, *_a, **_k):
            pass

        def exec(self):
            return app.QDialog.DialogCode.Accepted

        def chosen_source(self):
            return tmp_path / "src"

        def chosen_letters(self):
            return []

        def chosen_sign_in(self):
            return None

        def mode(self):
            return "merge"

    monkeypatch.setattr(app, "CarrySettingsDialog", Dialog)
    warned, done = [], []
    monkeypatch.setattr(app.QMessageBox, "warning", lambda _p, title, text: warned.append(text))
    win = types.SimpleNamespace(reg=None, _busy_start=lambda *a, **k: None,
                                _busy_done=lambda msg, **k: done.append(msg))
    assert app.ManagerWindow._offer_settings_copy(win, {"name": "P", "path": str(path)}) is False
    assert "4242" in warned[0] and "nothing was copied" in warned[0] and done
