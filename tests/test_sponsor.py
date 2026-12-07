"""The top bar's Sponsor button opens a window describing jfacemyer's work,
with a button to his GitHub Sponsors page, then a shout-out to ryzendew's
projects, the Manager's precursor, with his support links (Joshua's request,
2026-12-07), and to Noah Curoe's AffinityPluginLoader."""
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
    assert d.sponsor.text() == "Support jfacemyer on GitHub Sponsors"


def test_its_button_opens_the_page(qapp, monkeypatch):
    opened = []
    monkeypatch.setattr(app.opener, "open_url",
                        lambda url: opened.append(str(url)) or True)
    d = app.SponsorDialog()
    d.sponsor.click()
    assert opened == [app.SPONSOR_URL]
    assert d.result() == app.QDialog.DialogCode.Accepted


def test_no_browser_shows_the_address(qapp, monkeypatch):
    told = []
    monkeypatch.setattr(app.opener, "open_url", lambda url: False)
    monkeypatch.setattr(app.QMessageBox, "information",
                        lambda parent, title, text: told.append(text))
    app.SponsorDialog().open_page()
    assert told and app.SPONSOR_URL in told[0]


def test_the_shout_out_links_ryzendew_and_noah_and_opens_them(qapp, monkeypatch):
    for url in ("https://github.com/ryzendew", "https://ko-fi.com/tlv",
                "https://paypal.me/gamedev1909", "https://github.com/noahc3/AffinityPluginLoader",
                "https://github.com/ElementalWarrior"):
        assert f'href="{url}"' in app.SPONSOR_TEXT
    assert "Huge shout-out" in app.SPONSOR_TEXT and "spiritual precursor" in app.SPONSOR_TEXT
    opened = []
    monkeypatch.setattr(app.opener, "open_url", lambda url: opened.append(str(url)) or True)
    app.SponsorDialog().open_link("https://ko-fi.com/tlv")
    assert opened == ["https://ko-fi.com/tlv"]
