"""Repairs and updates from the state panel: the file and registry components.

Built on the fake prefix of test_setup_checks, with a catalog whose
downloads are small archives made here and served by a fake fetch. Each test
breaks one thing, fixes it, and expects the check to read OK afterwards and
nothing else to have changed.
"""
import hashlib
import io
import tarfile
from pathlib import Path

import pytest

from affinity_manager import liveness, regfile
from affinity_manager.setup import catalog, checks
from affinity_manager.setup.engine import Context, InstallError, State
from tests.test_setup_checks import LAUNCHER, LOADER, VKD3D, WINMD, build_prefix


def sha(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def tar_of(top: str, files: dict[str, bytes]) -> bytes:
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w:xz") as tar:
        for rel, data in files.items():
            info = tarfile.TarInfo(f"{top}/{rel}")
            info.size = len(data)
            tar.addfile(info, io.BytesIO(data))
    return buf.getvalue()


class Quiet:
    state = liveness.QUIET

    def summary(self):
        return "Nothing is running in this prefix."


class Busy:
    state = liveness.RUNNING

    def summary(self):
        return "Affinity is running (pid 4242)."


@pytest.fixture
def env(tmp_path, monkeypatch):
    monkeypatch.setenv("XDG_CACHE_HOME", str(tmp_path / "cache"))
    monkeypatch.setattr(liveness, "scan", lambda _p: Quiet())
    monkeypatch.setattr(checks.probe, "affinity_version", lambda _p: "3.3.3.5004")
    served = {}

    def piece(kind, top, files, single=None, pinned=None):
        data = single if single is not None else tar_of(top, files)
        name = "affinity-on-linux.exe" if single is not None else f"{kind}.tar.xz"
        url = f"https://e.org/{name}"
        served[url] = data
        return {"id": "1", "version": "pinned", "url": url, "sha256": sha(data), "size": len(data),
                "top": top, "files": {k: sha(v) for k, v in (pinned or files).items()}}

    loader_files = dict(LOADER, **{"LICENSE-aol-loader.txt": b"GPL"})
    wine = {"id": "11.22-r3", "version": "11.22", "revision": 3, "recommended": True,
            "url": "https://e.org/w", "sha256": "a" * 64, "size": 1}
    cat = catalog.parse({"schema": 1, "wine": [wine], "pieces": {
        "loader": piece("loader", "aol-loader", loader_files, pinned=LOADER),
        "vkd3d-proton": piece("vkd3d", "vkd3d-proton-3.1", VKD3D),
        "winmetadata": piece("winmd", "WinMetadata", {"Windows.winmd": WINMD,
                                                      "Windows.Foundation.winmd": b"per-ns"},
                             pinned={"Windows.winmd": WINMD}),
        "launcher": piece("launcher", "", {"affinity-on-linux.exe": LAUNCHER}, single=LAUNCHER),
    }})

    def fetch(url, dest, progress, total):
        Path(dest).write_bytes(served[url])

    prefix = build_prefix(tmp_path)
    log: list[str] = []
    ctx = Context(prefix=prefix, log=log.append,
                  options={"catalog": cat, "base": tmp_path / "base", "fetch": fetch,
                           "opencl_vendors": tmp_path / "none"})
    return type("Env", (), {"prefix": prefix, "ctx": ctx, "log": log,
                            "app": prefix / "drive_c/Program Files/Affinity/Affinity"})


def state(env, key):
    comp = next(c for c in checks.components() if c.key == key)
    return comp.status(env.ctx).state


def test_a_complete_prefix_needs_nothing(env):
    assert checks.fix(env.ctx) == []


def test_an_older_loader_is_updated_and_apl_retired(env):
    (env.app / "aol-loader.dll").write_bytes(b"1.0.1")
    (env.app / "AffinityHook.exe").write_bytes(b"MZ")
    (env.app / "apl" / "config").mkdir(parents=True)
    (env.app / "apl" / "config" / "winefix.toml").write_text("mine = 1\n")
    (env.app / "d2d1.dll").write_bytes(b"winefix")
    done = checks.fix(env.ctx, ["loader"])
    assert [(c.key, b.state, a.state) for c, b, a in done] == [("loader", State.BROKEN, State.OK)]
    assert (env.app / "aol-loader.dll").read_bytes() == LOADER["aol-loader.dll"]
    assert not (env.app / "AffinityHook.exe").exists() and not (env.app / "apl").exists()
    assert (env.app / "aol/config/fixes.toml").read_text() == "mine = 1\n"
    assert (env.app / "d2d1.dll.winefix-old").exists() and not (env.app / "d2d1.dll").exists()
    assert (env.app / "LICENSE-aol-loader.txt").exists()


def test_placed_files_are_writable(env):
    (env.app / "aol-loader.dll").write_bytes(b"1.0.1")
    checks.fix(env.ctx, ["loader"])
    assert (env.app / "aol-loader.dll").stat().st_mode & 0o200


def test_vkd3d_files_and_overrides_are_set(env):
    (env.app / "d3d12.dll").write_bytes(b"wine's own")
    reg = env.prefix / "user.reg"
    reg.write_text(reg.read_text().replace('"d3d12"="native,builtin"', '"d3d12"="builtin"'))
    checks.fix(env.ctx, ["vkd3d-proton"])
    assert state(env, "vkd3d-proton") is State.OK
    values = regfile.read_values(reg, r"Software\\Wine\\DllOverrides")
    assert values['"d3d12"'].strip() == '"d3d12"="native,builtin"'
    assert reg.read_text().count('"d3d12"=') == 1           # replaced, not duplicated


def test_winmetadata_installs_and_moves_wines_shadows_aside(env):
    folder = env.prefix / "drive_c/windows/system32/WinMetadata"
    (folder / "Windows.winmd").unlink()
    (folder / "windows.storage.winmd").write_bytes(b"wine's")
    assert state(env, "winmetadata") is State.MISSING
    checks.fix(env.ctx, ["winmetadata"])
    assert state(env, "winmetadata") is State.OK
    assert (folder / ".wine-shadowed" / "windows.storage.winmd").exists()
    assert not (folder / "Windows.Foundation.winmd").exists()   # only the combined file is taken


def test_lowercase_shadow_is_seen_by_the_check(env):
    (env.prefix / "drive_c/windows/system32/WinMetadata/windows.foundation.winmd").write_bytes(b"x")
    assert state(env, "winmetadata") is State.BROKEN


def test_launcher_and_renderer(env):
    (env.app / "affinity-on-linux.exe").unlink()
    reg = env.prefix / "user.reg"
    reg.write_text(reg.read_text().replace('"renderer"="vulkan"\n', ""))
    done = checks.fix(env.ctx)
    assert {c.key for c, _, _ in done} == {"renderer", "launcher"}
    assert state(env, "launcher") is State.OK and state(env, "renderer") is State.OK


def test_missing_font_registrations_are_added(env):
    reg = env.prefix / "system.reg"
    reg.write_text(reg.read_text().replace('"Tahoma Bold (TrueType)"="tahomabd.ttf"\n', ""))
    checks.fix(env.ctx, ["fonts"])
    assert state(env, "fonts") is State.OK


def test_nothing_is_changed_while_something_runs(env, monkeypatch):
    monkeypatch.setattr(liveness, "scan", lambda _p: Busy())
    (env.app / "aol-loader.dll").write_bytes(b"1.0.1")
    with pytest.raises(InstallError, match="running"):
        checks.fix(env.ctx, ["loader"])
    assert (env.app / "aol-loader.dll").read_bytes() == b"1.0.1"


def test_asking_for_a_component_that_cannot_install_yet_says_so(env):
    reg = env.prefix / "system.reg"
    reg.write_text(reg.read_text().replace('"Release"=dword:00080eb1\n', ""))
    with pytest.raises(InstallError, match="not built yet"):
        checks.fix(env.ctx, ["dotnet48"])
    assert checks.fix(env.ctx) == []         # fix-everything skips what it cannot do


def test_set_values_replaces_and_adds(tmp_path):
    reg = tmp_path / "user.reg"
    reg.write_text('WINE REGISTRY Version 2\n\n[Software\\\\Wine\\\\DllOverrides] 1\n'
                   '"D3D12"="builtin"\n"other"="native"\n\n[Next] 2\n"x"="y"\n')
    key = r"Software\\Wine\\DllOverrides"
    changed = regfile.set_values(reg, key, {'"d3d12"': '"d3d12"="native,builtin"',
                                            '"d3d12core"': '"d3d12core"="native,builtin"'})
    assert changed == ['"d3d12"', '"d3d12core"']
    values = regfile.read_values(reg, key)
    assert values['"d3d12"'].strip() == '"d3d12"="native,builtin"'
    assert values['"other"'].strip() == '"other"="native"'
    assert '"d3d12core"' in values
    assert regfile.read_values(reg, "Next") == {'"x"': '"x"="y"\n'}
    assert regfile.set_values(reg, key, {'"d3d12"': '"d3d12"="native,builtin"'}) == []
