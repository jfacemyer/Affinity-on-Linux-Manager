"""The manager's own menu entry: offered once, written safely, removable."""
import sys

import pytest

from affinity_manager import desktopentry, selfentry, settings


@pytest.fixture
def env(tmp_path, monkeypatch):
    store = {}
    monkeypatch.setattr(settings, "get", lambda k, d=None: store.get(k, d))
    monkeypatch.setattr(settings, "set", lambda k, v: store.__setitem__(k, v))
    monkeypatch.setenv("XDG_DATA_HOME", str(tmp_path / "data"))
    monkeypatch.setattr(desktopentry, "refresh_menu", lambda: None)
    monkeypatch.setattr(desktopentry, "find_icon", lambda: None)
    launcher = tmp_path / "keep" / "affinity-on-linux-manager.py"
    launcher.parent.mkdir()
    launcher.write_text("# launcher")
    monkeypatch.setenv("AFFINITY_MANAGER_LAUNCHER", str(launcher))
    monkeypatch.delenv("AFFINITY_MANAGER_SELF_REPO", raising=False)
    monkeypatch.delenv("AFFINITY_MANAGER_FROM_URL", raising=False)
    return launcher


def test_offered_once_and_only_with_a_launcher(env, monkeypatch):
    assert selfentry.should_offer()
    selfentry.mark_offered()
    assert not selfentry.should_offer()


def test_not_offered_without_a_launcher(env, monkeypatch):
    monkeypatch.delenv("AFFINITY_MANAGER_LAUNCHER")
    assert not selfentry.should_offer()
    with pytest.raises(RuntimeError):
        selfentry.write()


def test_the_entry_starts_the_cached_copy(env):
    written = selfentry.write()
    text = written.read_text()
    assert f"Exec={sys.executable} {env} --cached" in text
    assert selfentry.exists() and not selfentry.should_offer()


def test_someone_elses_file_is_neither_replaced_nor_removed(env):
    foreign = selfentry.path()
    foreign.parent.mkdir(parents=True)
    foreign.write_text("[Desktop Entry]\nName=Mine\n")
    with pytest.raises(RuntimeError):
        selfentry.write()
    assert not selfentry.remove()
    assert foreign.read_text() == "[Desktop Entry]\nName=Mine\n"


def test_remove_takes_away_only_ours(env):
    selfentry.write()
    assert selfentry.remove()
    assert not selfentry.path().exists()


def test_an_entry_from_another_source_keeps_checking_there(env, monkeypatch):
    monkeypatch.setenv("AFFINITY_MANAGER_SELF_REPO", "https://git.example.org/o/m")
    text = selfentry.write().read_text()
    assert (f"Exec=env AFFINITY_MANAGER_REPO=https://git.example.org/o/m "
            f"{sys.executable} {env} --cached") in text


def test_started_from_the_url_it_asks_again(env, monkeypatch):
    selfentry.mark_offered()
    monkeypatch.setenv("AFFINITY_MANAGER_FROM_URL", "1")
    assert selfentry.should_offer()
    selfentry.write()
    assert not selfentry.should_offer()     # not once it is there


def test_from_the_menu_it_asks_only_the_first_time(env, monkeypatch):
    monkeypatch.delenv("AFFINITY_MANAGER_FROM_URL", raising=False)
    assert selfentry.should_offer()
    selfentry.mark_offered()
    assert not selfentry.should_offer()


def test_the_icon_comes_and_goes_with_the_entry(env, tmp_path):
    icon = tmp_path / "data/icons/hicolor/scalable/apps/affinity-on-linux-manager.svg"
    assert not icon.exists()
    text = selfentry.write().read_text()
    assert icon.read_bytes() == selfentry.ICON_SOURCE.read_bytes()
    assert "Icon=affinity-on-linux-manager" in text.splitlines()
    assert "StartupWMClass=Affinity on Linux Manager" in text.splitlines()
    assert selfentry.remove()
    assert not icon.exists()


def test_the_desktop_identity_matches_the_entry():
    """The task bar joins a window to its menu entry and icon by this name."""
    assert selfentry.FILE_NAME == f"{selfentry.APP_ID}.desktop"
    assert selfentry.ICON_SOURCE.is_file()
    assert selfentry.ICON_SOURCE.stem == selfentry.APP_ID
