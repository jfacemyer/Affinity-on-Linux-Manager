"""An AppImage install taking the Default: documents and the Canva sign-in.

Against a throw-away XDG data directory, with xdg-mime, the menu refresh and
the MIME database stubbed, so nothing here touches the real desktop.
"""
import json
import sys
import types
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from test_appimage import make_image

from affinity_manager import (
    appimage,
    appimage_cli,
    appimagedefault,
    defaultentry,
    desktopentry,
    registry,
)


@pytest.fixture
def host(tmp_path, monkeypatch):
    monkeypatch.setenv("XDG_DATA_HOME", str(tmp_path / "data"))
    (tmp_path / "home").mkdir()
    monkeypatch.setenv("HOME", str(tmp_path / "home"))     # winprofile links into it
    monkeypatch.delenv("XDG_CONFIG_HOME", raising=False)
    monkeypatch.setattr(registry, "manager_dir", lambda: tmp_path / "Manager")
    monkeypatch.setattr(desktopentry, "refresh_menu", lambda: None)
    monkeypatch.setattr(desktopentry, "find_icon", lambda: None)
    monkeypatch.setattr(appimagedefault, "update_mime", lambda d: None)
    defaults = {}
    monkeypatch.setattr(defaultentry, "xdg_mime_default",
                        lambda entry, mime: defaults.__setitem__(mime, entry))
    image = make_image(tmp_path, built="2026-12-02T00:00:00+00:00")
    mime = image.root / appimagedefault.MIME_DIR
    mime.mkdir(parents=True)
    (mime / "x-wine-extension-af.xml").write_text("<mime-info/>")
    (mime / appimagedefault.THUMBNAILER).write_text("[Thumbnailer Entry]")
    (image.root / "affinity.svg").write_text("<svg/>")
    image.path.write_text("appimage")
    P = tmp_path / "home" / ".affinity-appimage-wineprefix"
    appimage.install(appimage.plan_install(image, P, appimage.LINKED))
    return types.SimpleNamespace(tmp=tmp_path, image=image, P=P, defaults=defaults,
                                 data=tmp_path / "data")


def manager_default(host, name="Work"):
    """A Default the manager wrote for another prefix."""
    apps = desktopentry.applications_dir()
    apps.mkdir(parents=True, exist_ok=True)
    defaultentry.main_entry().write_text(
        f"[Desktop Entry]\nName=Affinity\nExec=wine x %F\n{defaultentry.DEFAULT_MARKER}={name}\n")


def test_with_nobody_holding_them_it_takes_documents_and_sign_in(host):
    assert appimagedefault.what_to_do(host.P, host.image.path)[0] == "take"
    appimagedefault.make_default(host.P, host.image.root)
    main = defaultentry.main_entry().read_text()
    assert str(host.image.path) in main and "%F" in main and "MimeType=application/af;" in main
    assert "%u" in defaultentry.url_handler().read_text()
    assert host.defaults["application/af"] == "Affinity.desktop"
    assert host.defaults["x-scheme-handler/affinity"] == "affinity-url-handler.desktop"
    assert (host.data / "mime" / "packages" / "affinity-x-wine-extension-af.xml").is_file()
    assert (host.data / "thumbnailers" / appimagedefault.THUMBNAILER).is_file()
    assert (host.data / "icons" / "hicolor" / "scalable" / "apps" / "affinity.svg").is_file()
    assert appimagedefault.holder(host.P).kind == appimagedefault.THIS
    assert appimagedefault.what_to_do(host.P, host.image.path)[0] == "nothing"


def test_taken_away_by_hand_it_is_not_put_back(host):
    appimagedefault.make_default(host.P, host.image.root)
    defaultentry.main_entry().unlink()
    defaultentry.url_handler().unlink()
    assert appimagedefault.what_to_do(host.P, host.image.path)[0] == "nothing"


