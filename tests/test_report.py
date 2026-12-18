"""Report a problem: the logs that help, in one file that names nobody and
carries nothing to sign in with, dragged into the right project's issue."""
import json
import os
import sys
import types
import urllib.parse
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from affinity_manager import installlog, prefixlog, registry, report

HOME, USER, HOST = "/home/someone", "someone", "workstation"
CODE = "abcdefghijklmnopqrstuvwxyz0123456789"


def test_names_addresses_and_sign_in_codes_come_out_and_exit_codes_stay():
    text = (f"exit code 1; returned status 1\n"
            f"affinity://canva/authorize?code={CODE}&exchangeId=feec31da-0f25-41aa-a515-68b35e404ae8\n"
            f"{HOME}/.AffinityLinuxManager/x, C:\\users\\{USER}\\AppData, jsomeone/Repo\n"
            f"signed in as first.last@example.com on {HOST}; Authorization: Bearer {CODE}\n"
            "eyJhbGciOiJIUzI1.eyJzdWIiOiIxMjM0.SflKxwRJSMeKKF2QT4fw\n"
            f'{{"access_token": "{CODE}", "refresh_token":"{CODE}"}}')
    out = report.redact(text, home=HOME, user=USER, host=HOST)
    assert out.splitlines() == [
        "exit code 1; returned status 1",
        "affinity://canva/authorize?code=<removed>&exchangeId=<removed>",
        r"~/.AffinityLinuxManager/x, C:\users\<user>\AppData, jsomeone/Repo",
        "signed in as <email> on <computer>; Authorization: Bearer <removed>",
        "<token>",
        '{"access_token": "<removed>", "refresh_token":"<removed>"}',
    ]


def test_a_log_is_cut_to_its_end_from_a_line_start(tmp_path):
    log = tmp_path / "x.log"
    log.write_text("".join(f"line {n}\n" for n in range(1000)))
    out = report.tail(log, 100)
    assert out.startswith("[... the start is left out ...]\nline ")
    assert out.endswith("line 999\n") and len(out) < 150
    assert report.tail(tmp_path / "missing.log") == ""


@pytest.fixture
def prefix(tmp_path, monkeypatch):
    monkeypatch.setattr(registry, "manager_dir", lambda: tmp_path / "meta")
    p = tmp_path / "AffinityLinux_2026-12-11"
    user = p / "drive_c/users" / USER
    # Every prefix has these two, and "Default" sorts before a lower-case
    # user name: the report once looked for Affinity's logs there.
    (p / "drive_c/users/Default/AppData/Roaming").mkdir(parents=True)
    (p / "drive_c/users/Public").mkdir(parents=True)
    (user / "AppData/Roaming/Affinity/Affinity/3.0").mkdir(parents=True)
    (user / "AppData/Local/AffinityOnLinux").mkdir(parents=True)
    (user / "AppData/Roaming/Affinity/Affinity/3.0/Log.txt").write_text(
        f"[Startup] user first.last@example.com\nopened affinity://canva/authorize?code={CODE}\n")
    (user / "AppData/Local/AffinityOnLinux/affinity-on-linux.log").write_text("loader 1.1.0 ready\n")
    (p / "aolm-wine.log").write_text(f"$ winetricks vcrun2022\nExecuting cd {HOME}/.cache\n")
    prefixlog.logs_dir().mkdir(parents=True)
    prefixlog.path_for("AffinityLinux_2026-12-11").write_text("Install: stopped\n")
    installlog.path_for("AffinityLinux_2026-12-11").write_text(
        '{"runs": [{"kind": "Install", "steps": [{"key": "vcrun2022", "outcome": "failed"}]}]}')
    checks = registry.manager_dir() / "startchecks"
    checks.mkdir(parents=True)
    (checks / "AffinityLinux_2026-12-11-2026-12-11T120000.json").write_text(
        json.dumps({"prefix": str(p), "findings": [["OpenCL", "on"]]}))
    (registry.manager_dir() / "sign-in").mkdir(parents=True)
    (registry.manager_dir() / "sign-in" / "sign-in.log").write_text("handed a 412-character link\n")
    return p


def test_the_report_has_every_log_that_helps_and_nothing_that_names_him(prefix, monkeypatch):
    monkeypatch.setenv("HOME", HOME)
    monkeypatch.setattr(report.getpass, "getuser", lambda: USER)
    monkeypatch.setattr(report.socket, "gethostname", lambda: HOST)
    text = report.gather({"Manager": "1.0 (manager @ dac2d6a0fe5c)"}, prefix,
                         "AffinityLinux_2026-12-11", what="Install stopped at Visual C++")
    for heading in ("== The manager's log of this prefix ==",
                    "== Its last install or update, step by step ==",
                    "== Wine's output (aolm-wine.log) ==", "== Affinity's Log.txt ==",
                    "== The loader's log ==", "== The sign-in handler's log ==",
                    "== Its last Start and check =="):
        assert heading in text
    assert "manager @ dac2d6a0fe5c" in text and "What happened: Install stopped" in text
    assert "vcrun2022" in text and "412-character" in text and "loader 1.1.0 ready" in text
    assert "Kernel: " in text and "Processor: " in text
    for secret in (CODE, "first.last@example.com", HOME, f"\\users\\{USER}\\"):
        assert secret not in text


def test_it_goes_where_the_browsers_file_picker_looks_first(tmp_path, monkeypatch):
    home = tmp_path / "home"
    (home / "Hämtningar").mkdir(parents=True)
    (home / ".config").mkdir()
    (home / ".config/user-dirs.dirs").write_text('XDG_DOWNLOAD_DIR="$HOME/Hämtningar"\n')
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("XDG_CONFIG_HOME", str(home / ".config"))
    assert report.downloads_dir() == home / "Hämtningar"
    written = report.write("x\n")
    assert written.parent == home / "Hämtningar" and written.name.startswith(report.REPORT_PREFIX)


