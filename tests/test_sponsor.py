"""The top bar's Sponsor button opens a window describing jfacemyer's work,
with a button to his GitHub Sponsors page. Only his: the manager is his work,
so ryzendew's links stay in the installer's own Donate dialog."""
from pathlib import Path

import pytest
from PyQt6.QtWidgets import QApplication

import AffinityLinuxManager as app


@pytest.fixture(scope="module")
def qapp():
    return QApplication.instance() or QApplication([])


def test_the_sponsor_page_is_jfacemyers():
    assert app.SPONSOR_URL == "https://github.com/sponsors/jfacemyer"


def test_the_window_names_the_projects(qapp):
    for name in ("Affinity on Linux Manager", "Affinity Wine builds",
                 "Affinity on Linux loader", "Affinity on Linux installer"):
        assert name in app.SPONSOR_TEXT
    d = app.SponsorDialog()
    assert d.sponsor.text() == "Open GitHub Sponsors"


def test_its_button_opens_the_page(qapp, monkeypatch):
    opened = []
    monkeypatch.setattr(app.QDesktopServices, "openUrl",
                        lambda url: opened.append(url.toString()) or True)
    d = app.SponsorDialog()
    d.sponsor.click()
    assert opened == [app.SPONSOR_URL]
    assert d.result() == app.QDialog.DialogCode.Accepted


def test_no_browser_shows_the_address(qapp, monkeypatch):
    told = []
    monkeypatch.setattr(app.QDesktopServices, "openUrl", lambda url: False)
    monkeypatch.setattr(app.QMessageBox, "information",
                        lambda parent, title, text: told.append(text))
    app.SponsorDialog().open_page()
    assert told and app.SPONSOR_URL in told[0]


def test_no_ryzendew_links_in_the_manager_window():
    source = Path(app.__file__).read_text()
    assert "ko-fi.com/tlv" not in source and "gamedev1909" not in source
