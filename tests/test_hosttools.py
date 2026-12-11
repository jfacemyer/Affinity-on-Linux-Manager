"""What an install needs from the computer, said before it starts, with the
one command for this distribution. On 2026-12-11 an audit found nothing
checked for cabextract, without which winetricks stops at the Visual C++
runtime after ten minutes of .NET."""
import os
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from affinity_manager import hosttools


def release(tmp_path, text):
    p = tmp_path / "os-release"
    p.write_text(text)
    return p


@pytest.mark.parametrize("text, family", [
    ('ID=ubuntu\nID_LIKE=debian\n', "apt"),
    ('ID=linuxmint\nID_LIKE="ubuntu debian"\n', "apt"),
    ('ID=fedora\n', "dnf"),
    ('ID="opensuse-tumbleweed"\nID_LIKE="opensuse suse"\n', "zypper"),
    ('ID=manjaro\nID_LIKE=arch\n', "pacman"),
    ('ID=cachyos\nID_LIKE=arch\n', "pacman"),
    ('ID=nixos\n', None),
])
def test_the_distribution_family_comes_from_os_release(tmp_path, text, family):
    assert hosttools.family(release(tmp_path, text)) == family


def test_one_command_installs_everything_missing():
    every = list(hosttools.FOR_INSTALL)
    assert hosttools.command(every, "pacman") == "sudo pacman -S --needed cabextract curl 7zip"
    assert hosttools.command(every, "apt") == "sudo apt install cabextract curl p7zip-full"
    assert hosttools.command(every, "dnf") == "sudo dnf install cabextract curl /usr/bin/7z"
    assert hosttools.command([hosttools.CABEXTRACT], "zypper") == "sudo zypper install cabextract"
    assert hosttools.command(every, None) is None


def test_any_one_downloader_will_do():
    have = {"wget", "7z"}
    gone = hosttools.missing(hosttools.FOR_INSTALL, which=lambda c: c in have or None)
    assert gone == [hosttools.CABEXTRACT]


def test_a_step_refuses_with_the_command(monkeypatch):
    monkeypatch.setattr(hosttools, "family", lambda: "apt")
    with pytest.raises(ValueError) as caught:
        hosttools.require(hosttools.FOR_WINETRICKS, ValueError,
                          which=lambda c: None if c == "cabextract" else "/usr/bin/" + c)
    text = str(caught.value)
    assert "missing cabextract" in text and "sudo apt install cabextract" in text
    assert "Visual C++" in text


def test_new_prefix_holds_install_until_the_tools_are_there(tmp_path, monkeypatch):
    from PyQt6.QtWidgets import QApplication

    import AffinityLinuxManager as app
    from affinity_manager import registry
    from affinity_manager import release as release_mod
    qapp = QApplication.instance() or QApplication([])
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    monkeypatch.setattr(registry, "manager_dir", lambda: tmp_path / "meta")
    monkeypatch.setattr(registry, "base_dir", lambda: tmp_path / "base")
    monkeypatch.setattr(release_mod, "current",
                        lambda *a, **k: release_mod.Release("3.3.3.5004", "2026-12-01"))
    present = {"curl", "7z"}
    monkeypatch.setattr(hosttools.shutil, "which", lambda c: c in present or None)
    monkeypatch.setattr(hosttools, "family", lambda *a: "pacman")
    d = app.NewPrefixDialog(None, registry.Registry(tmp_path / "prefixes.json"))
    try:
        assert not d.tools_box.isHidden() and not d.ok.isEnabled()
        assert d.tools_command.text() == "sudo pacman -S --needed cabextract"
        present.add("cabextract")
        d._check_tools()
        assert d.tools_box.isHidden() and d.ok.isEnabled()
    finally:
        d.reject()
    del qapp


@pytest.mark.parametrize("text", ['ID=steamos\nID_LIKE=arch\n', 'ID=bazzite\nID_LIKE="fedora"\n',
                                  'ID=fedora\nVARIANT_ID=silverblue\n'])
def test_a_read_only_system_is_offered_no_package_command(tmp_path, text):
    # Code review 2026-12-11: SteamOS was offered sudo pacman, Silverblue and
    # Bazzite sudo dnf. Silverblue says so only in /run/ostree-booted.
    ostree = tmp_path / "ostree-booted"
    if "silverblue" in text:
        ostree.write_text("")
    assert hosttools.family(release(tmp_path, text), ostree) is None
    assert hosttools.read_only(release(tmp_path, text), ostree)
    assert hosttools.command([hosttools.CABEXTRACT], None) is None


def test_the_read_only_list_is_the_bootstraps():
    import importlib.util
    path = Path(__file__).resolve().parents[1] / "affinity-on-linux-manager.py"
    spec = importlib.util.spec_from_file_location("bootstrap_for_test", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    assert module.IMMUTABLE_IDS == hosttools.IMMUTABLE_IDS


def test_zstd_is_asked_for_where_python_cannot_unpack_tar_zst(monkeypatch):
    # vkd3d-proton is a .tar.zst; before 3.14 the store runs the zstd program.
    monkeypatch.setattr(hosttools, "needs_zstd", lambda: True)
    assert hosttools.ZSTD in hosttools.for_install()
    gone = hosttools.missing(which=lambda c: None if c == "zstd" else "/usr/bin/" + c)
    assert gone == [hosttools.ZSTD]
    monkeypatch.setattr(hosttools, "needs_zstd", lambda: False)
    assert hosttools.ZSTD not in hosttools.for_install()
