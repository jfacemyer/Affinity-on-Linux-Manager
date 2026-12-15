"""The Default entry and the per-prefix menu entries.

Run against a throw-away XDG data directory with xdg-mime and the menu refresh
stubbed, so nothing here touches the real menu or document associations.
"""
import json
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from affinity_manager import defaultentry, desktopentry, registry, signinroute  # noqa: E402


def make_prefix(root: Path, name: str, build="ElementalWarrior-wine-11.19", handler=True):
    prefix = root / name
    wine = prefix / build / "bin" / "wine"
    wine.parent.mkdir(parents=True)
    wine.write_text("")
    (prefix / build / "lib" / "wine" / "x86_64-windows").mkdir(parents=True)
    (prefix / build / "lib" / "wine" / "x86_64-windows" / "wintypes.dll").write_bytes(
        "WinMetaData".encode("utf-16-le"))
    (prefix / "ElementalWarriorWine").symlink_to(prefix / build)
    app = prefix / "drive_c" / "Program Files" / "Affinity" / "Affinity"
    app.mkdir(parents=True)
    (app / "AffinityHook.exe").write_text("")
    if handler:
        (app / "affinity-on-linux.exe").write_text("")
    return prefix


@pytest.fixture
def host(tmp_path, monkeypatch):
    monkeypatch.setenv("XDG_DATA_HOME", str(tmp_path / "data"))
    monkeypatch.setattr(registry, "manager_dir", lambda: tmp_path / "meta")
    monkeypatch.setattr(desktopentry, "refresh_menu", lambda: None)
    monkeypatch.setattr(desktopentry, "find_icon", lambda: None)
    defaults = {}
    monkeypatch.setattr(defaultentry, "xdg_mime_default",
                        lambda entry, mime: defaults.__setitem__(mime, entry))
    return tmp_path, defaults


def test_making_a_prefix_the_default_takes_the_menu_entry_documents_and_sign_in(host):
    root, defaults = host
    work = make_prefix(root, "Work")
    defaultentry.apply(defaultentry.plan("Work", work))
    main = defaultentry.main_entry().read_text()
    assert defaultentry.current() == "Work"
    assert f"WINEPREFIX={work}" in main and "affinity-on-linux.exe" in main and main.count("%F") == 1
    assert "MimeType=application/af;" in main
    assert "%u" in defaultentry.url_handler().read_text()
    assert defaults["application/afphoto"] == "Affinity.desktop"
    assert defaults["x-scheme-handler/affinity"] == "affinity-url-handler.desktop"


def test_switching_the_default_names_both_prefixes(host):
    root, _ = host
    work, test = make_prefix(root, "Work"), make_prefix(root, "Test")
    defaultentry.apply(defaultentry.plan("Work", work))
    plan = defaultentry.plan("Test", test)
    assert "Work" in plan.summary and "Test" in plan.summary
    defaultentry.apply(plan)
    assert defaultentry.current() == "Test"
    assert f"WINEPREFIX={test}" in defaultentry.main_entry().read_text()


def test_an_entry_somebody_else_wrote_is_moved_aside_not_deleted(host):
    root, _ = host
    work = make_prefix(root, "Work")
    apps = desktopentry.applications_dir()
    apps.mkdir(parents=True)
    defaultentry.main_entry().write_text("[Desktop Entry]\nName=Affinity\nExec=env WINEPREFIX=/old wine x\n")
    plan = defaultentry.plan("Work", work)
    assert plan.foreign and plan.from_launches == "/old" and "/old" in plan.summary
    notes = defaultentry.apply(plan)
    kept = list(defaultentry.backup_dir().glob("Affinity.desktop.*"))
    assert len(kept) == 1 and "WINEPREFIX=/old" in kept[0].read_text()
    assert any("moved" in n for n in notes)


def test_without_the_handler_exe_documents_are_not_claimed(host):
    root, defaults = host
    work = make_prefix(root, "Work", handler=False)
    notes = defaultentry.apply(defaultentry.plan("Work", work))
    main = defaultentry.main_entry().read_text()
    assert "AffinityHook.exe" in main and "%F" not in main and "MimeType" not in main
    assert "application/af" not in defaults
    assert any("affinity-on-linux.exe" in n for n in notes)


