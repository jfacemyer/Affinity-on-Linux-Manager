"""The update bar: never restarts mid-operation, and restarts in place after."""
import types

import pytest

import AffinityLinuxManager as app
from affinity_manager import selfupdate


class Label:
    def __init__(self):
        self.text, self.enabled, self.visible = "", True, False

    def setText(self, t):
        self.text = t

    def setEnabled(self, e):
        self.enabled = e

    def hide(self):
        self.visible = False


class Lock:
    """OperationLock's shape: held is a property, as on the real one (R10:
    the window called it as held(), and a fake method hid that)."""
    def __init__(self):
        self.op = None

    @property
    def held(self):
        return self.op


def test_the_fake_lock_has_the_real_locks_shape():
    from affinity_manager import oplock
    assert isinstance(oplock.OperationLock.held, property)
    assert isinstance(Lock.held, property)


@pytest.fixture
def win(monkeypatch):
    execs, released = [], []
    monkeypatch.setattr(app.os, "execve", lambda exe, cmd, env: execs.append(cmd))
    monkeypatch.setattr(app.singleinstance, "release", lambda: released.append(True))
    monkeypatch.setattr(app.QApplication, "processEvents", staticmethod(lambda: None))
    monkeypatch.setattr(selfupdate, "restart_command", lambda: ["py", "/kept/affinity-on-linux-manager.py"])
    w = types.SimpleNamespace(lock=Lock(), update_label=Label(), update_now=Label(),
                              update_bar=Label(), _restart_pending=False,
                              _update=selfupdate.Release("v1.1.0", "", ""),
                              _save_layout=lambda: None,
                              execs=execs, released=released)
    for name in ("_update_and_restart", "_restart_if_free", "_restart",
                 "_skip_update", "_update_later"):
        setattr(w, name, types.MethodType(getattr(app.ManagerWindow, name), w))
    return w


def test_it_restarts_at_once_when_nothing_is_running(win):
    win._update_and_restart()
    assert win.released == [True] and win.execs == [["py", "/kept/affinity-on-linux-manager.py"]]


def test_it_waits_for_a_running_operation(win):
    win.lock.op = "installing"
    win._update_and_restart()
    assert win.execs == [] and win._restart_pending
    assert "when the current operation finishes" in win.update_label.text
    win._restart_if_free()                  # still busy
    assert win.execs == []
    win.lock.op = None
    win._restart_if_free()
    assert win.execs == [["py", "/kept/affinity-on-linux-manager.py"]] and not win._restart_pending


def test_skip_remembers_the_version(win, monkeypatch):
    skipped = []
    monkeypatch.setattr(selfupdate, "skip", lambda r: skipped.append(r.tag))
    win._skip_update()
    assert skipped == ["v1.1.0"]


def test_a_failed_exec_takes_the_lock_back(win, monkeypatch):
    def fail(exe, cmd, env):
        raise OSError("No such file")
    acquired = []
    monkeypatch.setattr(app.os, "execve", fail)
    monkeypatch.setattr(app.singleinstance, "acquire", lambda v: acquired.append(v))
    win._restart()
    assert acquired and "Could not restart" in win.update_label.text
