"""A prefix the manager builds links its Wine as Affinity-on-Linux-Wine; one
the old installer made, as ElementalWarriorWine. Everything that reads the
link must accept both, and Clean may never offer either link as a Wine build
the prefix is not using."""
from pathlib import Path

import pytest

from affinity_manager import defaultentry, maintenance, probe


def prefix_with_link(tmp_path: Path, name: str) -> Path:
    store = tmp_path / "Store" / "wine" / "11.22-r3"
    (store / "bin").mkdir(parents=True)
    (store / "bin" / "wine").write_text("#!")
    p = tmp_path / "prefix"
    app = p / "drive_c" / "Program Files" / "Affinity" / "Affinity"
    app.mkdir(parents=True)
    (app / "Affinity.exe").write_bytes(b"MZ")
    (app / "affinity-on-linux.exe").write_bytes(b"MZ")
    (p / "dosdevices").mkdir()
    (p / "system.reg").write_text("WINE REGISTRY Version 2\n")
    (p / "user.reg").write_text("WINE REGISTRY Version 2\n")
    (p / name).symlink_to(store)
    return p


@pytest.mark.parametrize("name", probe.WINE_LINKS)
def test_clean_never_offers_the_link(tmp_path, name):
    p = prefix_with_link(tmp_path, name)
    assert probe.wine_link(p) == p / name
    assert maintenance.describe_builds(p) == []
    assert not [i for i in maintenance.cleanable(p) if i.path.name == name]


@pytest.mark.parametrize("name", probe.WINE_LINKS)
def test_the_menu_command_runs_the_links_wine(tmp_path, name):
    p = prefix_with_link(tmp_path, name)
    command, _ = defaultentry.launch_command(p)
    assert command.argv[0] == str(p / name / "bin" / "wine")


@pytest.mark.parametrize("name", probe.WINE_LINKS)
def test_active_wine_reads_either_link(tmp_path, name, monkeypatch):
    monkeypatch.setattr(probe, "wine_of_running", lambda _p: None)
    assert probe.active_wine(prefix_with_link(tmp_path, name)) == "11.22-r3 (link)"