def test_a_wine_that_cannot_take_the_sign_in_leaves_the_handler_alone(host):
    root, defaults = host
    work = make_prefix(root, "Old", build="ElementalWarrior-wine-11.12")
    (work / "ElementalWarrior-wine-11.12" / "lib" / "wine" / "x86_64-windows" / "wintypes.dll").write_bytes(b"")
    plan = defaultentry.plan("Old", work)
    assert not plan.sign_in and "sign-in" in plan.summary
    defaultentry.apply(plan)
    assert not defaultentry.url_handler().exists()
    assert "x-scheme-handler/affinity" not in defaults


def test_a_named_entry_is_separate_and_takes_no_documents(host):
    root, _ = host
    work = make_prefix(root, "Work")
    path = defaultentry.add_menu_entry("Work", work)
    text = path.read_text()
    assert path.name != defaultentry.MAIN and "Name=Affinity — Work" in text
    assert "MimeType" not in text and defaultentry.has_menu_entry("Work")
    assert defaultentry.remove_menu_entry("Work") and not path.exists()


def test_the_default_belongs_to_its_prefix_for_removal(host):
    root, _ = host
    work = make_prefix(root, "Work")
    defaultentry.apply(defaultentry.plan("Work", work))
    assert defaultentry.main_entry() in desktopentry.entries_for("Work")


def test_launch_uses_the_prefixs_wine_not_system_wine(tmp_path, monkeypatch):
    """active_wine says "<build> (link)" for a prefix that is not running; that
    label used as a directory sent Affinity to system Wine."""
    from affinity_manager import commands, probe
    prefix = make_prefix(tmp_path, "Work")
    started = {}
    monkeypatch.setattr(commands.subprocess, "Popen",
                        lambda argv, **kw: started.setdefault("argv", argv))
    monkeypatch.setattr(probe, "active_wine", lambda p: "ElementalWarrior-wine-11.19 (link)")
    commands.launch_affinity(prefix)
    assert started["argv"][0] == str(prefix / "ElementalWarrior-wine-11.19" / "bin" / "wine")


def test_launch_goes_through_the_launcher_that_loads_the_fixes(tmp_path, monkeypatch):
    """affinity-on-linux.exe loads the Affinity on Linux fixes; AffinityHook.exe
    would load AffinityPluginLoader instead, and Affinity.exe neither."""
    from affinity_manager import commands
    prefix = make_prefix(tmp_path, "Work")
    started = {}
    monkeypatch.setattr(commands.subprocess, "Popen",
                        lambda argv, **kw: started.setdefault("argv", argv))
    commands.launch_affinity(prefix)
    assert Path(started["argv"][-1]).name == "affinity-on-linux.exe"


def test_making_a_default_installs_the_document_types_and_reports_problems(
        host, monkeypatch, no_document_definitions):
    """A Default made before the document types were written would otherwise
    never get them -- and with them the thumbnails."""
    from affinity_manager import documenttypes
    calls = []
    monkeypatch.setattr(documenttypes, "install",
                        lambda: calls.append(1) or ["update-mime-database exited 1"])
    monkeypatch.setattr(defaultentry, "install_document_definitions", no_document_definitions)
    root, _ = host
    notes = defaultentry.apply(defaultentry.plan("Work", make_prefix(root, "Work")))
    assert calls == [1]
    assert "update-mime-database exited 1" in notes
    assert defaultentry.current() == "Work"


def test_xdg_mime_gets_a_config_directory_to_write_in(tmp_path, monkeypatch):
    """In a home with no ~/.config yet, xdg-mime fails to write mimeapps.list
    and still exits 0."""
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "config"))
    ran = []
    monkeypatch.setattr(defaultentry.subprocess, "run",
                        lambda argv, **k: ran.append(argv) or
                        type("R", (), {"returncode": 0})())
    assert defaultentry.xdg_mime_default("Affinity.desktop", "application/af") is None
    assert (tmp_path / "config").is_dir() and ran



