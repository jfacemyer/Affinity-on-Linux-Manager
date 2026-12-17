"""A new prefix's install choices survive a stop and a restart of the manager.

The registry keeps the choices of an unfinished install (INSTALL_OPTIONS) so
Resume install, even in a later session, does what was asked. A choice left
out of that list is silently lost: make_default was, and a resumed install
did not become the Default. These tests fail when an option is added
anywhere without deciding whether it is kept.
"""
import os
import re
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PyQt6.QtWidgets import QApplication

import AffinityLinuxManager as app
from affinity_manager import registry, release

QAPP = QApplication.instance() or QApplication([])

READS = (r'options(?:\.get\(|\[)"(\w+)"', r'\(options or \{\}\)\.get\("(\w+)"',
         r'_path_option\(ctx, "(\w+)"\)')


def options_read_in_code() -> set[str]:
    files = [ROOT / "AffinityLinuxManager.py", *sorted((ROOT / "affinity_manager").rglob("*.py"))]
    found: set[str] = set()
    for f in files:
        text = f.read_text()
        for pattern in READS:
            found |= set(re.findall(pattern, text))
    return found


def test_every_option_read_is_either_kept_or_worked_out_each_run():
    kept, runtime = set(registry.INSTALL_OPTIONS), set(registry.RUNTIME_OPTIONS)
    assert not kept & runtime
    undecided = options_read_in_code() - kept - runtime
    assert not undecided, (
        f"options read but in neither list: {sorted(undecided)}. Add each to "
        "registry.INSTALL_OPTIONS if the user chooses it (a resumed install needs "
        "it), else to registry.RUNTIME_OPTIONS.")


def test_the_lists_name_no_option_that_is_never_read():
    stale = set(registry.INSTALL_OPTIONS) | set(registry.RUNTIME_OPTIONS)
    assert not stale - options_read_in_code()


@pytest.fixture
def dialog(tmp_path, monkeypatch):
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    monkeypatch.setattr(registry, "manager_dir", lambda: tmp_path / "meta")
    monkeypatch.setattr(registry, "base_dir", lambda: tmp_path / "base")
    monkeypatch.setattr(release, "current",
                        lambda *a, **k: release.Release("3.3.0.4850", "2026-09-15"))
    d = app.NewPrefixDialog(None, registry.Registry(tmp_path / "prefixes.json"))
    yield d
    d.reject()


def every_choice_changed(d, tmp_path):
    """Each control of New prefix off its default, as far as it goes."""
    d.wine.addItem("Wine 99.0-r1 (for testing)", "99.0-r1")
    d.wine.setCurrentIndex(d.wine.count() - 1)
    own = tmp_path / "own-setup.exe"
    own.write_bytes(b"MZ")
    d.own_installer = str(own)
    d.installer.blockSignals(True)                  # no file picker
    d.installer.setCurrentIndex(d.installer.findData("pick"))
    d.installer.blockSignals(False)
    d.size_choice.setCurrentIndex(d.size_choice.count() - 1)
    d.make_default.setChecked(not d.make_default.isChecked())
    d.help_window.setChecked(not d.help_window.isChecked())
    d.document_title.setChecked(not d.document_title.isChecked())


@pytest.mark.parametrize("changed", [False, True])
def test_every_choice_comes_back_after_a_restart(dialog, tmp_path, changed):
    if changed:
        every_choice_changed(dialog, tmp_path)
    options, skip = dialog.install_options()
    assert set(options) <= set(registry.INSTALL_OPTIONS), "a choice the registry drops"
    reg = registry.Registry(tmp_path / "prefixes.json")
    reg.entries = [{"name": "New", "path": str(tmp_path / "New")}]
    reg.save()
    reg.set_install_pending("New", options, skip)
    entry = registry.Registry(tmp_path / "prefixes.json").by_name("New")     # a later session
    assert entry is not None
    pending = registry.install_pending(entry)
    assert pending is not None
    assert pending == (options, skip)
    if changed:
        assert options["wine_build"] == "99.0-r1"
        assert options["affinity_installer"] == tmp_path / "own-setup.exe"
        assert options["make_default"] is False and skip == {"webview2", "document-title"}
