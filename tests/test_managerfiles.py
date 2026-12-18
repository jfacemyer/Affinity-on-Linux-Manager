"""Manager Files lists everything kept outside the prefixes, says why what
must stay stays, and removes only what is ticked, each from its own folder."""
import os
import types

import pytest
from test_clean_shared import SHA, _catalog, world  # noqa: F401 -- the fixture

from affinity_manager import maintenance, managerfiles


def by_title(entries):
    return {e.title: e for e in entries if e.group != managerfiles.DOWNLOADS}


@pytest.fixture
def more(world, tmp_path):                       # noqa: F811
    base, prefixes = world
    cache = tmp_path / "cache"
    (cache / "winetricks" / "dotnet48").mkdir(parents=True)
    (cache / "winetricks" / "dotnet48" / "ndp48.exe").write_text("x" * 50)
    (cache / "AffinityOnLinux" / "webview2").mkdir()
    (cache / "AffinityOnLinux" / "webview2" / "setup.exe").write_text("x")
    (cache / "AffinityOnLinux" / "manager" / "main" / "abc").mkdir(parents=True)
    downloads = cache / "AffinityOnLinux" / "downloads"
    (downloads / f"{'12' * 8}-live.tar.xz.partial-{os.getpid()}").write_text("half")
    (downloads / f"{'34' * 8}-dead.tar.xz.partial-99999999").write_text("half")
    return base, prefixes


def test_everything_is_listed_with_why_it_stays(more):
    base, prefixes = more
    names = {str(prefixes[0]): "My prefix"}
    got = by_title(managerfiles.inventory(prefixes, _catalog(), base, names))
    used = got["AoL-Manager-Wine-11.22-r3"]
    assert not used.removable and "My prefix" in used.status and "recommended" in used.status
    assert got["AoL-Manager-Wine-11.21-r6"].kind == "store-wine" and "no longer offered" in got["AoL-Manager-Wine-11.21-r6"].status
    assert not got["loader 1.0.2"].removable                   # the current pin
    assert got["loader 1.0.1"].kind == "store-piece"
    assert got["AoL-Manager-Wine-11.22-r3"].group == managerfiles.WINE
    downloads = [e for e in managerfiles.inventory(prefixes, _catalog(), base) if e.group == managerfiles.DOWNLOADS]
    titles = {e.title: e for e in downloads}
    assert titles["AoL-Manager-Wine-11.22-r3"].status == "Already unpacked in the store"   # named by what it is
    assert not titles["live.tar.xz"].removable and titles["live.tar.xz"].status == "Downloading now"
    assert titles["dead.tar.xz"].removable
    assert got["Affinity 3.3.1.4940"].kind == "kept-installer"
    assert got["winetricks: dotnet48"].kind == "winetricks-cache"
    assert got["webview2 (earlier installer)"].kind == "old-cache"
    assert not got["Manager copies"].removable
    groups = [e.group for e in managerfiles.inventory(prefixes, _catalog(), base)]
    assert groups == sorted(groups, key=managerfiles.GROUPS.index)


def test_removal_takes_the_ticked_caches_and_refuses_what_is_in_use(more, tmp_path):
    base, prefixes = more
    got = by_title(managerfiles.inventory(prefixes, _catalog(), base))
    loads = {e.title: e for e in managerfiles.inventory(prefixes, _catalog(), base)
             if e.group == managerfiles.DOWNLOADS}
    chosen = [got["winetricks: dotnet48"], got["webview2 (earlier installer)"], loads["dead.tar.xz"]]
    freed, problems = maintenance.clean_shared([managerfiles.as_item(e) for e in chosen],
                                               prefixes, _catalog(), base)
    assert problems == [] and freed > 0
    assert not (tmp_path / "cache" / "winetricks" / "dotnet48").exists()
    assert not (tmp_path / "cache" / "AffinityOnLinux" / "webview2").exists()
    live = loads["live.tar.xz"]
    with pytest.raises(ValueError):
        managerfiles.as_item(live)                             # never offered
    _, problems = maintenance.clean_shared(
        [maintenance.Item(live.path, "download", 1, "")], prefixes, _catalog(), base)
    assert problems and live.path.exists()                     # and refused if forged
    _, problems = maintenance.clean_shared(
        [maintenance.Item(got["AoL-Manager-Wine-11.22-r3"].path, "store-wine", 1, "")], prefixes, _catalog(), base)
    assert problems and got["AoL-Manager-Wine-11.22-r3"].path.exists()


def test_caches_are_removed_only_from_their_own_folders(more, tmp_path):
    base, prefixes = more
    elsewhere = tmp_path / "elsewhere" / "webview2"
    elsewhere.mkdir(parents=True)
    _, problems = maintenance.clean_shared(
        [maintenance.Item(elsewhere, "old-cache", 1, ""),
         maintenance.Item(elsewhere, "winetricks-cache", 1, "")], prefixes, _catalog(), base)
    assert len(problems) == 2 and elsewhere.exists()


def test_every_row_says_when(more):
    base, prefixes = more
    entries = managerfiles.inventory(prefixes, _catalog(), base)
    for e in entries:
        if e.title == "Manager copies":
            continue
        assert e.when, e.title
    live = next(e for e in entries if e.title == "live.tar.xz")
    assert live.live and live.when.startswith("Downloading now: 0 MB")
    assert next(e for e in entries if e.title == "dead.tar.xz").when.startswith("Stopped ")