def _foreign_handler(prefix: str) -> None:
    apps = desktopentry.applications_dir()
    apps.mkdir(parents=True, exist_ok=True)
    defaultentry.url_handler().write_text(
        f"[Desktop Entry]\nName=Affinity\nExec=env WINEPREFIX={prefix} wine x %u\n"
        "MimeType=x-scheme-handler/affinity;\n")


def _register(root: Path, *names: str) -> None:
    reg = registry.Registry()
    for name in names:
        reg.entries.append({"name": name, "path": str(root / name)})
    reg.save()


def _routes() -> dict:
    return json.loads((defaultentry.router_dir() / defaultentry.ROUTES).read_text())


def test_with_no_sign_in_handler_the_router_takes_the_link_and_the_default_stays(host):
    # iosephus, 2026-12-10: the menu entry came from the older installer, which
    # never registered affinity://, so signing in in a new prefix went nowhere.
    root, defaults = host
    work = make_prefix(root, "Work")
    _register(root, "Work")
    notes = defaultentry.claim_sign_in("Work", work, query=lambda mime: "")
    handler = defaultentry.url_handler().read_text()
    router = defaultentry.router_dir() / defaultentry.ROUTER
    assert str(router) in handler and handler.rstrip().endswith("X-AffinityManager-SignIn=router")
    assert "%u" in handler and "WINEPREFIX" not in handler
    assert (defaultentry.router_dir() / "liveness.py").is_file()
    assert defaults == {"x-scheme-handler/affinity": "affinity-url-handler.desktop"}
    assert not defaultentry.main_entry().exists() and defaultentry.current() is None
    route = _routes()["prefixes"][0]
    assert route["name"] == "Work" and route["sign_in"] and route["env"]["WINEPREFIX"] == str(work)
    assert any("Work" in n for n in notes)


def test_the_router_belongs_to_no_prefix(host):
    root, _ = host
    work = make_prefix(root, "Work")
    _register(root, "Work")
    defaultentry.claim_sign_in("Work", work, query=lambda mime: "")
    assert defaultentry.url_handler() not in desktopentry.entries_for("Work")
    assert desktopentry.is_ours(defaultentry.url_handler())


def test_a_working_handler_of_somebody_elses_is_left_alone(host):
    root, defaults = host
    work, other = make_prefix(root, "Work"), make_prefix(root, "Other")
    _foreign_handler(str(other))
    before = defaultentry.url_handler().read_text()
    assert defaultentry.claim_sign_in(
        "Work", work, query=lambda mime: "affinity-url-handler.desktop") == []
    assert defaultentry.url_handler().read_text() == before and defaults == {}


def test_a_handler_for_a_prefix_that_is_gone_is_replaced_and_kept_aside(host):
    root, defaults = host
    work = make_prefix(root, "Work")
    _foreign_handler(str(root / "moved-away"))
    defaultentry.claim_sign_in("Work", work, query=lambda mime: "affinity-url-handler.desktop")
    assert "X-AffinityManager-SignIn" in defaultentry.url_handler().read_text()
    kept = list(defaultentry.backup_dir().glob("affinity-url-handler.desktop.*"))
    assert len(kept) == 1 and "moved-away" in kept[0].read_text()
    assert defaults["x-scheme-handler/affinity"] == "affinity-url-handler.desktop"


def test_a_handler_whose_file_is_gone_counts_as_none(host):
    root, defaults = host
    work = make_prefix(root, "Work")
    defaultentry.claim_sign_in("Work", work, query=lambda mime: "deleted-long-ago.desktop")
    assert defaults["x-scheme-handler/affinity"] == "affinity-url-handler.desktop"