def test_a_moved_appimage_rewrites_the_entries(host):
    appimagedefault.make_default(host.P, host.image.root)
    moved = host.tmp / "Applications" / "Affinity.AppImage"
    moved.parent.mkdir()
    host.image.path.rename(moved)
    appimage.remember_image(host.P, moved)
    assert appimagedefault.what_to_do(host.P, moved)[0] == "refresh"
    appimagedefault.make_default(host.P, host.image.root)
    assert str(moved) in defaultentry.main_entry().read_text()


def test_another_default_is_asked_about_and_a_keep_remembered(host):
    manager_default(host, "Work")
    action, h = appimagedefault.what_to_do(host.P, host.image.path)
    assert action == "ask" and h.label == "Work" and h.by_manager
    appimagedefault.keep(host.P, h)
    assert appimagedefault.what_to_do(host.P, host.image.path)[0] == "nothing"
    manager_default(host, "Test")
    assert appimagedefault.what_to_do(host.P, host.image.path)[0] == "ask"


def test_an_installer_entry_counts_as_another_default(host):
    desktopentry.applications_dir().mkdir(parents=True)
    defaultentry.main_entry().write_text(
        '[Desktop Entry]\nExec=env "WINEPREFIX=/home/joe/.AffinityLinux" wine a.exe %F\n')
    action, h = appimagedefault.what_to_do(host.P, host.image.path)
    assert action == "ask" and "/home/joe/.AffinityLinux" in h.label and not h.by_manager


def test_the_managers_name_for_the_install_is_used(host):
    registry.registry_path().parent.mkdir(parents=True)
    registry.registry_path().write_text(json.dumps(
        {"prefixes": [{"name": "Portable", "path": str(host.P)}]}))
    appimagedefault.make_default(host.P, host.image.root)
    assert defaultentry.current() == "Portable"
    assert appimagedefault.holder(host.P).kind == appimagedefault.THIS


def ui(answer):
    asked = []
    def choose(text, options, default=0):
        asked.append(text)
        return answer
    return types.SimpleNamespace(mode="zenity", choose=choose,
                                 info=lambda *a, **k: None), asked


def test_start_takes_over_when_told_to(host):
    manager_default(host, "Work")
    u, asked = ui(0)
    appimage_cli._desktop(host.image, host.P, u)
    assert asked and "<b>Work</b>" in asked[0] and "Make Default" in asked[0]
    assert defaultentry.current() == appimagedefault.NAME


def test_start_keeps_the_other_default_when_told_to(host):
    manager_default(host, "Work")
    u, asked = ui(1)
    appimage_cli._desktop(host.image, host.P, u)
    assert defaultentry.current() == "Work"
    u, asked = ui(0)
    appimage_cli._desktop(host.image, host.P, u)
    assert asked == [] and defaultentry.current() == "Work"


def test_with_nobody_to_ask_nothing_is_written(host):
    u = types.SimpleNamespace(mode="none")
    appimage_cli._desktop(host.image, host.P, u)
    assert not defaultentry.main_entry().exists()


# ── its own menu entry while another install is the Default (#252) ──────────


def own(host):
    return appimagedefault.own_entry_path(host.P)


def test_keeping_the_other_default_still_gives_the_appimage_a_menu_entry(host):
    manager_default(host, "Work")
    u, _ = ui(1)
    appimage_cli._desktop(host.image, host.P, u)
    assert defaultentry.current() == "Work"
    text = own(host).read_text()
    assert "Name=Affinity — Affinity AppImage" in text
    assert str(host.image.path) in text and "MimeType" not in text
    assert f"{desktopentry.MARKER}={appimagedefault.NAME}" in text
    assert defaultentry.main_entry().read_text().count("Exec=wine x %F") == 1


def test_the_entry_is_made_on_a_later_start_too(host):
    """An install that answered "keep" before this was fixed: no question
    now, and the entry is made."""
    manager_default(host, "Work")
    appimagedefault.keep(host.P, appimagedefault.holder(host.P))
    u, asked = ui(0)
    appimage_cli._desktop(host.image, host.P, u)
    assert asked == [] and own(host).is_file()


