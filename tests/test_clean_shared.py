"""Clean offers what the store, the download cache and the kept installers
hold that nothing needs, and removes each only from its own folder."""
import json
from pathlib import Path

import pytest

from affinity_manager import maintenance
from affinity_manager.maintenance import Item
from affinity_manager.setup import store
from affinity_manager.setup.catalog import Artifact, Catalog, WineBuild

SHA = "ab" * 32


def _catalog():
    wine = WineBuild(kind="wine", id="11.22-r3", version="11.22", url="https://x", sha256=SHA,
                     size=1, revision=3, recommended=True)
    loader = Artifact(kind="loader", id="1.0.2", version="1.0.2", url="https://x", sha256=SHA, size=1)
    return Catalog(wine=(wine,), pieces={"loader": loader})


def _unpacked(folder: Path, sha=SHA):
    (folder / "bin").mkdir(parents=True)
    (folder / "bin" / "wine").write_text("x" * 100)
    (folder / store.MARKER).write_text(json.dumps({"sha256": sha}))
    store._set_writable(folder, False)


@pytest.fixture
def world(tmp_path, monkeypatch):
    monkeypatch.setenv("XDG_CACHE_HOME", str(tmp_path / "cache"))
    monkeypatch.setattr(maintenance, "_running_from", lambda folder, proc_root="/proc": False)
    base = tmp_path / "base"
    wine = base / "Store" / "wine"
    _unpacked(wine / "11.22-r3")
    _unpacked(wine / "11.21-r6", sha="cd" * 32)
    used = base / "used"
    used.mkdir(parents=True)
    (used / "Affinity-on-Linux-Wine").symlink_to(wine / "11.22-r3")
    loader = base / "Store" / "loader"
    for v in ("1.0.1", "1.0.2"):
        (loader / v).mkdir(parents=True)
    (loader / "1.0.3.partial-99999999").mkdir()
    cache = tmp_path / "cache" / "AffinityOnLinux"
    (cache / "downloads").mkdir(parents=True)
    (cache / "downloads" / f"{SHA[:16]}-wine.tar.xz").write_text("archive")
    (cache / "downloads" / f"{'ef' * 8}-other.tar.xz").write_text("not unpacked")
    (cache / "installers").mkdir()
    (cache / "installers" / "Affinity-x64-3.3.1.4940.exe").write_text("exe")
    yield base, [used]
    for d in (wine / "11.22-r3", wine / "11.21-r6"):
        if d.exists():
            store._set_writable(d, True)


def test_what_is_offered(world):
    base, prefixes = world
    items = {(i.kind, i.path.name) for i in maintenance.shared_cleanable(prefixes, _catalog(), base)}
    assert ("store-wine", "11.21-r6") in items
    assert ("store-wine", "11.22-r3") not in items          # a prefix links to it
    assert ("store-piece", "1.0.1") in items                # superseded
    assert ("store-piece", "1.0.2") not in items            # the current pin
    assert ("store-temp", "1.0.3.partial-99999999") in items
    assert ("download", f"{SHA[:16]}-wine.tar.xz") in items
    assert not any(name.startswith("efef") for _, name in items)   # never unpacked: not offered
    assert ("kept-installer", "Affinity-x64-3.3.1.4940.exe") in items


def test_a_running_build_is_not_offered(world, monkeypatch):
    base, prefixes = world
    monkeypatch.setattr(maintenance, "_running_from", lambda folder, proc_root="/proc": True)
    kinds = {i.kind for i in maintenance.shared_cleanable(prefixes, _catalog(), base)}
    assert "store-wine" not in kinds


def test_removal_frees_the_read_only_build(world):
    base, prefixes = world
    items = maintenance.shared_cleanable(prefixes, _catalog(), base)
    freed, problems = maintenance.clean_shared(items, prefixes, _catalog(), base)
    assert problems == []
    assert freed > 0
    assert not (base / "Store" / "wine" / "11.21-r6").exists()
    assert (base / "Store" / "wine" / "11.22-r3").exists()
    assert (base / "Store" / "loader" / "1.0.2").exists()


def test_a_build_linked_since_the_scan_is_kept(world, tmp_path):
    base, prefixes = world
    late = tmp_path / "late"
    late.mkdir()
    (late / "ElementalWarriorWine").symlink_to(base / "Store" / "wine" / "11.21-r6")
    item = Item(base / "Store" / "wine" / "11.21-r6", "store-wine", 1, "")
    freed, problems = maintenance.clean_shared([item], [*prefixes, late], _catalog(), base)
    assert freed == 0 and problems
    assert (base / "Store" / "wine" / "11.21-r6").exists()


def test_forged_paths_are_refused(world, tmp_path):
    base, prefixes = world
    victim = tmp_path / "victim"
    victim.mkdir()
    (victim / "file").write_text("keep me")
    forged = [Item(victim, "store-wine", 1, ""), Item(victim, "store-piece", 1, ""),
              Item(victim / "file", "download", 1, ""), Item(victim / "file", "kept-installer", 1, ""),
              Item(base / "Store" / "loader" / "1.0.2", "store-piece", 1, ""),
              Item(base / "Store" / "loader" / "1.0.1", "store-temp", 1, "")]
    freed, problems = maintenance.clean_shared(forged, prefixes, _catalog(), base)
    assert freed == 0 and len(problems) == len(forged)
    assert (victim / "file").read_text() == "keep me"
    assert (base / "Store" / "loader" / "1.0.2").exists()
    assert (base / "Store" / "loader" / "1.0.1").exists()


def test_a_piece_inside_the_loader_keeps_the_loaders_folder_and_retires_its_own(world):
    """Since loader 1.2.0 the launcher unpacks in the loader's folder: that
    folder stays pinned, and the launcher's own folder from before is spoil."""
    base, prefixes = world
    loader = Artifact(kind="loader", id="1.0.2", version="1.0.2", url="https://x", sha256=SHA, size=1)
    launcher = Artifact(kind="launcher", id="1.0.2", version="1.0.2", url="https://x", sha256=SHA,
                        size=1, within="loader")
    cat = Catalog(wine=_catalog().wine, pieces={"loader": loader, "launcher": launcher})
    (base / "Store" / "launcher" / "cbc4728d").mkdir(parents=True)
    items = {(i.kind, i.path.parent.name, i.path.name)
             for i in maintenance.shared_cleanable(prefixes, cat, base)}
    assert ("store-piece", "launcher", "cbc4728d") in items
    assert ("store-piece", "loader", "1.0.2") not in items