def test_the_handler_the_manager_wrote_for_the_default_alone_becomes_the_router(host):
    root, _ = host
    work, test = make_prefix(root, "Work"), make_prefix(root, "Test")
    _register(root, "Work", "Test")
    defaultentry.apply(defaultentry.plan("Work", work))
    # what Make Default wrote before there was a router
    defaultentry.url_handler().write_text(
        f"[Desktop Entry]\nExec=env WINEPREFIX={work} wine x %u\n"
        "X-AffinityManager-Default=Work\nX-AffinityManager-Prefix=Work\n")
    defaultentry.claim_sign_in("Test", test, query=lambda mime: "affinity-url-handler.desktop")
    assert "X-AffinityManager-SignIn" in defaultentry.url_handler().read_text()
    assert not list(defaultentry.backup_dir().glob("affinity-url-handler.desktop.*"))
    assert defaultentry.current() == "Work" and _routes()["default"] == str(work)


def test_when_the_router_is_there_its_routes_are_brought_up_to_date(host):
    root, defaults = host
    work = make_prefix(root, "Work")
    _register(root, "Work")
    defaultentry.claim_sign_in("Work", work, query=lambda mime: "")
    test = make_prefix(root, "Test")
    _register(root, "Test")
    defaults.clear()
    assert defaultentry.claim_sign_in(
        "Test", test, query=lambda mime: "affinity-url-handler.desktop") == []
    assert [r["name"] for r in _routes()["prefixes"]] == ["Work", "Test"] and defaults == {}


def test_when_xdg_mime_cannot_say_nothing_is_changed(host):
    root, defaults = host
    work = make_prefix(root, "Work")
    assert defaultentry.claim_sign_in("Work", work, query=lambda mime: None) == []
    assert not defaultentry.url_handler().exists() and defaults == {}


def test_a_wine_that_cannot_take_the_sign_in_does_not_claim_it(host):
    root, _ = host
    work = make_prefix(root, "Old", build="ElementalWarrior-wine-11.12")
    (work / "ElementalWarrior-wine-11.12" / "lib" / "wine" / "x86_64-windows" / "wintypes.dll").write_bytes(b"")
    assert defaultentry.claim_sign_in("Old", work, query=lambda mime: "") == []
    assert not defaultentry.url_handler().exists()


def test_make_default_installs_the_router_with_the_default_as_its_fallback(host):
    root, _ = host
    work, test = make_prefix(root, "Work"), make_prefix(root, "Test")
    _register(root, "Work", "Test")
    defaultentry.apply(defaultentry.plan("Work", work))
    assert "X-AffinityManager-SignIn" in defaultentry.url_handler().read_text()
    assert _routes()["default"] == str(work)
    notes = defaultentry.apply(defaultentry.plan("Test", test))
    assert _routes()["default"] == str(test)
    assert not any("moved" in n for n in notes)


def test_somebody_elses_working_handler_is_named(host):
    root, _ = host
    other = make_prefix(root, "Other")
    _foreign_handler(str(other))
    who = defaultentry.sign_in_elsewhere(query=lambda mime: "affinity-url-handler.desktop")
    assert who == f"the Affinity in {other}"


def test_nobody_is_named_when_the_manager_or_nobody_has_it(host):
    root, _ = host
    work = make_prefix(root, "Work")
    assert defaultentry.sign_in_elsewhere(query=lambda mime: "") is None
    assert defaultentry.sign_in_elsewhere(query=lambda mime: None) is None
    _foreign_handler(str(root / "gone"))
    assert defaultentry.sign_in_elsewhere(query=lambda mime: "affinity-url-handler.desktop") is None
    defaultentry.take_sign_in("Work", work)
    assert defaultentry.sign_in_elsewhere(query=lambda mime: "affinity-url-handler.desktop") is None


def test_taking_the_sign_in_from_somebody_else_keeps_theirs_aside(host):
    root, defaults = host
    work, other = make_prefix(root, "Work"), make_prefix(root, "Other")
    _foreign_handler(str(other))
    notes = defaultentry.take_sign_in("Work", work)
    assert "X-AffinityManager-SignIn" in defaultentry.url_handler().read_text()
    kept = list(defaultentry.backup_dir().glob("affinity-url-handler.desktop.*"))
    assert len(kept) == 1 and str(other) in kept[0].read_text()
    assert defaults["x-scheme-handler/affinity"] == "affinity-url-handler.desktop"
    assert any("moved" in n for n in notes)


