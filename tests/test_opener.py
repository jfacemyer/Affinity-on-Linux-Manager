"""Links and folders open through xdg-open, not the desktop portal: on Plasma
the portal route opened nothing for the Sponsor button."""
import os
import sys

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from affinity_manager import opener


def test_a_link_goes_to_xdg_open(monkeypatch):
    started = []
    monkeypatch.setattr(opener.shutil, "which", lambda name: "/usr/bin/xdg-open")
    monkeypatch.setattr(opener.QProcess, "startDetached",
                        lambda tool, args: (started.append((tool, args)), (True, 1))[1])
    monkeypatch.setattr(opener.QDesktopServices, "openUrl",
                        lambda url: (_ for _ in ()).throw(AssertionError("portal used")))
    assert opener.open_url("https://github.com/sponsors/jfacemyer")
    assert started == [("/usr/bin/xdg-open", ["https://github.com/sponsors/jfacemyer"])]


def test_a_folder_goes_as_a_file_url(monkeypatch, tmp_path):
    started = []
    monkeypatch.setattr(opener.shutil, "which", lambda name: "/usr/bin/xdg-open")
    monkeypatch.setattr(opener.QProcess, "startDetached",
                        lambda tool, args: (started.append(args[0]), (True, 1))[1])
    assert opener.open_folder(tmp_path)
    assert started == [tmp_path.as_uri()]


def test_without_xdg_open_qt_is_the_fallback(monkeypatch):
    asked = []
    monkeypatch.setattr(opener.shutil, "which", lambda name: None)
    monkeypatch.setattr(opener.QDesktopServices, "openUrl",
                        lambda url: (asked.append(url.toString()), True)[1])
    assert opener.open_url("https://example.org/")
    assert asked == ["https://example.org/"]
