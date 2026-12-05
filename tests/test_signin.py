"""Sign-in help: the pasted link, and the window (decision 18)."""
import os
import sys
import urllib.parse

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PyQt6.QtWidgets import QApplication

import AffinityLinuxManager as app
from affinity_manager import commands, liveness, signin

QAPP = QApplication.instance() or QApplication(sys.argv)

LINK = "affinity://auth/callback?code=abcdefghijklmnop&state=xyz"


def test_the_link_itself_or_the_page_address_carrying_it():
    assert signin.extract(LINK) == LINK
    assert signin.extract(f"  {LINK}\n") == LINK
    page = "https://www.canva.com/login/redirect?url=" + urllib.parse.quote(LINK, safe="")
    assert signin.extract(page) == LINK


def test_anything_else_is_refused():
    for bad in (None, "", "https://example.org/", "https://x.org/?url=https%3A%2F%2Fevil",
                "affinity://x", "affinity://" + "a" * 9000):
        assert signin.extract(bad) is None


def test_the_window_hands_the_link_only_to_a_running_affinity(tmp_path, monkeypatch):
    entry = {"name": "Work", "path": str(tmp_path)}
    state = {"now": liveness.QUIET}
    monkeypatch.setattr(app.liveness, "scan", lambda _p: type("A", (), {"state": state["now"]})())
    monkeypatch.setattr(app.defaultentry, "launch_command", lambda _p: (
        commands.Command("Menu", "Affinity", "", ["/wine", "C:/launcher.exe"], env={"WINEPREFIX": "x"}), True))
    started = []

    class FakeProcess:
        def __init__(self, parent=None):
            self.args = []

        def setProgram(self, p):
            self.program = p

        def setArguments(self, a):
            self.args = a

        def setProcessEnvironment(self, e):
            pass

        def setWorkingDirectory(self, d):
            pass

        def startDetached(self):
            started.append((self.program, self.args))
            return True, 1
    monkeypatch.setattr(app, "QProcess", FakeProcess)
    d = app.SignInDialog(None, entry)
    assert not d.hand.isEnabled()
    d.link.setText("https://example.org/")
    assert not d.hand.isEnabled() and "not an affinity://" in d.outcome.text()
    d.link.setText(LINK)
    assert d.hand.isEnabled()
    d.hand.click()
    assert started == [] and "not running" in d.outcome.text()
    state["now"] = liveness.RUNNING
    d.hand.click()
    assert started == [("/wine", ["C:/launcher.exe", LINK])]
    assert d.link.text() == "" and d.outcome.text().startswith("Handed to Affinity")