def test_once_the_router_is_set_up_its_routes_follow_the_prefix_list(host):
    # A prefix added after the routes were written used to be refused as one
    # "the manager does not manage" until it was next launched from the manager.
    root, _ = host
    work = make_prefix(root, "Work")
    _register(root, "Work")
    defaultentry.claim_sign_in("Work", work, query=lambda mime: "")
    make_prefix(root, "Test")
    _register(root, "Test")
    assert [r["name"] for r in _routes()["prefixes"]] == ["Work", "Test"]
    reg = registry.Registry()
    reg.entries = [e for e in reg.entries if e["name"] != "Work"]
    reg.save()
    assert [r["name"] for r in _routes()["prefixes"]] == ["Test"]


def test_without_the_router_saving_the_prefix_list_writes_no_routes(host):
    make_prefix(host[0], "Work")
    _register(host[0], "Work")
    assert not (defaultentry.router_dir() / defaultentry.ROUTES).exists()


def test_a_default_the_registry_does_not_list_stays_in_the_routes(host):
    # An AppImage install that made itself the Default is not in the registry.
    root, _ = host
    solo = make_prefix(root, "Solo")
    defaultentry.apply(defaultentry.plan("Solo", solo))
    assert _routes()["default"] == str(solo)
    make_prefix(root, "Work")
    _register(root, "Work")
    routes = _routes()
    assert sorted(r["name"] for r in routes["prefixes"]) == ["Solo", "Work"]
    assert routes["default"] == str(solo)


def test_a_router_that_is_gone_is_put_back_while_its_entry_is_the_handler(host):
    # The entry outlives the router: the desktop ran python3 on a missing file
    # and the sign-in waited for nothing.
    root, _ = host
    work = make_prefix(root, "Work")
    _register(root, "Work")
    defaultentry.claim_sign_in("Work", work, query=lambda mime: "")
    router = defaultentry.router_dir() / defaultentry.ROUTER
    router.unlink()
    (defaultentry.router_dir() / "liveness.py").unlink()
    assert defaultentry.claim_sign_in(
        "Work", work, query=lambda mime: "affinity-url-handler.desktop") == []
    assert router.is_file() and (defaultentry.router_dir() / "liveness.py").is_file()
    router.write_text("an older router")
    assert defaultentry.keep_router()
    assert router.read_bytes() == Path(signinroute.__file__).read_bytes()


def test_keep_router_leaves_alone_a_handler_that_is_not_the_router(host):
    assert not defaultentry.keep_router()
    assert not (defaultentry.router_dir() / defaultentry.ROUTER).exists()


def test_the_entry_falls_back_to_a_notification_and_an_older_entry_is_rewritten(host):
    root, _ = host
    work = make_prefix(root, "Work")
    _register(root, "Work")
    defaultentry.claim_sign_in("Work", work, query=lambda mime: "")
    entry = defaultentry.url_handler()
    text = entry.read_text()
    assert "/bin/sh -c" in text and "notify-send" in text and text.rstrip().endswith("=router")
    router = str(defaultentry.router_dir() / defaultentry.ROUTER)
    # What the manager wrote before the fallback: python3 on the router alone.
    entry.write_text(text.replace(text.split("Exec=")[1].split("\n")[0],
                                  f"/usr/bin/python3 -I {router} %u"))
    assert defaultentry.keep_router()
    assert entry.read_text() == text


