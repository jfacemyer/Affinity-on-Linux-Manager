"""Install from AppImage downloads the newest by default (Joshua, 2026-12-11:
"the point of the manager is to make all things easy"); an AppImage already
on disk is the other choice. Offscreen, scratch HOME, nothing downloaded."""
import os
import sys
import types
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PyQt6.QtWidgets import QApplication, QDialog, QDialogButtonBox

import AffinityLinuxManager as app
from affinity_manager import appimagefetch, appimagerun, registry

QAPP = QApplication.instance() or QApplication([])


@pytest.fixture
def dialog(tmp_path, monkeypatch):
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    monkeypatch.setattr(registry, "manager_dir", lambda: tmp_path / "meta")
    monkeypatch.setattr(registry, "base_dir", lambda: tmp_path / "base")
    old = tmp_path / "Affinity-3-x86_64.AppImage"       # an old one lying in Downloads
    old.write_text("")
    monkeypatch.setattr(appimagerun, "candidates", lambda *a: [old])
    d = app.InstallAppImageDialog(None, registry.Registry(tmp_path / "prefixes.json"))
    yield d, old
    d.reject()


def ok(d):
    return d.buttons.button(QDialogButtonBox.StandardButton.Ok)


def test_download_is_the_default_even_with_an_old_appimage_found(dialog):
    d, _old = dialog
    assert d.download.isChecked() and ok(d).isEnabled()
    image, _name, _target, _unpacked = d.chosen()
    assert image is None


def test_one_already_had_is_the_other_choice(dialog, tmp_path):
    d, old = dialog
    d.have.setChecked(True)
    assert d.chosen()[0] == old and ok(d).isEnabled()
    d.image.setText(str(tmp_path / "gone.AppImage"))
    assert not ok(d).isEnabled() and "download the newest" in d.target_label.text()


def test_typing_a_path_chooses_it(dialog):
    d, _old = dialog
    d.image.textEdited.emit("/somewhere/else.AppImage")
    assert d.have.isChecked()


def test_the_default_source_is_our_releases():
    assert (appimagefetch.DEFAULT.owner, appimagefetch.DEFAULT.repo) == (
        "jfacemyer", "Affinity-on-Linux-AppImage")


def test_the_install_downloads_then_installs(tmp_path, monkeypatch):
    target = tmp_path / "base" / "P"
    monkeypatch.setattr(app, "InstallAppImageDialog", lambda *a: types.SimpleNamespace(
        exec=lambda: QDialog.DialogCode.Accepted, chosen=lambda: (None, "P", target, True)))
    rel = appimagefetch.Release("3.3.3-4", "Affinity-on-Linux-3.3.3-4-x86_64.AppImage",
                                "https://e/a", 10, "ab" * 32)
    monkeypatch.setattr(appimagefetch, "newest", lambda source: rel)
    got = tmp_path / rel.name
    calls = []

    def download(release, folder, progress):
        progress(5, 10)
        calls.append(("download", release.name))
        return got
    monkeypatch.setattr(appimagefetch, "download", download)

    def manage(image, prefix, command, *args, progress=None):
        progress(50, "")
        calls.append(("manage", image, prefix, command, args))
        return {}
    monkeypatch.setattr(appimagerun, "manage", manage)
    ran = {}
    win = types.SimpleNamespace(reg=None,
        _run_task=lambda name, op, msg, work, done, noted=False: ran.update(work=work, msg=msg, noted=noted))
    app.ManagerWindow.install_from_appimage(win)
    assert ran["noted"] and "the newest AppImage" in ran["msg"]
    bar, notes = [], []
    ran["work"](bar.append, notes.append)
    assert calls == [("download", rel.name), ("manage", got, target, "install", ("--unpacked",))]
    assert bar == [20, 70] and any("Downloading" in n for n in notes)
