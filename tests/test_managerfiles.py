"""Manager Files lists everything kept outside the prefixes, says why what
must stay stays, and removes only what is ticked, each from its own folder."""
import os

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
    used = got["Wine 11.22-r3"]
    assert not used.removable and "My prefix" in used.status and "recommended" in used.status
    assert got["Wine 11.21-r6"].kind == "store-wine" and "no longer offered" in got["Wine 11.21-r6"].status
    assert not got["loader 1.0.2"].removable                   # the current pin
    assert got["loader 1.0.1"].kind == "store-piece"
    assert got["Wine 11.22-r3"].group == managerfiles.WINE
    downloads = [e for e in managerfiles.inventory(prefixes, _catalog(), base) if e.group == managerfiles.DOWNLOADS]
    titles = {e.title: e for e in downloads}
    assert titles["Wine 11.22-r3"].status == "Already unpacked in the store"   # named by what it is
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
        [maintenance.Item(got["Wine 11.22-r3"].path, "store-wine", 1, "")], prefixes, _catalog(), base)
    assert problems and got["Wine 11.22-r3"].path.exists()


def test_caches_are_removed_only_from_their_own_folders(more, tmp_path):
    base, prefixes = more
    elsewhere = tmp_path / "elsewhere" / "webview2"
    elsewhere.mkdir(parents=True)
    _, problems = maintenance.clean_shared(
        [maintenance.Item(elsewhere, "old-cache", 1, ""),
         maintenance.Item(elsewhere, "winetricks-cache", 1, "")], prefixes, _catalog(), base)
    assert len(problems) == 2 and elsewhere.exists()