def test_without_xdg_mime_the_default_is_written_to_mimeapps_list(tmp_path, monkeypatch):
    """R3: xdg-utils is not on every system; the old installer wrote
    mimeapps.list itself. Other sections and lines are kept."""
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "config"))
    monkeypatch.setattr(defaultentry.shutil, "which", lambda _name: None)
    monkeypatch.setattr(defaultentry.subprocess, "run",
                        lambda *a, **k: pytest.fail("xdg-mime is not there to run"))
    mimeapps = tmp_path / "config" / "mimeapps.list"
    mimeapps.parent.mkdir()
    mimeapps.write_text("[Added Associations]\ntext/plain=kate.desktop;\n\n"
                        "[Default Applications]\nx-scheme-handler/affinity=old.desktop;\n"
                        "text/html=firefox.desktop;\n")
    assert defaultentry.mimeapps_default("x-scheme-handler/affinity") == "old.desktop"
    assert defaultentry.xdg_mime_default("aolm-signin.desktop", "x-scheme-handler/affinity") is None
    assert defaultentry.xdg_mime_default("Affinity.desktop", "application/af") is None
    text = mimeapps.read_text()
    assert "x-scheme-handler/affinity=aolm-signin.desktop;" in text and "old.desktop" not in text
    assert "text/plain=kate.desktop;" in text and "text/html=firefox.desktop;" in text
    assert defaultentry.mimeapps_default("application/af") == "Affinity.desktop"
    assert defaultentry.mimeapps_default("image/png") == ""


def test_without_xdg_mime_a_new_mimeapps_list_is_made(tmp_path, monkeypatch):
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "config"))
    monkeypatch.setattr(defaultentry.shutil, "which", lambda _name: None)
    assert defaultentry.xdg_mime_default("Affinity.desktop", "application/af") is None
    assert (tmp_path / "config" / "mimeapps.list").read_text() == \
        "[Default Applications]\napplication/af=Affinity.desktop;\n"


def test_wines_own_protocol_entry_is_not_a_working_handler(host):
    """R7: winemenubuilder's wine-protocol-affinity.desktop runs `wine start`,
    which crashes on the long sign-in link. A plain launch of an adopted
    prefix takes the link from it, and it is kept aside."""
    root, defaults = host
    work, other = make_prefix(root, "Work"), make_prefix(root, "Other")
    _register(root, "Work")
    wine_entry = desktopentry.applications_dir() / defaultentry.WINE_PROTOCOL_ENTRY
    wine_entry.parent.mkdir(parents=True, exist_ok=True)
    wine_entry.write_text(f"[Desktop Entry]\nName=Affinity\nExec=env WINEPREFIX={other} wine start "
                          "/ProgIDOpen affinity %u\nMimeType=x-scheme-handler/affinity;\n")
    assert defaultentry.sign_in_elsewhere(query=lambda mime: defaultentry.WINE_PROTOCOL_ENTRY) is None
    defaultentry.claim_sign_in("Work", work, query=lambda mime: defaultentry.WINE_PROTOCOL_ENTRY)
    assert defaults == {"x-scheme-handler/affinity": "affinity-url-handler.desktop"}
    assert not wine_entry.exists()
    assert len(list(defaultentry.backup_dir().glob("wine-protocol-affinity.desktop.*"))) == 1


def test_the_default_is_on_the_desktop_and_follows_make_default(host, tmp_path):
    """R6: as the old installer did, when ~/Desktop exists."""
    root, _ = host
    desk = desktopentry.desktop_copy()
    work, test = make_prefix(root, "Work"), make_prefix(root, "Test")
    defaultentry.apply(defaultentry.plan("Work", work))
    assert not desk.parent.exists() and not desk.exists()       # no Desktop folder, no icon
    desk.parent.mkdir(parents=True)
    desk.write_text("[Desktop Entry]\nName=Affinity\nExec=wine Affinity.exe\n")   # the old installer's
    notes = defaultentry.apply(defaultentry.plan("Work", work))
    assert f"WINEPREFIX={work}" in desk.read_text() and desk.stat().st_mode & 0o111
    assert any("was not the manager's" in n for n in notes)
    defaultentry.apply(defaultentry.plan("Test", test))
    assert f"WINEPREFIX={test}" in desk.read_text()             # Make Default moves it
    desk.unlink()
    defaultentry.apply(defaultentry.plan("Work", work))
    assert not desk.exists()                                    # deleted by him: stays deleted
    defaultentry.apply(defaultentry.plan("Test", test))      # not on the Desktop now
    desk.write_text(defaultentry.main_entry().read_text())
    assert desk in desktopentry.entries_for("Test")             # Delete takes it with the prefix
