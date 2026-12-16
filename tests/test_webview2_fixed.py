"""Microsoft's Fixed Version WebView2 runtime (decision 7, queue A4): unpacked
once into the store with cabextract, named by the prefix's WebView2 policy,
the Evergreen setup only as the fallback, and never cleaned away while a
prefix's Help runs from it.

Built on the repair tests' fake prefix; the cabinets are made here, stored
(uncompressed), and unpacked by the real cabextract where it is installed.
"""
import hashlib
import shutil
import struct
from pathlib import Path

import pytest

from affinity_manager import maintenance, managerfiles, regfile
from affinity_manager.setup import catalog, checks, store, webview2
from affinity_manager.setup.engine import State
from tests.test_setup_repair import FakeWine, env  # noqa: F401 -- the fixture

TOP = "Microsoft.WebView2.FixedVersionRuntime.159.0.4402.55.x64"
RUNTIME = {"msedgewebview2.exe": b"MZ webview", "msedge.dll": b"MZ edge" * 9000,
           "EBWebView/x64/EmbeddedBrowserWebView.dll": b"MZ ebwv"}
needs_cabextract = pytest.mark.skipif(shutil.which("cabextract") is None,
                                      reason="cabextract is not installed")


def sha(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def cab_of(files: dict[str, bytes]) -> bytes:
    """A one-folder cabinet, stored without compression: what cabextract
    reads, without needing a tool to write one."""
    names = list(files)
    blob = b"".join(files[n] for n in names)
    entries = b""
    offset = 0
    for n in names:
        entries += struct.pack("<IIHHHH", len(files[n]), offset, 0, 0x5A21, 0, 0x20)
        entries += n.replace("/", "\\").encode() + b"\0"
        offset += len(files[n])
    chunks = [blob[i:i + 32768] for i in range(0, len(blob), 32768)] or [b""]
    data = b"".join(struct.pack("<IHH", 0, len(c), len(c)) + c for c in chunks)
    first_data = 36 + 8 + len(entries)
    total = first_data + len(data)
    header = struct.pack("<4sIIIIIBBHHHHH", b"MSCF", 0, total, 0, 36 + 8, 0, 3, 1, 1,
                         len(names), 0, 0, 0)
    folder = struct.pack("<IHH", first_data, len(chunks), 0)
    return header + folder + entries + data


def fixed_piece(served: dict, version="159.0.4402.55", files=None, top=TOP) -> dict:
    files = files if files is not None else {f"{top}/{k}": v for k, v in RUNTIME.items()}
    data = cab_of(files)
    url = f"https://e.org/Microsoft.WebView2.FixedVersionRuntime.{version}.x64.cab"
    served[url] = data
    return {"id": version, "version": version, "url": url, "sha256": sha(data), "size": len(data),
            "top": top, "files": {k: sha(v) for k, v in RUNTIME.items()}}


EVERGREEN_SETUP = b"MZ evergreen setup"


def with_webview2(env, served, **fixed):  # noqa: F811
    """The env's catalog plus both WebView2 pieces, served by a fetch that
    knows them."""
    old = env.ctx.options["catalog"]
    pieces = dict(old.pieces)
    raw_fixed = fixed_piece(served, **fixed)
    pieces["webview2-fixed"] = catalog.Artifact(**catalog._fields("webview2-fixed", raw_fixed))
    url = "https://e.org/MicrosoftEdgeWebView2RuntimeInstallerX64.exe"
    served[url] = EVERGREEN_SETUP
    pieces["webview2"] = catalog.Artifact(
        kind="webview2", id="142.0.3595.94", version="142.0.3595.94", url=url,
        sha256=sha(EVERGREEN_SETUP), size=len(EVERGREEN_SETUP),
        files={"MicrosoftEdgeWebView2RuntimeInstallerX64.exe": sha(EVERGREEN_SETUP)})
    env.ctx.options["catalog"] = catalog.Catalog(wine=old.wine, pieces=pieces, fonts=old.fonts)
    old_fetch = env.ctx.options["fetch"]

    def fetch(url, dest, progress, total):
        if url in served:
            Path(dest).write_bytes(served[url])
        else:
            old_fetch(url, dest, progress, total)
    env.ctx.options["fetch"] = fetch
    return pieces


def evergreen_dir(prefix: Path) -> Path:
    return prefix / "drive_c" / "Program Files (x86)" / "Microsoft" / "EdgeWebView"


def without_evergreen(env) -> None:  # noqa: F811
    shutil.rmtree(evergreen_dir(env.prefix))
    devices = env.prefix / "dosdevices"
    (devices / "c:").symlink_to("../drive_c")
    (devices / "z:").symlink_to("/")


def comp():
    return next(c for c in checks.components() if c.key == "webview2")


class EvergreenSetup(FakeWine):
    """Records Wine programs; the WebView2 setup lays the Evergreen runtime."""

    def __init__(self, prefix):
        super().__init__()
        self.prefix = prefix

    def __call__(self, argv, **kw):
        if any(a.endswith("MicrosoftEdgeWebView2RuntimeInstallerX64.exe") for a in argv):
            app = evergreen_dir(self.prefix) / "Application" / "142.0.3595.94"
            app.mkdir(parents=True)
            (app / "msedgewebview2.exe").write_bytes(b"MZ")
        return super().__call__(argv, **kw)

    def setups(self):
        return [a for a in self.argv if any("WebView2" in x for x in a)]


# ── the store ────────────────────────────────────────────────────────────────


@needs_cabextract
def test_the_cabinet_is_unpacked_into_the_store_read_only(tmp_path, monkeypatch):
    monkeypatch.setenv("XDG_CACHE_HOME", str(tmp_path / "cache"))
    served = {}
    art = catalog.Artifact(**catalog._fields("webview2-fixed", fixed_piece(served)))
    got = store.unpack(art, fetch=lambda url, dest, p, t: Path(dest).write_bytes(served[url]),
                       base=tmp_path / "base")
    assert got == tmp_path / "base" / "Store" / "webview2-fixed" / "159.0.4402.55"
    assert (got / "EBWebView" / "x64" / "EmbeddedBrowserWebView.dll").read_bytes() == b"MZ ebwv"
    assert (got / "msedge.dll").read_bytes() == RUNTIME["msedge.dll"]
    assert not (got / "msedgewebview2.exe").stat().st_mode & 0o222
    assert store.is_present(art, tmp_path / "base")
    assert sorted(p.name for p in got.parent.iterdir()) == ["159.0.4402.55"]   # no work folder left


@needs_cabextract
def test_a_cabinet_with_a_file_outside_its_folder_is_refused(tmp_path):
    archive = tmp_path / "x.cab"
    archive.write_bytes(cab_of({f"{TOP}/msedgewebview2.exe": b"MZ", "autorun.inf": b"x"}))
    with pytest.raises(store.StoreError, match="autorun.inf outside its folder"):
        store.extract_cab(archive, tmp_path / "dest", TOP)
    assert not (tmp_path / "dest").exists() and not (tmp_path / "dest.cab").exists()


def test_without_cabextract_the_unpack_says_so(tmp_path, monkeypatch):
    monkeypatch.setattr(store.shutil, "which", lambda _name: None)
    archive = tmp_path / "x.cab"
    archive.write_bytes(cab_of({f"{TOP}/msedgewebview2.exe": b"MZ"}))
    with pytest.raises(store.StoreError, match="needs cabextract"):
        store.extract_cab(archive, tmp_path / "dest", TOP)


def test_the_shipped_catalog_pins_microsofts_cabinet():
    art = catalog.load()["webview2-fixed"]
    assert art.is_cab and not art.is_archive
    assert art.url.startswith("https://msedge.sf.dl.delivery.mp.microsoft.com/")
    assert art.top == f"Microsoft.WebView2.FixedVersionRuntime.{art.version}.x64"
    assert "msedgewebview2.exe" in art.files


# ── drive letters ────────────────────────────────────────────────────────────


def test_paths_go_through_the_nearest_drive_letter(tmp_path):
    prefix = tmp_path / "p"
    (prefix / "drive_c" / "windows").mkdir(parents=True)
    (prefix / "dosdevices").mkdir()
    (prefix / "dosdevices" / "c:").symlink_to("../drive_c")
    (prefix / "dosdevices" / "z:").symlink_to("/")
    (prefix / "dosdevices" / "d::").symlink_to("/dev/null")
    folder = tmp_path / "Store" / "webview2-fixed" / "159"
    folder.mkdir(parents=True)
    named = webview2.windows_path(prefix, folder)
    assert named == "Z:" + str(folder.resolve()).replace("/", "\\")
    assert webview2.unix_path(prefix, named) == folder.resolve()
    assert webview2.windows_path(prefix, prefix / "drive_c" / "windows") == "C:\\windows"
    assert webview2.unix_path(prefix, "Q:\\x") is None


def test_no_drive_letter_reaching_the_store_gives_none(tmp_path):
    prefix = tmp_path / "p"
    (prefix / "drive_c").mkdir(parents=True)
    (prefix / "dosdevices").mkdir()
    (prefix / "dosdevices" / "c:").symlink_to("../drive_c")
    assert webview2.windows_path(prefix, tmp_path) is None


# ── the WebView2 row ─────────────────────────────────────────────────────────


@needs_cabextract
def test_a_new_prefix_gets_the_fixed_version_without_running_a_setup(env):  # noqa: F811
    without_evergreen(env)
    with_webview2(env, {})
    assert comp().status(env.ctx).state is State.MISSING
    wine = EvergreenSetup(env.prefix)
    env.ctx.options["run"] = wine
    checks.fix(env.ctx, ["webview2"])
    st = comp().status(env.ctx)
    assert (st.state, st.detail) == (State.OK, "WebView2 159.0.4402.55 (Fixed Version, shared)")
    folder = env.ctx.options["base"] / "Store" / "webview2-fixed" / "159.0.4402.55"
    assert webview2.policy(env.prefix) == "Z:" + str(folder.resolve()).replace("/", "\\")
    assert webview2.policy_folder(env.prefix) == folder.resolve()
    assert wine.setups() == [] and not evergreen_dir(env.prefix).exists()
    user = (env.prefix / "user.reg").read_text()
    assert "[Software\\\\Policies\\\\Microsoft\\\\Edge\\\\WebView2\\\\BrowserExecutableFolder]" in user
    assert '"Version"="win7"' in user


def test_when_the_fixed_version_cannot_be_had_the_evergreen_setup_runs(env, monkeypatch):  # noqa: F811
    without_evergreen(env)
    served = {}
    with_webview2(env, served)
    fixed = env.ctx.options["catalog"]["webview2-fixed"]
    served[fixed.url] = b"not the file that was tested"
    wine = EvergreenSetup(env.prefix)
    env.ctx.options["run"] = wine
    checks.fix(env.ctx, ["webview2"])
    st = comp().status(env.ctx)
    assert (st.state, st.detail) == (State.OK, "WebView2 142.0.3595.94")
    assert len(wine.setups()) == 1 and webview2.policy(env.prefix) is None
    assert any("installing the Evergreen runtime instead" in line for line in env.log)


@needs_cabextract
def test_an_evergreen_prefix_is_left_as_it_is(env):  # noqa: F811
    with_webview2(env, {})
    st = comp().status(env.ctx)
    assert (st.state, st.detail) == (State.OK, "WebView2 142.0")
    assert checks.fix(env.ctx) == []
    assert webview2.policy(env.prefix) is None


@needs_cabextract
def test_a_policy_naming_a_missing_folder_is_broken_and_repaired(env):  # noqa: F811
    without_evergreen(env)
    with_webview2(env, {})
    webview2.set_policy(env.prefix, "Z:\\nowhere\\webview2")
    st = comp().status(env.ctx)
    assert st.state is State.BROKEN and "Z:\\nowhere\\webview2 is missing" in st.detail
    env.ctx.options["run"] = EvergreenSetup(env.prefix)
    checks.fix(env.ctx, ["webview2"])
    assert comp().status(env.ctx).state is State.OK
    folder = webview2.policy_folder(env.prefix)
    assert folder is not None and folder.name == "159.0.4402.55"


def test_a_broken_policy_is_cleared_when_the_evergreen_fallback_is_used(env):  # noqa: F811
    """Left in place, it would keep Help blank with the Evergreen runtime
    installed: WebView2 reads the policy first."""
    served = {}
    with_webview2(env, served)
    served[env.ctx.options["catalog"]["webview2-fixed"].url] = b"truncated"
    webview2.set_policy(env.prefix, "Z:\\nowhere\\webview2")
    env.ctx.options["run"] = EvergreenSetup(env.prefix)
    checks.fix(env.ctx, ["webview2"])
    assert webview2.policy(env.prefix) is None
    assert comp().status(env.ctx).detail == "WebView2 142.0"


@needs_cabextract
def test_an_older_fixed_version_is_offered_the_pinned_one(env):  # noqa: F811
    without_evergreen(env)
    served = {}
    with_webview2(env, served, version="158.0.4370.61",
                  top="Microsoft.WebView2.FixedVersionRuntime.158.0.4370.61.x64",
                  files={f"Microsoft.WebView2.FixedVersionRuntime.158.0.4370.61.x64/{k}": v
                         for k, v in RUNTIME.items()})
    env.ctx.options["run"] = FakeWine()
    checks.fix(env.ctx, ["webview2"])
    old = webview2.policy_folder(env.prefix)
    assert old is not None and old.name == "158.0.4370.61"
    with_webview2(env, served)                                  # the next release pins 159
    st = comp().status(env.ctx)
    assert (st.state, st.available) == (State.OUTDATED, "159.0.4402.55")
    checks.fix(env.ctx, ["webview2"])
    new = webview2.policy_folder(env.prefix)
    assert new is not None and new.name == "159.0.4402.55"
    assert old.is_dir()                                         # left for Clean


@needs_cabextract
def test_windows_7_is_still_required_with_the_fixed_version(env):  # noqa: F811
    without_evergreen(env)
    with_webview2(env, {})
    env.ctx.options["run"] = FakeWine()
    checks.fix(env.ctx, ["webview2"])
    regfile.remove_values(env.prefix / "user.reg", webview2.APPDEFAULTS, ['"Version"'])
    st = comp().status(env.ctx)
    assert st.state is State.BROKEN and "Windows 7" in st.detail
    checks.fix(env.ctx, ["webview2"])
    assert comp().status(env.ctx).state is State.OK


# ── Clean and Manager Files ──────────────────────────────────────────────────


@needs_cabextract
def test_an_older_runtime_a_prefix_uses_is_never_offered_for_removal(env):  # noqa: F811
    without_evergreen(env)
    served = {}
    with_webview2(env, served, version="158.0.4370.61",
                  top="Microsoft.WebView2.FixedVersionRuntime.158.0.4370.61.x64",
                  files={f"Microsoft.WebView2.FixedVersionRuntime.158.0.4370.61.x64/{k}": v
                         for k, v in RUNTIME.items()})
    env.ctx.options["run"] = FakeWine()
    checks.fix(env.ctx, ["webview2"])
    in_use = webview2.policy_folder(env.prefix)
    assert in_use is not None
    spare = in_use.parent / "157.0.4341.60"
    spare.mkdir()
    pieces = with_webview2(env, served)                         # 159 is the pin now
    cat = catalog.Catalog(wine=env.ctx.options["catalog"].wine, pieces=pieces)
    base = env.ctx.options["base"]
    offered = {Path(i.path).name for i in maintenance.shared_cleanable([env.prefix], cat, base)
               if i.kind == "store-piece"}
    assert "157.0.4341.60" in offered and "158.0.4370.61" not in offered
    listed = {e.path.name: e for e in managerfiles.inventory([env.prefix], cat, base)
              if e.group == managerfiles.PIECES}
    assert not listed["158.0.4370.61"].removable
    assert "for Affinity's Help" in listed["158.0.4370.61"].status
    forced = maintenance.Item(in_use, "store-piece", 0, "")
    _freed, problems = maintenance.clean_shared([forced], [env.prefix], cat, base)
    assert problems and in_use.is_dir()
