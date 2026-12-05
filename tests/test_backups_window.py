"""The Backups window backs up the prefix chosen in it: Back up this prefix
moved there from the main window."""
import os
import sys
import types
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from PyQt6.QtWidgets import QApplication, QLabel

import AffinityLinuxManager as app
from affinity_manager import registry

QAPP = QApplication.instance() or QApplication(sys.argv)


def manager(tmp_path, monkeypatch, plan="the plan"):
    monkeypatch.setattr(registry, "manager_dir", lambda: tmp_path / "meta")
    reg = registry.Registry(tmp_path / "prefixes.json")
    reg.entries = [{"name": "Work", "path": str(tmp_path / "Work")}]
    calls = []
    return types.SimpleNamespace(
        reg=reg, calls=calls,
        plan_backup=lambda entry, parent=None: (calls.append(("plan", entry["name"])), plan)[1],
        run_backup=lambda entry, p: calls.append(("run", entry["name"], p)))


def test_it_says_prefix_and_backs_up_only_a_chosen_one(tmp_path, monkeypatch):
    m = manager(tmp_path, monkeypatch)
    d = app.BackupsDialog(None, m)
    assert "Prefix" in [w.text() for w in d.findChildren(QLabel)]
    assert d.filter.currentData() is None and not d.backup_button.isEnabled()
    d.filter.setCurrentIndex(d.filter.findData("Work"))
    assert d.backup_button.isEnabled()
    d.backup_button.click()
    assert m.calls == [("plan", "Work"), ("run", "Work", "the plan")]


def test_cancelling_the_backup_dialog_backs_up_nothing(tmp_path, monkeypatch):
    m = manager(tmp_path, monkeypatch, plan=None)
    d = app.BackupsDialog(None, m, "Work")
    d.backup_button.click()
    assert m.calls == [("plan", "Work")]


def test_the_legend_names_the_kind_with_the_noun():
    assert ("backup", "Backup") == app.COPY_KINDS[0][:2]


def test_snapshots_act_on_the_chosen_prefix_and_clone_is_not_here(tmp_path, monkeypatch):
    m = manager(tmp_path, monkeypatch)
    m.show_snapshots = lambda entry, parent=None: m.calls.append(("snapshots", entry["name"]))
    d = app.BackupsDialog(None, m)
    assert not hasattr(d, "clone_button")
    assert not d.snapshots_button.isEnabled()
    d.filter.setCurrentIndex(d.filter.findData("Work"))
    d.snapshots_button.click()
    assert m.calls == [("snapshots", "Work")]


def test_backups_heads_maintenance_and_the_copies_card_is_gone():
    source = (Path(__file__).resolve().parents[1] / "AffinityLinuxManager.py").read_text()
    assert '"Copies / Backups"' not in source
    assert "[self.backups_button, self.clean_button," in source
    assert '"Backup / Copy / Snapshot…", self.show_backups' in source
    assert "self.clone_button, self.find_button]" in source     # Clone is under Prefixes


def test_the_backups_table_leaves_out_clone():
    """A clone is a prefix of its own, not a copy kept of one."""
    text = app.kinds_legend("backup", app.KEEPING_KINDS).text()
    assert "<b>Backup</b>" in text and "<b>Snapshot</b>" in text and "<b>Clone</b>" not in text
    assert "<b>Clone</b>" in app.kinds_legend("clone").text()
    assert "&nbsp;" not in text
