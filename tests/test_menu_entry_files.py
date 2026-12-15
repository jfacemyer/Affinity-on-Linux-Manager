"""R52, R53, R76: menu entries made from Commands, one file each."""
import pytest

from affinity_manager import commands, desktopentry, probe


@pytest.fixture
def apps(tmp_path, monkeypatch):
    monkeypatch.setenv("XDG_DATA_HOME", str(tmp_path / "data"))
    monkeypatch.setattr(desktopentry, "refresh_menu", lambda: None)
    monkeypatch.setattr(desktopentry, "find_icon", lambda: None)
    return tmp_path / "data" / "applications"


def cmd(label="Wine configuration", wine=""):
    return commands.Command("Wine tools", label, "detail", ["/w/bin/winecfg"], wine=wine)


def test_names_that_slug_alike_get_their_own_files(apps):
    # R76: "Affinity 3.3" and "Affinity 3-3" both became affinity-3-3.
    a = desktopentry.write("Affinity 3.3", cmd())
    b = desktopentry.write("Affinity 3-3", cmd())
    assert a != b and a.is_file() and b.is_file()
    assert desktopentry.remove("Affinity 3-3", cmd())
    assert a.is_file() and not b.exists()
    assert desktopentry.exists("Affinity 3.3", cmd())


def test_each_wine_row_has_its_own_entry(apps):
    # R52: the same label under every Wine shared one file.
    own = desktopentry.write("P", cmd())
    system = desktopentry.write("P", cmd(wine=commands.SYSTEM_WINE))
    assert own != system
    desktopentry.remove("P", cmd(wine=commands.SYSTEM_WINE))
    assert own.is_file() and desktopentry.exists("P", cmd())


def test_an_entry_from_before_is_still_found(apps):
    apps.mkdir(parents=True)
    old = apps / "affinity-manager-p-wine-configuration.desktop"
    old.write_text(f"[Desktop Entry]\n{desktopentry.MARKER}=P\n{desktopentry.COMMAND_MARKER}=Wine configuration\n")
    assert desktopentry.entry_path("P", "Wine configuration") == old


def test_the_menus_wine_row_runs_through_the_link(tmp_path, monkeypatch):
    # R53: the entry pinned the store build the link pointed to that day.
    build = tmp_path / "Store" / "12.0-rc1-r5"
    (build / "bin").mkdir(parents=True)
    (build / "bin" / "wine").write_text("")
    (build / "bin" / "winecfg").write_text("")
    prefix = tmp_path / "P"
    prefix.mkdir()
    (prefix / "Affinity-on-Linux-Wine").symlink_to(build)
    monkeypatch.setattr(commands.shutil, "which", lambda _n: None)
    rows = [c for c in commands.for_prefix(prefix) if c.label == "Wine configuration"]
    assert rows and rows[0].argv[0] == str(prefix / "Affinity-on-Linux-Wine" / "bin" / "winecfg")
    assert rows[0].wine == ""
    assert probe.wine_link(prefix) is not None
