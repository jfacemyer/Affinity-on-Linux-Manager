"""The catalog of pinned downloads and the shared store they unpack into.

No network: downloads are served from local files by a fake fetch.
"""
import hashlib
import io
import json
import os
import stat
import tarfile
from pathlib import Path

import pytest

from affinity_manager.setup import catalog, store


def sha(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def make_tar(members: dict[str, bytes | None], links: dict[str, str] | None = None) -> bytes:
    """A .tar.xz in memory: name -> bytes (None for a folder); links are symlinks."""
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w:xz") as tar:
        for name, data in members.items():
            info = tarfile.TarInfo(name)
            if data is None:
                info.type = tarfile.DIRTYPE
                info.mode = 0o755
                tar.addfile(info)
            else:
                info.size = len(data)
                info.mode = 0o755 if name.endswith("/wine") else 0o644
                tar.addfile(info, io.BytesIO(data))
        for name, target in (links or {}).items():
            info = tarfile.TarInfo(name)
            info.type = tarfile.SYMTYPE
            info.linkname = target
            tar.addfile(info)
    return buf.getvalue()


def artifact(kind, ident, data: bytes, top="", files=None, name="x.tar.xz", cls=catalog.Artifact, **extra):
    return cls(kind=kind, id=ident, version=ident, url=f"https://example.org/{name}",
               sha256=sha(data), size=len(data), top=top, files=files or {}, **extra)


@pytest.fixture
def env(tmp_path, monkeypatch):
    monkeypatch.setenv("XDG_CACHE_HOME", str(tmp_path / "cache"))
    served: dict[str, bytes] = {}
    calls: list[str] = []

    def fetch(url, dest, progress, total):
        calls.append(url)
        Path(dest).write_bytes(served[url])

    yield type("Env", (), {"base": tmp_path / "base", "served": served, "fetch": staticmethod(fetch),
                           "calls": calls, "tmp": tmp_path})


# ── the catalog ──────────────────────────────────────────────────────────────

def test_the_shipped_catalog_is_valid():
    cat = catalog.load()
    assert cat.recommended_wine().id
    for kind in ("vkd3d-proton", "loader", "launcher", "winmetadata", "winetricks"):
        assert cat[kind].sha256


def good_catalog():
    one = {"id": "11.22-r3", "version": "11.22", "revision": 3, "recommended": True,
           "url": "https://e.org/w.tar.xz", "sha256": "a" * 64, "size": 1}
    return {"schema": 1, "wine": [one, dict(one, id="11.22-r2", revision=2, recommended=False)],
            "pieces": {}}


@pytest.mark.parametrize("breakage, message", [
    (lambda d: d["wine"][0].update(sha256="xyz"), "64 hex"),
    (lambda d: d["wine"][0].update(url="http://e.org/w"), "https"),
    (lambda d: d["wine"][1].update(recommended=True), "exactly one"),
    (lambda d: d["wine"][1].update(id="11.22-r3"), "duplicate"),
    (lambda d: d.update(schema=2), "schema"),
    (lambda d: d["wine"][0].update(files={"../evil": "a" * 64}), "relative"),
])
def test_a_malformed_catalog_is_refused(breakage, message):
    data = good_catalog()
    breakage(data)
    with pytest.raises(catalog.CatalogError, match=message):
        catalog.parse(data)


def test_newer_revision_and_identify():
    data = good_catalog()
    data["wine"][1]["fingerprint"] = {"lib/x": "b" * 64}
    cat = catalog.parse(data)
    r2 = cat.wine_by_id("11.22-r2")
    assert cat.newer_revision(r2).id == "11.22-r3"
    assert cat.newer_revision(cat.wine_by_id("11.22-r3")) is None
    assert cat.identify_wine(lambda p: "b" * 64).id == "11.22-r2"
    assert cat.identify_wine(lambda p: None) is None


def test_a_release_candidate_is_never_an_update_for_another_version():
    """Wine 12.0-rc1 is offered by choice only: no 11.22 prefix is moved to it
    as a newer revision, and it is not the recommended build."""
    data = good_catalog()
    data["wine"].append(dict(data["wine"][0], id="12.0-rc1-r2", version="12.0-rc1",
                             revision=2, recommended=False))
    cat = catalog.parse(data)
    assert cat.newer_revision(cat.wine_by_id("11.22-r3")) is None
    assert cat.newer_revision(cat.wine_by_id("11.22-r2")).id == "11.22-r3"
    assert cat.recommended_wine().id == "11.22-r3"
    shipped = catalog.load().wine_by_id("12.0-rc1-r2")
    assert shipped is not None and not shipped.recommended


def trial_build(**extra):
    build = {"id": "11.22-r4", "version": "11.22", "revision": 4,
             "url": "file:///home/someone/w.tar.xz", "sha256": "c" * 64, "size": 1}
    build.update(extra)
    return {"schema": 1, "wine": [build]}


def test_a_test_catalog_adds_a_build_before_it_is_published():
    cat = catalog.with_test_builds(catalog.parse(good_catalog()), trial_build())
    r3, r4 = cat.wine_by_id("11.22-r3"), cat.wine_by_id("11.22-r4")
    assert r3 is not None and r4 is not None
    assert cat.newer_revision(r3) == r4 and r4.url.startswith("file:///")
    assert cat.recommended_wine().id == "11.22-r3"


def test_a_build_under_test_is_never_the_recommended_one():
    data = good_catalog()
    data["wine"][1]["testing"] = True
    r2 = catalog.parse(data).wine_by_id("11.22-r2")
    assert r2 is not None and r2.testing
    data["wine"][0]["testing"] = True
    with pytest.raises(catalog.CatalogError, match="under test is never the recommended"):
        catalog.parse(data)


def test_every_build_from_a_test_catalog_is_under_test():
    cat = catalog.with_test_builds(catalog.parse(good_catalog()), trial_build())
    assert [w.testing for w in cat.wine] == [False, False, True]


@pytest.mark.parametrize("test, message", [
    (trial_build(recommended=True), "never the recommended"),
    ({"schema": 1, "wine": trial_build()["wine"] * 2}, "twice in the test catalog"),
    (trial_build(url="http://e.org/w"), "https or file"),
    (trial_build(url="file:w.tar.xz"), "https or file"),
    (dict(trial_build(), pieces={}), "only add Wine builds"),
    (dict(trial_build(), schema=2), "schema"),
])
def test_a_test_catalog_cannot_change_what_ships(test, message):
    with pytest.raises(catalog.CatalogError, match=message):
        catalog.with_test_builds(catalog.parse(good_catalog()), test)


def test_a_test_build_released_since_is_skipped_and_the_rest_still_loads():
    """O12: the day a tested build is published under the same id, the test
    catalog kept failing as a whole."""
    test = trial_build(id="11.22-r3")
    test["wine"].append(dict(test["wine"][0], id="11.22-r9", revision=9))
    cat = catalog.with_test_builds(catalog.parse(good_catalog()), test)
    r3 = cat.wine_by_id("11.22-r3")
    assert r3 is not None and r3.url.startswith("https://") and not r3.testing
    assert cat.wine_by_id("11.22-r9") is not None
    assert [w.id for w in cat.wine].count("11.22-r3") == 1


def test_the_shipped_catalog_never_names_a_local_file():
    data = good_catalog()
    data["wine"][1]["url"] = "file:///home/someone/w.tar.xz"
    with pytest.raises(catalog.CatalogError, match="must be https"):
        catalog.parse(data)


def test_load_adds_the_test_catalog_only_when_asked(tmp_path):
    test = tmp_path / "test.json"
    test.write_text(json.dumps(trial_build(id="99.0-r1", version="99.0")), encoding="utf-8")
    assert catalog.load(environ={}).wine_by_id("99.0-r1") is None
    with_test = catalog.load(environ={catalog.TEST_CATALOG: str(test)})
    assert with_test.wine_by_id("99.0-r1") is not None
    assert len(with_test.wine) == len(catalog.load(environ={}).wine) + 1
    test.write_text("{", encoding="utf-8")
    with pytest.raises(catalog.CatalogError, match=catalog.TEST_CATALOG):
        catalog.load(environ={catalog.TEST_CATALOG: str(test)})


def test_a_test_build_downloads_from_a_local_file(env, tmp_path, monkeypatch):
    import urllib.request

    def local_only(request, timeout=None):
        url = request.full_url if isinstance(request, urllib.request.Request) else request
        assert url.startswith("file:///"), url
        return urllib.request.build_opener().open(request, timeout=timeout)
    monkeypatch.setattr(urllib.request, "urlopen", local_only)
    data = wine_tar()
    local = tmp_path / "w.tar.xz"
    local.write_bytes(data)
    cat = catalog.with_test_builds(catalog.parse(good_catalog()), trial_build(
        url=local.as_uri(), sha256=sha(data), size=len(data)))
    build = cat.wine_by_id("11.22-r4")
    assert build is not None
    got = store.download(build)                     # the real fetch, no network
    assert got.read_bytes() == data and got.parent == store.cache_dir()


# ── downloading ──────────────────────────────────────────────────────────────

def test_a_download_is_verified_and_cached(env):
    data = b"payload"
    art = artifact("winetricks", "1", data, name="winetricks")
    env.served[art.url] = data
    first = store.download(art, fetch=env.fetch)
    second = store.download(art, fetch=env.fetch)
    assert first == second and first.read_bytes() == data
    assert len(env.calls) == 1


def test_a_tampered_download_is_refused_and_deleted(env):
    art = artifact("winetricks", "1", b"what was tested", name="winetricks")
    env.served[art.url] = b"something else!"           # the same length (R83)
    with pytest.raises(store.StoreError, match="not the file that was tested"):
        store.download(art, fetch=env.fetch)
    assert not any(store.cache_dir().iterdir())


# ── unpacking ────────────────────────────────────────────────────────────────

def wine_tar():
    return make_tar({"w-11.22/": None, "w-11.22/bin/": None, "w-11.22/bin/wine": b"#!wine",
                     "w-11.22/lib/x": b"lib"}, links={"w-11.22/bin/wine64": "wine"})


def test_unpack_strips_the_top_folder_and_is_read_only(env):
    data = wine_tar()
    art = artifact("wine", "11.22-r3", data, top="w-11.22", files={"lib/x": sha(b"lib")})
    env.served[art.url] = data
    dest = store.unpack(art, fetch=env.fetch, base=env.base)
    assert dest == env.base / "Store" / "wine" / "11.22-r3"
    assert (dest / "bin" / "wine").read_bytes() == b"#!wine"
    assert os.access(dest / "bin" / "wine", os.X_OK)
    assert (dest / "bin" / "wine64").is_symlink()
    assert not (dest / "lib" / "x").stat().st_mode & stat.S_IWUSR
    assert not dest.stat().st_mode & stat.S_IWUSR
    assert store.is_present(art, env.base)
    store.unpack(art, fetch=env.fetch, base=env.base)          # already there: no work
    assert len(env.calls) == 1


def test_an_archive_missing_an_expected_file_leaves_nothing(env):
    data = wine_tar()
    art = artifact("wine", "11.22-r3", data, top="w-11.22", files={"lib/y": "c" * 64})
    env.served[art.url] = data
    with pytest.raises(store.StoreError, match="without the expected lib/y"):
        store.unpack(art, fetch=env.fetch, base=env.base)
    assert not any((env.base / "Store" / "wine").iterdir())


@pytest.mark.parametrize("members, links, message", [
    ({"w/../evil": b"x"}, None, "unsafe path"),
    ({"/etc/evil": b"x"}, None, "unsafe path"),
    ({"other/file": b"x"}, None, "outside its folder"),
    ({"w/": None}, {"w/out": "../../../etc/passwd"}, "leading outside"),
    ({"w/": None}, {"w/abs": "/etc/passwd"}, "leading outside"),
])
def test_unsafe_archives_are_refused(env, members, links, message):
    data = make_tar(members, links)
    art = artifact("wine", "bad", data, top="w")
    env.served[art.url] = data
    with pytest.raises(store.StoreError, match=message):
        store.unpack(art, fetch=env.fetch, base=env.base)
    assert not (env.tmp / "etc").exists()
    assert not any((env.base / "Store" / "wine").iterdir())


def test_a_single_file_is_stored_as_itself(env):
    data = b"#!/bin/sh\n"
    art = artifact("winetricks", "1", data, name="winetricks", files={"winetricks": sha(data)})
    env.served[art.url] = data
    dest = store.unpack(art, fetch=env.fetch, base=env.base)
    assert (dest / "winetricks").read_bytes() == data


def test_a_leftover_partial_folder_is_replaced(env):
    data = wine_tar()
    art = artifact("wine", "11.22-r3", data, top="w-11.22")
    env.served[art.url] = data
    stale = env.base / "Store" / "wine" / "11.22-r3"
    stale.mkdir(parents=True)
    (stale / "half").write_text("from a crash")
    dest = store.unpack(art, fetch=env.fetch, base=env.base)
    assert not (dest / "half").exists() and (dest / "bin" / "wine").exists()


# ── which prefixes use what ──────────────────────────────────────────────────

def prefix_linked_to(tmp: Path, name: str, target: Path, link_name="Affinity-on-Linux-Wine") -> Path:
    p = tmp / name
    p.mkdir()
    (p / link_name).symlink_to(target)
    return p


def test_users_unused_and_refused_removal(env):
    wine = env.base / "Store" / "wine"
    for b in ("11.22-r3", "11.22-r2"):
        (wine / b / "bin").mkdir(parents=True)
    a = prefix_linked_to(env.tmp, "a", wine / "11.22-r3")
    b = prefix_linked_to(env.tmp, "b", wine / "11.22-r3", link_name="ElementalWarriorWine")
    own = prefix_linked_to(env.tmp, "own", env.tmp / "elsewhere")
    prefixes = [a, b, own]
    assert store.linked_build(b, env.base) == "11.22-r3"       # the old link name is read too
    assert store.linked_build(own, env.base) is None
    assert store.users("11.22-r3", prefixes, env.base) == [a, b]
    assert store.unused_wine(prefixes, env.base) == ["11.22-r2"]
    with pytest.raises(store.InUse, match="a, b"):
        store.remove_wine("11.22-r3", prefixes, env.base)
    assert (wine / "11.22-r3").is_dir()
    store.remove_wine("11.22-r2", prefixes, env.base)
    assert not (wine / "11.22-r2").exists()


def test_the_marker_names_the_download(env):
    data = wine_tar()
    art = artifact("wine", "11.22-r3", data, top="w-11.22")
    env.served[art.url] = data
    dest = store.unpack(art, fetch=env.fetch, base=env.base)
    marker = json.loads((dest / store.MARKER).read_text())
    assert marker["sha256"] == art.sha256 and marker["id"] == "11.22-r3"


def test_a_later_link_cannot_lead_an_earlier_one_out(env):
    """a -> b/.. passes while b does not exist; b -> . then makes a point
    above the folder, and a/evil would land outside it."""
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w:xz") as tar:
        for name, target in (("w/a", "b/.."), ("w/b", ".")):
            info = tarfile.TarInfo(name)
            info.type, info.linkname = tarfile.SYMTYPE, target
            tar.addfile(info)
        info = tarfile.TarInfo("w/a/evil")
        info.size = 1
        tar.addfile(info, io.BytesIO(b"x"))
    data = buf.getvalue()
    art = artifact("wine", "chain", data, top="w")
    env.served[art.url] = data
    with pytest.raises(store.StoreError, match="outside"):
        store.unpack(art, fetch=env.fetch, base=env.base)
    assert not list(env.base.rglob("evil"))


def test_every_catalog_url_names_a_fixed_file():
    """A pinned SHA-256 behind a moving URL fails every install the day the
    file changes: no branch names in the shipped catalog."""
    import json
    import re
    data = json.loads(catalog.CATALOG.read_text(encoding="utf-8"))
    urls = [w["url"] for w in data["wine"]] + [p["url"] for p in data["pieces"].values() if "url" in p]
    for url in urls:
        m = re.search(r"/raw/([^/]+)/|raw\.githubusercontent\.com/[^/]+/[^/]+/([^/]+)/", url)
        if m:
            ref = m.group(1) or m.group(2)
            assert ref not in ("main", "master", "staging", "HEAD", "experimental"), url


# ── a piece inside another's release (decision 10) ───────────────────────────

def with_loader():
    data = good_catalog()
    data["pieces"] = {"loader": {"id": "1.2.0", "version": "1.2.0", "url": "https://e.org/l.tar.xz",
                                 "sha256": "b" * 64, "size": 9, "top": "aol-loader",
                                 "files": {"aol-loader.dll": "c" * 64}},
                      "launcher": {"in": "loader", "files": {"affinity-on-linux.exe": "d" * 64}}}
    return data


def test_a_piece_inside_another_shares_its_download_and_store_folder(tmp_path):
    cat = catalog.parse(with_loader())
    loader, launcher = cat["loader"], cat["launcher"]
    assert launcher.within == "loader" and launcher.kind == "launcher"
    assert (launcher.url, launcher.sha256, launcher.version, launcher.top) == \
        (loader.url, loader.sha256, loader.version, loader.top)
    assert launcher.files == {"affinity-on-linux.exe": "d" * 64}
    assert store.path_for(launcher, tmp_path) == store.path_for(loader, tmp_path)


@pytest.mark.parametrize("breakage", [
    lambda d: d["pieces"]["launcher"].update({"in": "nothing"}),
    lambda d: d["pieces"]["loader"].update({"in": "launcher"}),
    lambda d: d["pieces"]["launcher"].pop("files"),
])
def test_a_piece_inside_another_must_name_a_real_host_and_its_files(breakage):
    data = with_loader()
    breakage(data)
    with pytest.raises(catalog.CatalogError):
        catalog.parse(data)


def test_the_shipped_launcher_is_inside_the_shipped_loader():
    cat = catalog.load()
    assert cat["launcher"].within == "loader" and cat["launcher"].url == cat["loader"].url
    assert "affinity-on-linux.exe" in cat["launcher"].files
    assert "affinity-on-linux.exe" not in cat["loader"].files


def test_a_respun_build_is_not_swapped_under_a_running_prefix(env, monkeypatch, tmp_path):
    # R80: the same id with a new SHA deleted the build in use.
    from affinity_manager import liveness, registry
    data = wine_tar()
    art = artifact("wine", "11.22-r3", data, top="w-11.22")
    env.served[art.url] = data
    dest = store.unpack(art, fetch=env.fetch, base=env.base)
    prefix = tmp_path / "P"
    prefix.mkdir()
    (prefix / "Affinity-on-Linux-Wine").symlink_to(dest)
    monkeypatch.setattr(registry, "Registry", lambda *a: type("R", (), {
        "entries": [{"name": "P", "path": str(prefix)}]})())
    monkeypatch.setattr(liveness, "scan",
                        lambda _p: type("A", (), {"state": liveness.RUNNING})())
    again = make_tar({"w-11.22/": None, "w-11.22/bin/": None, "w-11.22/bin/wine": b"#!new"})
    respun = artifact("wine", "11.22-r3", again, top="w-11.22")
    env.served[respun.url] = again
    with pytest.raises(store.StoreError, match="running in P"):
        store.unpack(respun, fetch=env.fetch, base=env.base)
    assert (dest / "bin" / "wine").read_bytes() == b"#!wine"
    monkeypatch.setattr(liveness, "scan",
                        lambda _p: type("A", (), {"state": liveness.QUIET})())
    store.unpack(respun, fetch=env.fetch, base=env.base)
    assert (dest / "bin" / "wine").read_bytes() == b"#!new"


def test_a_download_cut_short_is_tried_again_and_said_plainly(env):
    # R83: a short file read as "not the file that was tested".
    data = b"x" * 1000
    art = artifact("piece", "1", data, name="p.bin")
    answers = [data[:400], data]

    def fetch(url, dest, progress, total):
        Path(dest).write_bytes(answers.pop(0))
    assert store.download(art, fetch=fetch).read_bytes() == data
    art2 = artifact("piece", "2", b"y" * 1000, name="q.bin")

    def short(url, dest, progress, total):
        Path(dest).write_bytes(b"y" * 10)
    with pytest.raises(store.StoreError, match="cut short twice"):
        store.download(art2, fetch=short)