def test_dates_read_the_way_people_say_them():
    import time
    now = time.mktime((2026, 12, 11, 11, 40, 0, 0, 0, -1))
    at = lambda *t: time.mktime((*t, 0, 0, -1))
    assert managerfiles.stamp(at(2026, 12, 11, 11, 26, 0), now) == "today 11:26"
    assert managerfiles.stamp(at(2026, 12, 10, 18, 2, 0), now) == "yesterday 18:02"
    assert managerfiles.stamp(at(2026, 12, 7, 14, 30, 0), now) == "Dec 7, 14:30"
    assert managerfiles.stamp(at(2025, 11, 2, 9, 0, 0), now) == "Nov 2, 2025"


def test_the_affinity_installer_downloading_or_waiting_for_its_step_is_not_a_leftover(more, monkeypatch):
    # 2026-12-11: during an install, the background download of Affinity's
    # installer read "An Affinity download that never finished", and Tick the
    # spare ones offered it for removal.
    from affinity_manager.setup import affinity_setup
    base, prefixes = more
    current = affinity_setup.current_download()
    current.parent.mkdir(parents=True, exist_ok=True)
    part = current.with_name(current.name + ".part")
    with open(part, "wb") as writing:
        writing.write(b"x" * (3 << 20))
        writing.flush()
        got = [e for e in managerfiles.inventory(prefixes, _catalog(), base) if e.path == part]
        assert len(got) == 1 and got[0].live and not got[0].removable
        assert got[0].when == "Downloading now: 3 MB so far"
    got = [e for e in managerfiles.inventory(prefixes, _catalog(), base) if e.path == part]
    assert got[0].removable and got[0].status == "An Affinity download that never finished"
    part.replace(current)
    monkeypatch.setitem(affinity_setup._prefetched, str(current), True)
    got = [e for e in managerfiles.inventory(prefixes, _catalog(), base) if e.path == current]
    assert not got[0].removable and "the running install uses it" == got[0].kept_because
    monkeypatch.delitem(affinity_setup._prefetched, str(current))
    got = [e for e in managerfiles.inventory(prefixes, _catalog(), base) if e.path == current]
    assert got[0].removable and got[0].status.startswith("Downloaded by an install that did not")


def test_an_installer_the_setup_is_running_from_is_neither_offered_nor_removed(more, monkeypatch):
    # Code review 2026-12-11: the step took the prefetched file (dropping its
    # mark) and the row read "did not get to its Affinity step": spare, and
    # removable while Serif's setup ran from it.
    from affinity_manager.setup import affinity_setup
    base, prefixes = more
    current = affinity_setup.current_download()
    current.parent.mkdir(parents=True, exist_ok=True)
    current.write_bytes(b"x" * 1024)
    kept = affinity_setup.kept_dir() / "Affinity-x64-3.3.3.5004.exe"
    kept.write_bytes(b"y" * 1024)
    for path in (current, kept):
        with affinity_setup._using(path):
            row = next(e for e in managerfiles.inventory(prefixes, _catalog(), base)
                       if e.path == path)
            assert not row.removable and row.kept_because == "the running install uses it"
            kind = "download" if path == current else "kept-installer"
            _, problems = maintenance.clean_shared([maintenance.Item(path, kind, 1, "")],
                                                   prefixes, _catalog(), base)
            assert problems and path.exists()
        row = next(e for e in managerfiles.inventory(prefixes, _catalog(), base) if e.path == path)
        assert row.removable


def test_the_affinity_step_marks_its_installer_until_it_is_done(monkeypatch, tmp_path):
    from affinity_manager.setup import affinity_setup
    seen = []
    installer = tmp_path / "Affinity-x64.exe"
    installer.write_bytes(b"x")
    monkeypatch.setattr(affinity_setup, "choose_installer", lambda ctx: (installer, False))
    monkeypatch.setattr(affinity_setup.winerun, "wine_program",
                        lambda *a, **k: seen.append(affinity_setup.in_use(installer)))
    monkeypatch.setattr(affinity_setup.probe, "has_affinity", lambda prefix: True)
    monkeypatch.setattr(affinity_setup.probe, "affinity_version", lambda prefix: "3.3.3.5004")
    ctx = types.SimpleNamespace(prefix=tmp_path, log=lambda *a: None, note=lambda *a: None,
                                options={})
    affinity_setup.install(ctx)
    assert seen == [True] and not affinity_setup.in_use(installer)


def test_winetricks_cache_follows_w_cache_then_winetricks_dir(tmp_path, monkeypatch):
    """R7: the old installer honored both; winetricks itself reads W_CACHE,
    which every Wine run of the manager's now names."""
    from affinity_manager.setup import winerun
    monkeypatch.setenv("XDG_CACHE_HOME", str(tmp_path / "xdg"))
    monkeypatch.delenv("W_CACHE", raising=False)
    monkeypatch.delenv("WINETRICKS_DIR", raising=False)
    assert managerfiles.winetricks_cache() == tmp_path / "xdg" / "winetricks"
    monkeypatch.setenv("WINETRICKS_DIR", str(tmp_path / "tricks"))
    assert managerfiles.winetricks_cache() == tmp_path / "tricks" / "cache"
    monkeypatch.setenv("W_CACHE", str(tmp_path / "wc"))
    assert managerfiles.winetricks_cache() == tmp_path / "wc"
    assert winerun.env(tmp_path / "p", tmp_path / "wine")["W_CACHE"] == str(tmp_path / "wc")


def test_wines_update_window_is_hidden_in_every_setup_run(tmp_path):
    """R28: our builds honor WINEBOOT_HIDE_DIALOG (patch 0148)."""
    from affinity_manager.setup import checks, winerun
    assert winerun.env(tmp_path / "p", tmp_path / "wine")["WINEBOOT_HIDE_DIALOG"] == "1"
    assert checks.wine_env(tmp_path / "p")["WINEBOOT_HIDE_DIALOG"] == "1"
