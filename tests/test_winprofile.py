"""The Windows profile folders an AppImage install lacked (discussion #252).

On throw-away prefixes and a throw-away home: nothing here reads or writes
the real home's folders.
"""
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from affinity_manager import probe, winprofile

USER = "affinityonlinux"


@pytest.fixture
def where(tmp_path, monkeypatch):
    home = tmp_path / "home"
    home.mkdir()
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.delenv("XDG_CONFIG_HOME", raising=False)
    prefix = tmp_path / "prefix"
    (prefix / "drive_c" / "users").mkdir(parents=True)
    (prefix / probe.WINDOWS_USER_FILE).write_text(USER + "\n")
    return prefix, home


def profile(prefix):
    return prefix / "drive_c" / "users" / USER


def test_an_empty_users_folder_gets_every_folder_wine_makes(where):
    prefix, home = where
    made = winprofile.ensure(prefix)
    p = profile(prefix)
    for rel in winprofile.USER_FOLDERS:
        assert (p / rel).is_dir() and not (p / rel).is_symlink(), rel
    for rel in winprofile.PUBLIC_FOLDERS:
        assert (prefix / "drive_c" / "users" / "Public" / rel).is_dir()
    assert (p / "Desktop").is_dir() and (p / "AppData" / "Local" / "Temp").is_dir()
    assert len(made) == len(winprofile.USER_FOLDERS) + len(winprofile.PUBLIC_FOLDERS)
    assert winprofile.missing(prefix) == []
    assert winprofile.ensure(prefix) == []                  # nothing twice
    assert list(home.iterdir()) == []                       # the home untouched


def test_the_home_folders_are_linked_as_wine_links_them(where):
    prefix, home = where
    (home / "Desktop").mkdir()
    (home / "Docs").mkdir()
    (home / "Pictures").mkdir()
    (home / ".config").mkdir()
    (home / ".config" / "user-dirs.dirs").write_text(
        '# written by xdg-user-dirs-update\nXDG_DOCUMENTS_DIR="$HOME/Docs"\n'
        'XDG_PICTURES_DIR="$HOME/Pictures"\n')
    winprofile.ensure(prefix)
    p = profile(prefix)
    assert (p / "Desktop").resolve() == home / "Desktop"     # no XDG entry: $HOME/Desktop
    assert (p / "Documents").resolve() == home / "Docs"      # the XDG folder
    assert (p / "Music").is_dir() and not (p / "Music").is_symlink()   # no such folder
    # Nothing is made inside the real folders: no ~/Pictures/Screenshots.
    assert not (home / "Pictures" / "Screenshots").exists()
    assert sorted(x.name for x in home.iterdir()) == [".config", "Desktop", "Docs", "Pictures"]


def test_link_home_off_makes_plain_folders(where):
    prefix, home = where
    (home / "Desktop").mkdir()
    winprofile.ensure(prefix, link_home=False)
    assert not (profile(prefix) / "Desktop").is_symlink()


def test_nothing_there_is_replaced(where):
    prefix, home = where
    (home / "Desktop").mkdir()
    p = profile(prefix)
    (p / "Documents").mkdir(parents=True)
    (p / "Documents" / "work.af").write_text("his work")
    (p / "Desktop").mkdir()                                 # empty, but his
    (p / "Favorites").write_text("a file, oddly")
    winprofile.ensure(prefix)
    assert (p / "Documents" / "work.af").read_text() == "his work"
    assert (p / "Desktop").is_dir() and not (p / "Desktop").is_symlink()
    assert (p / "Favorites").read_text() == "a file, oddly"


def test_a_dangling_link_is_replaced(where):
    prefix, _home = where
    p = profile(prefix)
    p.mkdir(parents=True)
    (p / "Desktop").symlink_to("/home/somebody-else/Desktop")
    assert f"{USER}/Desktop" in winprofile.missing(prefix)
    winprofile.ensure(prefix)
    assert (p / "Desktop").is_dir() and not (p / "Desktop").is_symlink()


def test_relink_empty_turns_the_builds_empty_folders_into_links(where):
    prefix, home = where
    winprofile.ensure(prefix, link_home=False)              # what the image ships
    p = profile(prefix)
    (p / "Documents" / "kept.txt").write_text("not empty")
    for name in ("Desktop", "Documents", "Pictures"):
        (home / name).mkdir()
    winprofile.ensure(prefix, relink_empty=True)
    assert (p / "Desktop").resolve() == home / "Desktop"
    assert (p / "Pictures").resolve() == home / "Pictures"   # its empty Screenshots too
    assert not (p / "Documents").is_symlink()                # has a file: left alone
    assert (p / "Documents" / "kept.txt").is_file()


def test_without_a_fixed_name_the_login_name_is_the_user(where, monkeypatch):
    prefix, _home = where
    (prefix / probe.WINDOWS_USER_FILE).unlink()
    monkeypatch.setenv("USER", "joe")
    winprofile.ensure(prefix)
    assert (prefix / "drive_c" / "users" / "joe" / "Desktop").is_dir()


def test_xdg_dirs_are_read_the_way_wine_reads_them(tmp_path):
    home = tmp_path / "h"
    config = tmp_path / "c"
    config.mkdir()
    (config / "user-dirs.dirs").write_text(
        'XDG_DESKTOP_DIR="$HOME/My \\"Desk\\""\n'
        'XDG_MUSIC_DIR="/srv/music"\n'
        'XDG_VIDEOS_DIR="relative/is/ignored"\n'
        'XDG_DOWNLOAD_DIR="$HOME/"\n')
    assert winprofile.xdg_dir("XDG_DESKTOP_DIR", home, config) == home / 'My "Desk"'
    assert winprofile.xdg_dir("XDG_MUSIC_DIR", home, config) == Path("/srv/music")
    assert winprofile.xdg_dir("XDG_VIDEOS_DIR", home, config) is None
    assert winprofile.xdg_dir("XDG_DOWNLOAD_DIR", home, config) == home
    assert winprofile.xdg_dir("XDG_PICTURES_DIR", home, config) is None
