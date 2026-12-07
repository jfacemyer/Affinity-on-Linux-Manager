"""The top bar's Sponsor button opens a window describing jfacemyer's work,
with a button to his GitHub Sponsors page, then a shout-out to ryzendew's
projects, the Manager's precursor, with his support links (Joshua's request,
2026-12-07), and to Noah Curoe's AffinityPluginLoader."""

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


def test_report_a_problem_opens_a_new_issue_with_the_system_filled_in():
    url = app.report_url("jfacemyer/Affinity-on-Linux-Manager",
                         {"Manager": "1.2.3", "Distribution": "Manjaro", "Desktop": ""})
    assert url.startswith("https://github.com/jfacemyer/Affinity-on-Linux-Manager/issues/new?body=")
    from urllib.parse import parse_qs, urlparse
    body = parse_qs(urlparse(url).query)["body"][0]
    assert "- Manager: 1.2.3" in body and "- Distribution: Manjaro" in body
    assert "Desktop" not in body                     # empty facts are left out
    assert {repo for _, repo, _ in app.REPORT_PROJECTS} >= {
        "jfacemyer/Affinity-on-Linux-Manager", "jfacemyer/Affinity-on-Linux-Wine-Builder",
        "jfacemyer/AffinityOnLinuxLoader", "jfacemyer/AffinityDocumentTitle"}


def test_system_facts_name_no_user():
    import getpass
    facts = app.system_facts()
    assert getpass.getuser() not in " ".join(str(v) for v in facts.values())
