"""Sign-in help: the pasted link, and the window (decision 18)."""
import os
import sys
import urllib.parse

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PyQt6.QtWidgets import QApplication

import AffinityLinuxManager as app
from affinity_manager import commands, liveness, signin, signinroute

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
    # A Wine that can take the sign-in; the refusal for one that cannot is
    # tested with the R43 fix.
    monkeypatch.setattr(app.defaultentry, "sign_in_supported", lambda _p: True)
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
    d.hand.click()                                  # no WinRT facades in this prefix
    assert started == [] and "WinRT facades" in d.outcome.text()
    facade = tmp_path / signinroute.FACADE
    facade.parent.mkdir(parents=True)
    facade.write_bytes(b"MZ")
    marker = tmp_path / signinroute.PENDING.replace("*", "me")
    marker.parent.mkdir(parents=True)
    marker.write_text("00000000-1111-2222-3333-444444444444\n")
    d.hand.click()                                  # Affinity here waits for another sign-in
    assert started == [] and "earlier sign-in" in d.outcome.text()
    marker.unlink()                                 # a loader that records nothing
    d.hand.click()
    assert started == [("/wine", ["C:/launcher.exe", LINK])]
    assert d.link.text() == "" and d.outcome.text().startswith("Handed to Affinity")