def test_a_testing_run_reports_to_the_testing_repository():
    assert report.manager_repo("https://github.com/jfacemyer/Affinity-on-Linux-Manager-Testing") \
        == report.TESTING_REPO
    assert report.manager_repo("https://github.com/jfacemyer/Affinity-on-Linux-Manager") \
        == report.MANAGER_REPO


def test_a_manager_installed_under_the_old_testing_name_still_reports_there():
    assert report.manager_repo("https://github.com/jfacemyer/Affinity-on-Linux-Testing") \
        == report.TESTING_REPO


def test_reporting_writes_the_file_opens_the_issue_and_shows_the_file(prefix, monkeypatch, tmp_path):
    from PyQt6.QtWidgets import QApplication, QDialog, QMessageBox

    import AffinityLinuxManager as app
    qapp = QApplication.instance() or QApplication([])   # held: a dropped one aborts Qt
    opened, shown = [], []
    monkeypatch.setattr(app.opener, "open_url", lambda url: opened.append(str(url)) or True)
    monkeypatch.setattr(app.opener, "show_file", lambda path: shown.append(Path(path)) or True)
    asked = []

    class Dialog:                       # the window here is a stand-in Qt cannot parent to
        def __init__(self, parent, project, prefix_name):
            asked.append((project, prefix_name))
            self.include = types.SimpleNamespace(isChecked=lambda: True)

        def exec(self):
            return QDialog.DialogCode.Accepted
    monkeypatch.setattr(app, "ReportDialog", Dialog)
    real_box = app.message_box
    monkeypatch.setattr(app, "message_box", lambda _parent, *a: real_box(None, *a))
    monkeypatch.setattr(QMessageBox, "exec", lambda self: 0)
    monkeypatch.setattr(app.report_mod, "downloads_dir", lambda: tmp_path)
    monkeypatch.setattr(app.probe, "describe", lambda path: {"affinity_version": "3.3.3",
                                                              "wine": "12.0-rc1-r5"})
    w = types.SimpleNamespace(selected_entry=lambda: None)
    w.report_problem = types.MethodType(app.ManagerWindow.report_problem, w)
    entry = {"name": "AffinityLinux_2026-12-11", "path": str(prefix)}
    home = str(Path.home())
    w.report_problem(report.TESTING_REPO, entry=entry,
                     title=f"Install stopped at Visual C++: {home}/.AffinityLinuxManager/x",
                     what=f"Installing into a new prefix stopped: {home}/.AffinityLinuxManager/x")
    assert asked == [("A build you are testing", "AffinityLinux_2026-12-11")]
    assert len(shown) == 1 and shown[0].parent == tmp_path
    query = urllib.parse.parse_qs(urllib.parse.urlsplit(opened[0]).query)
    assert opened[0].startswith(f"https://github.com/{report.TESTING_REPO}/issues/new?")
    # The issue page is public: no home folder in what the link fills in.
    assert query["title"] == ["Install stopped at Visual C++: ~/.AffinityLinuxManager/x"]
    assert home not in opened[0] and home not in query["body"][0]
    assert shown[0].name in query["body"][0] and "12.0-rc1-r5" in query["body"][0]
    assert "== Wine's output (aolm-wine.log) ==" in shown[0].read_text()
    del qapp


def test_a_report_about_a_prefix_that_is_gone_attaches_no_other_prefix(monkeypatch, tmp_path):
    from PyQt6.QtWidgets import QApplication, QDialog

    import AffinityLinuxManager as app
    qapp = QApplication.instance() or QApplication([])   # held: a dropped one aborts Qt
    asked = []

    class Dialog:
        def __init__(self, parent, project, prefix_name):
            asked.append(prefix_name)
            self.include = types.SimpleNamespace(isChecked=lambda: False)

        def exec(self):
            return QDialog.DialogCode.Accepted
    monkeypatch.setattr(app, "ReportDialog", Dialog)
    monkeypatch.setattr(app.opener, "open_url", lambda url: True)
    selected = {"name": "SomethingElse", "path": str(tmp_path)}
    w = types.SimpleNamespace(selected_entry=lambda: selected)
    w.report_problem = types.MethodType(app.ManagerWindow.report_problem, w)
    w.report_problem(report.MANAGER_REPO, entry=None, title="x")
    w.report_problem(report.MANAGER_REPO)
    assert asked == [None, "SomethingElse"]
    del qapp


def test_the_file_manager_is_sent_a_list_of_strings(monkeypatch, tmp_path):
    # Code review 2026-12-11: a plain Python list goes out as av, which every
    # file manager refuses (InvalidArgs: (avs) does not match (ass)); seen on
    # a private bus with dbus-monitor. Typed, it goes out as as.
    from PyQt6.QtDBus import QDBusArgument, QDBusConnection, QDBusMessage

    from affinity_manager import opener
    sent = []

    class Bus:
        def isConnected(self):
            return True

        def call(self, msg):
            sent.append(msg.arguments())
            return QDBusMessage()
    monkeypatch.setattr(QDBusConnection, "sessionBus", staticmethod(lambda: Bus()))
    monkeypatch.setattr(opener, "open_folder", lambda path: pytest.fail("fell back"))
    assert opener.show_file(tmp_path / "report.txt") is True
    assert isinstance(sent[0][0], QDBusArgument) and sent[0][1] == ""
