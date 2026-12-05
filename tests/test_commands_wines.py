"""The Commands window's Wines: each once, the menu's marked, the system's
careful (a different Wine updates the prefix to itself)."""
from pathlib import Path

from affinity_manager import commands


def build(root: Path, name: str, tools=("winecfg", "regedit", "wineboot", "wineserver")) -> Path:
    d = root / name / "bin"
    d.mkdir(parents=True)
    for tool in ("wine", *tools):
        (d / tool).write_text("#!/bin/sh\n")
    return root / name


def old_installer_prefix(tmp_path):
    """A build in the prefix, and the link to it beside it."""
    p = tmp_path / "Old"
    p.mkdir()
    real = build(p, "ElementalWarrior-wine-11.22")
    (p / "ElementalWarriorWine").symlink_to(real)
    return p


def test_a_link_and_its_build_are_one_wine(tmp_path, monkeypatch):
    monkeypatch.setattr(commands.shutil, "which", lambda _n: None)
    wines = commands._wine_binaries(old_installer_prefix(tmp_path))
    assert [(label, kind) for label, _b, kind in wines] == [("ElementalWarrior-wine-11.22", commands.IN_USE)]


def test_a_store_build_is_named_by_its_folder_and_others_follow(tmp_path, monkeypatch):
    monkeypatch.setattr(commands.shutil, "which", lambda _n: None)
    store = tmp_path / "Store" / "wine"
    p = tmp_path / "New"
    p.mkdir()
    (p / "Affinity-on-Linux-Wine").symlink_to(build(store, "11.22-r3"))
    build(p, "ElementalWarrior-wine-11.21")
    wines = commands._wine_binaries(p)
    assert [(label, kind) for label, _b, kind in wines] == [
        ("11.22-r3", commands.IN_USE), ("ElementalWarrior-wine-11.21", commands.OWN)]


def test_system_wine_comes_last_and_every_command_on_it_is_careful(tmp_path, monkeypatch):
    system = build(tmp_path / "usr", "sys") / "bin" / "wine"
    monkeypatch.setattr(commands.shutil, "which", lambda n: str(system) if n == "wine" else None)
    p = old_installer_prefix(tmp_path)
    app = p / "drive_c/Program Files/Affinity/Affinity"
    app.mkdir(parents=True)
    (app / "Affinity.exe").write_bytes(b"MZ")
    wines = commands._wine_binaries(p)
    assert wines[-1][0] == commands.SYSTEM_WINE and wines[-1][2] == commands.SYSTEM
    listed = commands.for_prefix(p)
    # wineserver -k only signals a running server; it starts no update.
    on_system = [c for c in listed if "system Wine" in c.group and c.label != "Shut the prefix down"]
    assert on_system and all(c.risky and c.changes for c in on_system)
    assert all(c.detail.startswith(commands.SYSTEM_WARNING) for c in on_system)
    mine = [c for c in listed if c.group.startswith("Affinity (ElementalWarrior-wine-11.22")]
    assert mine and not any(c.risky for c in mine)
    assert mine[0].group == "Affinity (ElementalWarrior-wine-11.22, the menu's)"
    assert not any("Affinity" in c.group for c in listed if c.group.startswith("Wine tools"))