def test_a_deleted_entry_is_not_put_back_and_a_moved_appimage_rewrites_it(host):
    manager_default(host, "Work")
    u, _ = ui(1)
    appimage_cli._desktop(host.image, host.P, u)
    own(host).unlink()
    appimage_cli._desktop(host.image, host.P, u)
    assert not own(host).exists()

    appimagedefault._mark(host.P, **{appimagedefault.OWN_ENTRY: None})
    appimage_cli._desktop(host.image, host.P, u)
    moved = host.tmp / "Applications" / "Affinity.AppImage"
    moved.parent.mkdir()
    host.image.path.rename(moved)
    host.image.path = moved
    appimage.remember_image(host.P, moved)
    appimage_cli._desktop(host.image, host.P, u)
    assert str(moved) in own(host).read_text()


def test_somebody_elses_file_under_that_name_is_left_alone(host):
    manager_default(host, "Work")
    own(host).write_text("[Desktop Entry]\nName=Mine\n")
    u, _ = ui(1)
    appimage_cli._desktop(host.image, host.P, u)
    assert own(host).read_text() == "[Desktop Entry]\nName=Mine\n"


def test_becoming_the_default_removes_its_own_entry(host):
    manager_default(host, "Work")
    u, _ = ui(1)
    appimage_cli._desktop(host.image, host.P, u)
    assert own(host).is_file()
    appimagedefault.make_default(host.P, host.image.root)
    assert not own(host).exists()
    assert defaultentry.current() == appimagedefault.NAME
    # And back once another install takes the Default again.
    manager_default(host, "Work")
    appimage_cli._desktop(host.image, host.P, u)
    assert own(host).is_file()


def test_no_entry_of_its_own_while_it_is_the_default_or_nobody_is(host):
    u, _ = ui(0)
    appimage_cli._desktop(host.image, host.P, u)            # nobody: takes it
    assert defaultentry.current() == appimagedefault.NAME and not own(host).exists()
    defaultentry.main_entry().unlink()
    defaultentry.url_handler().unlink()
    appimage_cli._desktop(host.image, host.P, u)            # taken away by hand
    assert not own(host).exists()


def test_the_managers_sign_in_router_is_not_another_install(tmp_path, monkeypatch):
    from affinity_manager import appimagedefault, defaultentry, desktopentry
    monkeypatch.setenv("XDG_DATA_HOME", str(tmp_path / "data"))
    apps = desktopentry.applications_dir()
    apps.mkdir(parents=True)
    defaultentry.url_handler().write_text(
        "[Desktop Entry]\nExec=python3 -I /m/sign-in/affinity_sign_in.py %u\n"
        f"{desktopentry.SIGNIN_MARKER}=router\n")
    assert appimagedefault.holder(tmp_path / "install").kind == appimagedefault.NOBODY


# ── listed with the manager's sign-in router while another is the Default ──


def router(host):
    """The manager's sign-in router as the affinity:// handler."""
    apps = desktopentry.applications_dir()
    apps.mkdir(parents=True, exist_ok=True)
    defaultentry.url_handler().write_text(
        "[Desktop Entry]\nExec=python3 -I /m/sign-in/affinity_sign_in.py %u\n"
        f"{desktopentry.SIGNIN_MARKER}=router\n")
    folder = defaultentry.router_dir()
    folder.mkdir(parents=True, exist_ok=True)
    (folder / defaultentry.ROUTER).write_text("# router\n")


def test_keeping_the_other_default_lists_the_appimage_with_the_router(host):
    manager_default(host, "Work")
    router(host)
    u, asked = ui(1)
    appimage_cli._desktop(host.image, host.P, u)
    assert defaultentry.current() == "Work"
    assert "either way" in asked[0] and "will not finish" not in asked[0]
    data = json.loads(appimagedefault.route_file(host.P).read_text())
    assert data["path"] == str(host.P) and str(host.image.path) in data["argv"]
    assert data["name"] == appimagedefault.NAME


def test_without_the_router_the_question_says_what_keeping_costs(host):
    manager_default(host, "Work")
    u, asked = ui(1)
    appimage_cli._desktop(host.image, host.P, u)
    assert "will not finish" in asked[0] and "either way" not in asked[0]
    assert not appimagedefault.route_file(host.P).exists()
