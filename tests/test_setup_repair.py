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
from affinity_manager.setup import catalog, checks, store
from affinity_manager.setup.engine import Context, InstallError, State, Status
from tests.test_setup_checks import LAUNCHER, LOADER, TITLE, VKD3D, WINMD, build_prefix

WINETRICKS = b"#!/bin/sh\n"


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

    def piece(kind, top, files, single=None, pinned=None, name=None):
        data = single if single is not None else tar_of(top, files)
        name = name or ("affinity-on-linux.exe" if single is not None else f"{kind}.tar.xz")
        url = f"https://e.org/{name}"
        served[url] = data
        return {"id": "1", "version": "pinned", "url": url, "sha256": sha(data), "size": len(data),
                "top": top, "files": {k: sha(v) for k, v in (pinned or files).items()}}

    # Since loader 1.2.0 the launcher comes in the loader's release (decision 10).
    loader_files = dict(LOADER, **{"LICENSE-aol-loader.txt": b"GPL", "affinity-on-linux.exe": LAUNCHER})
    wine = {"id": "11.22-r3", "version": "11.22", "revision": 3, "recommended": True,
            "url": "https://e.org/w", "sha256": "a" * 64, "size": 1}
    cat = catalog.parse({"schema": 1, "wine": [wine], "pieces": {
        "loader": piece("loader", "aol-loader", loader_files, pinned=LOADER),
        "vkd3d-proton": piece("vkd3d", "vkd3d-proton-3.1", VKD3D),
        "document-title": piece("title", "aol-document-title",
                                dict(TITLE, **{"aol/plugins/LICENSE-aol-document-title.txt": b"GPL"}),
                                pinned=TITLE),
        "winmetadata": piece("winmd", "WinMetadata", {"Windows.winmd": WINMD,
                                                      "Windows.Foundation.winmd": b"per-ns"},
                             pinned={"Windows.winmd": WINMD}),
        "launcher": {"in": "loader", "files": {"affinity-on-linux.exe": sha(LAUNCHER)}},
        "winetricks": piece("winetricks", "", {"winetricks": WINETRICKS}, single=WINETRICKS,
                            name="winetricks"),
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


def test_plugins_added_for_apl_are_kept_and_winefix_goes(env):
    apl = env.app / "apl"
    (env.app / "AffinityPluginLoader.dll").write_bytes(b"MZ")
    (apl / "plugins").mkdir(parents=True)
    (apl / "plugins" / "WineFix.dll").write_bytes(b"winefix")
    (apl / "plugins" / "WineDpi.dll").write_bytes(b"third party")
    (apl / "plugins" / "deps").mkdir()
    (apl / "plugins" / "deps" / "Helper.dll").write_bytes(b"dep")
    (apl / "config").mkdir()
    (apl / "config" / "apl.toml").write_text("a = 1\n")
    (apl / "config" / "wine-dpi.toml").write_text("dpi = 144\n")
    (apl / "logs").mkdir()
    (apl / "logs" / "apl.latest.log").write_text("log")
    (env.app / "d2d1.dll").write_bytes(b"winefix d2d1")
    (env.app / "d2d1.dll.winefix-old").write_bytes(b"an earlier one")
    checks.fix(env.ctx, ["loader"])
    kept = env.app / "aol" / "apl-plugins"
    assert (kept / "WineDpi.dll").read_bytes() == b"third party"
    assert (kept / "deps" / "Helper.dll").read_bytes() == b"dep"
    assert not (kept / "WineFix.dll").exists()
    assert (env.app / "aol" / "apl-config" / "wine-dpi.toml").read_text() == "dpi = 144\n"
    assert (env.app / "aol" / "config" / "aol.toml").read_text() == "a = 1\n"
    assert not apl.exists() and not (env.app / "AffinityPluginLoader.dll").exists()
    assert (env.app / "d2d1.dll.winefix-old").read_bytes() == b"an earlier one"
    assert (env.app / "d2d1.dll.winefix-old.2").read_bytes() == b"winefix d2d1"
    assert any("WineDpi.dll" in line and "apl-plugins" in line for line in env.log)
    loader = next(c for c in checks.components() if c.key == "loader")
    assert loader.status(env.ctx).detail.endswith(
        "1 plugin(s) made for AffinityPluginLoader in aol/apl-plugins, not loaded")
    assert any("does not load them" in line for line in env.log)


def test_a_loader_with_the_compatibility_layer_says_it_runs_them(env):
    compat = env.app / "aol/compat/AffinityPluginLoader.dll"
    (env.app / "apl/plugins").mkdir(parents=True)
    (env.app / "apl/plugins/WineDpi.dll").write_bytes(b"third party")
    (env.app / "AffinityHook.exe").write_bytes(b"MZ")
    compat.parent.mkdir(parents=True)
    compat.write_bytes(b"compat")           # as loader 1.1.0 places it before retiring APL
    checks.fix(env.ctx, ["loader"])
    loader = next(c for c in checks.components() if c.key == "loader")
    assert loader.status(env.ctx).detail.endswith("run through its compatibility layer")
    assert any("runs them through its compatibility layer" in line for line in env.log)


def test_the_optional_title_is_left_out_of_update_all_but_installs_when_asked(env):
    title = env.app / "aol/plugins/aol-document-title.dll"
    title.unlink()
    assert state(env, "document-title") is State.OFF
    assert checks.fix(env.ctx) == []
    done = checks.fix(env.ctx, ["document-title"])
    assert [(c.key, b.state, a.state) for c, b, a in done] == [("document-title", State.OFF, State.OK)]
    assert title.read_bytes() == TITLE["aol/plugins/aol-document-title.dll"]
    assert (env.app / "aol/plugins/LICENSE-aol-document-title.txt").exists()


def test_a_title_that_cannot_be_downloaded_does_not_stop_a_new_install(env):
    title = env.app / "aol/plugins/aol-document-title.dll"
    title.unlink()
    (env.app / "affinity-on-linux.exe").unlink()        # the step after it must still run
    fetch = env.ctx.options["fetch"]

    def failing(url, dest, progress, total):
        if "title" in url:
            raise OSError("404 Not Found")
        fetch(url, dest, progress, total)

    env.ctx.options["fetch"] = failing
    phases = []
    checks.install_new(env.ctx, on_step=lambda comp, what: phases.append((comp.key, what)))
    # R56: reported as left out, not as a green "done".
    assert ("document-title", "skipped") in phases and ("document-title", "done") not in phases
    assert not title.exists() and (env.app / "affinity-on-linux.exe").exists()
    assert state(env, "document-title") is State.OFF
    assert any("Document title was not installed" in line and "optional" in line for line in env.log)
    with pytest.raises(InstallError):
        checks.fix(env.ctx, ["document-title"])     # asked for by name, it fails as usual


def test_a_new_prefix_gets_the_title_unless_it_is_left_out(env):
    title = env.app / "aol/plugins/aol-document-title.dll"
    title.unlink()
    checks.install_new(env.ctx, skip={"document-title"})
    assert not title.exists()
    checks.install_new(env.ctx)
    assert title.exists()


def test_unknown_files_in_apl_keep_the_folder_as_apl_old(env):
    apl = env.app / "apl"
    apl.mkdir()
    (apl / "notes.txt").write_text("mine")
    (env.app / "AffinityHook.exe").write_bytes(b"MZ")
    checks.fix(env.ctx, ["loader"])
    assert (env.app / "apl.old" / "notes.txt").read_text() == "mine"
    assert not apl.exists()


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


GENERATED = b"MZ generated from Wine's IDL"


def ship_winmd(env, data=GENERATED):
    """The prefix's Wine build ships its own Windows.winmd (builder 0183)."""
    shipped = (env.prefix / "Affinity-on-Linux-Wine").resolve() / checks.SHIPPED_WINMD
    shipped.parent.mkdir(parents=True, exist_ok=True)
    shipped.write_bytes(data)
    return shipped


def test_winmetadata_takes_the_wine_builds_own_file_without_downloading(env):
    folder = env.prefix / "drive_c/windows/system32/WinMetadata"
    (folder / "Windows.winmd").unlink()
    ship_winmd(env)
    fetched = []
    env.ctx.options["fetch"] = lambda url, *a: fetched.append(url)
    assert state(env, "winmetadata") is State.MISSING
    checks.fix(env.ctx, ["winmetadata"])
    assert (folder / "Windows.winmd").read_bytes() == GENERATED
    assert fetched == []
    comp = next(c for c in checks.components() if c.key == "winmetadata")
    assert comp.status(env.ctx) == Status(State.OK, "Windows.winmd, from the Wine build")


def test_the_third_party_file_is_offered_the_builds_own_as_an_update(env):
    ship_winmd(env)
    comp = next(c for c in checks.components() if c.key == "winmetadata")
    status = comp.status(env.ctx)
    assert status.state is State.OUTDATED and "third-party" in status.detail
    assert checks.fix(env.ctx, include_updates=False) == []     # never done unasked
    checks.fix(env.ctx, ["winmetadata"])                          # Update
    folder = env.prefix / "drive_c/windows/system32/WinMetadata"
    assert (folder / "Windows.winmd").read_bytes() == GENERATED
    assert state(env, "winmetadata") is State.OK


def test_without_a_shipped_file_the_pinned_download_is_still_used(env):
    folder = env.prefix / "drive_c/windows/system32/WinMetadata"
    (folder / "Windows.winmd").unlink()
    checks.fix(env.ctx, ["winmetadata"])
    assert (folder / "Windows.winmd").read_bytes() == WINMD
    assert state(env, "winmetadata") is State.OK
    assert any("downloaded" in line for line in env.log)


def test_two_metadata_folders_are_merged_into_one(env):
    """wine.inf makes winmetadata; the manager used to place its file in a
    second folder, WinMetadata, and Wine read only one of the two."""
    sys32 = env.prefix / "drive_c/windows/system32"
    wines = sys32 / "winmetadata"
    wines.mkdir()
    (wines / "windows.storage.winmd").write_bytes(b"wine's")
    assert state(env, "winmetadata") is State.BROKEN
    checks.fix(env.ctx, ["winmetadata"])
    assert [p.name for p in checks.metadata_folders(env.prefix)] == ["WinMetadata"]
    kept = sys32 / "WinMetadata"
    assert (kept / "Windows.winmd").read_bytes() == WINMD
    assert (kept / ".wine-shadowed" / "winmetadata" / "windows.storage.winmd").exists()
    assert state(env, "winmetadata") is State.OK


def test_the_file_goes_into_wines_own_folder_when_that_is_the_only_one(env):
    sys32 = env.prefix / "drive_c/windows/system32"
    (sys32 / "WinMetadata" / "Windows.winmd").unlink()
    (sys32 / "WinMetadata").rmdir()
    (sys32 / "winmetadata").mkdir()
    (sys32 / "winmetadata" / "windows.foundation.winmd").write_bytes(b"wine's")
    checks.fix(env.ctx, ["winmetadata"])
    assert [p.name for p in checks.metadata_folders(env.prefix)] == ["winmetadata"]
    assert (sys32 / "winmetadata" / "Windows.winmd").read_bytes() == WINMD
    assert (sys32 / "winmetadata" / ".wine-shadowed" / "windows.foundation.winmd").exists()
    assert state(env, "winmetadata") is State.OK


FACADES = {"System.Runtime.WindowsRuntime": b"MZ winrt", "System.Runtime.WindowsRuntime.UI.Xaml": b"MZ xaml"}
NDP48 = b"MZ ndp48"


@pytest.fixture
def facades(env, monkeypatch):
    """The facades row with a stand-in 7z: the first run takes the Windows 10
    package out of the installer, the second the two DLLs out of that."""
    monkeypatch.setattr(checks, "WINRT_FACADES", {n: sha(d) for n, d in FACADES.items()})
    monkeypatch.setattr(checks, "NDP48_SHA256", sha(NDP48))
    monkeypatch.setattr(checks, "NDP48_SIZE", len(NDP48))      # the download is size-checked (R83)
    monkeypatch.setattr(checks.shutil, "which", lambda name: f"/usr/bin/{name}")
    runs = []

    def seven_zip(argv, **_kw):
        runs.append(argv)
        out = Path(next(a for a in argv if a.startswith("-o"))[2:])
        out.mkdir(parents=True, exist_ok=True)
        if argv[-1] == checks.NDP48_WINDOWS10:
            assert Path(argv[-2]).read_bytes() == NDP48
            (out / checks.NDP48_WINDOWS10).write_bytes(b"MSCF")
        else:
            for name, data in FACADES.items():
                (out / f"{name.lower()}.dll").write_bytes(data)

    env.ctx.options["run"] = seven_zip
    for name in FACADES:
        checks.winrt_facade(env.prefix, name).unlink()
    env.runs = runs
    return env


def test_winrt_facades_come_from_winetricks_copy_of_the_dotnet_installer(facades):
    cached = Path(facades.ctx.options["base"]).parent / "cache" / "winetricks" / "dotnet48" / checks.NDP48
    cached.parent.mkdir(parents=True)
    cached.write_bytes(NDP48)
    assert state(facades, "winrt-facades") is State.MISSING
    checks.fix(facades.ctx, ["winrt-facades"])
    assert state(facades, "winrt-facades") is State.OK
    for name, data in FACADES.items():
        assert checks.winrt_facade(facades.prefix, name).read_bytes() == data
    assert len(facades.runs) == 2
    assert not list(facades.prefix.glob(".winrt-facades-*"))      # the 350 MB package is gone


def test_winrt_facades_download_the_installer_when_winetricks_has_none(facades):
    served = []

    def fetch(url, dest, progress, total):
        served.append(url)
        Path(dest).write_bytes(NDP48)

    facades.ctx.options["fetch"] = fetch
    checks.fix(facades.ctx, ["winrt-facades"])
    assert served == [checks.NDP48_URL]
    assert state(facades, "winrt-facades") is State.OK


def test_winrt_facades_refuse_files_that_are_not_the_tested_ones(facades, monkeypatch):
    cached = Path(facades.ctx.options["base"]).parent / "cache" / "winetricks" / "dotnet48" / checks.NDP48
    cached.parent.mkdir(parents=True)
    cached.write_bytes(NDP48)
    monkeypatch.setitem(checks.WINRT_FACADES, "System.Runtime.WindowsRuntime", "0" * 64)
    with pytest.raises(InstallError, match="not the file that was tested"):
        checks.WinRtFacadesCheck("winrt-facades", "", "").install(facades.ctx)
    assert not checks.winrt_facade(facades.prefix, "System.Runtime.WindowsRuntime").exists()


def test_winrt_facades_need_7z(facades, monkeypatch):
    monkeypatch.setattr(checks.shutil, "which", lambda name: None)
    with pytest.raises(InstallError, match="7z") as caught:
        checks.WinRtFacadesCheck("winrt-facades", "", "").install(facades.ctx)
    assert str(caught.value) == checks.hosttools.advice([checks.hosttools.SEVEN_ZIP])   # R9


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


def test_a_font_from_another_wine_is_removed_by_the_repair(env):
    reg = env.prefix / "system.reg"
    reg.write_text(reg.read_text().replace(
        '"Webdings (TrueType)"="webdings.ttf"\n',
        '"Webdings (TrueType)"="webdings.ttf"\n'
        '"Microsoft Yahei (TrueType)"="Z:\\\\usr\\\\share\\\\wine\\\\fonts\\\\msyh.ttf"\n'))
    assert state(env, "fonts") is State.BROKEN
    checks.fix(env.ctx, ["fonts"])
    assert state(env, "fonts") is State.OK
    assert "Yahei" not in reg.read_text()
    assert any("Microsoft Yahei" in line for line in env.log)


def test_every_font_file_is_registered_in_both_keys(env, monkeypatch):
    """R5: the old repair registered every file in windows\\Fonts in both
    64-bit keys, an extra font under its own name."""
    reg = env.prefix / "system.reg"
    win_key = "[Software\\\\Microsoft\\\\Windows\\\\CurrentVersion\\\\Fonts]"
    text = reg.read_text()
    head, _, rest = text.partition(win_key)
    rest = rest.replace('"Verdana (TrueType)"="verdana.ttf"\n', "", 1)
    reg.write_text(head + win_key + rest)
    (env.prefix / "drive_c/windows/Fonts/extra.ttf").write_bytes(b"ttf")
    assert state(env, "fonts") is State.BROKEN
    regfile_mod = checks.regfile
    monkeypatch.setattr(regfile_mod, "font_full_name", lambda path: "Extra Sans")
    checks.fix(env.ctx, ["fonts"])
    assert state(env, "fonts") is State.OK
    for key in regfile_mod.FONT_KEYS_64:
        values = regfile_mod.read_values(reg, key)
        assert values['"Extra Sans (TrueType)"'].strip() == '"Extra Sans (TrueType)"="extra.ttf"'
        assert '"Verdana (TrueType)"' in values


def test_a_font_whose_name_the_host_holds_counts_as_registered(env, tmp_path, monkeypatch):
    """Wine registers the host's own fonts in both keys; a host Comic Sans MS
    saved as ComicSansMS.ttf holds the name, so the prefix's comic.ttf cannot
    be registered beside it. That is not a fault (seen on a real install)."""
    host = tmp_path / "host-fonts" / "ExtraSans.ttf"
    host.parent.mkdir()
    host.write_bytes(b"ttf")
    reg = env.prefix / "system.reg"
    zpath = "Z:" + str(host).replace("/", "\\\\")
    text = reg.read_text()
    for key in checks.regfile.FONT_KEYS_64:
        head, sep, rest = text.partition(f"[{key}]")
        line, nl, rest = rest.partition("\n")
        text = head + sep + line + nl + f'"Extra Sans (TrueType)"="{zpath}"\n' + rest
    reg.write_text(text)
    (env.prefix / "drive_c/windows/Fonts/extra.ttf").write_bytes(b"ttf")
    monkeypatch.setattr(checks.regfile, "font_full_name", lambda path: "Extra Sans")
    assert state(env, "fonts") is State.OK
    host.unlink()
    assert state(env, "fonts") is State.BROKEN


def test_another_wines_external_fonts_are_removed(env):
    """R5: the user's External Fonts entries from another Wine go too."""
    user = env.prefix / "user.reg"
    user.write_text(user.read_text() + "\n[Software\\\\Wine\\\\Fonts\\\\External Fonts] 1700000000\n"
                    '"Webdings (TrueType)"="Z:\\\\opt\\\\old-wine\\\\share\\\\wine\\\\fonts\\\\webdings.ttf"\n'
                    '"Host Font (TrueType)"="Z:\\\\usr\\\\share\\\\fonts\\\\host.ttf"\n')
    assert state(env, "fonts") is State.BROKEN
    checks.fix(env.ctx, ["fonts"])
    assert state(env, "fonts") is State.OK
    text = user.read_text()
    assert "old-wine" not in text and "host.ttf" in text


def test_nothing_is_changed_while_something_runs(env, monkeypatch):
    monkeypatch.setattr(liveness, "scan", lambda _p: Busy())
    (env.app / "aol-loader.dll").write_bytes(b"1.0.1")
    with pytest.raises(InstallError, match="running"):
        checks.fix(env.ctx, ["loader"])
    assert (env.app / "aol-loader.dll").read_bytes() == b"1.0.1"


class FakeWine:
    """Records the Wine programs run; each winetricks verb succeeds, or fails
    the given number of times first, and can change the prefix as it would."""

    def __init__(self, fails=0, effect=None):
        self.argv: list[list[str]] = []
        self.fails = fails
        self.effect = effect or (lambda verb: None)

    def __call__(self, argv, **kw):
        self.argv.append(argv)
        rc = 0
        if argv[0] == "bash":
            if self.fails:
                self.fails -= 1
                rc = 1
            else:
                self.effect(argv[-1])
        return type("R", (), {"returncode": rc})()

    def verbs(self):
        return [a[2:] for a in self.argv if a[0] == "bash"]


def test_dotnet_runs_the_pinned_winetricks_without_force(env):
    clr = env.prefix / "drive_c/windows/Microsoft.NET/Framework64/v4.0.30319/clr.dll"
    clr.unlink()
    sysreg = env.prefix / "system.reg"

    def dotnet(verb):                        # what the real verb does, Windows 7 included
        clr.write_bytes(b"MZ microsoft")
        sysreg.write_text(sysreg.read_text().replace('"Microsoft Windows 11"', '"Microsoft Windows 7"')
                          .replace('"CurrentBuild"="22000"', '"CurrentBuild"="7601"'))

    wine = FakeWine(effect=dotnet)
    env.ctx.options["run"] = wine
    checks.fix(env.ctx, ["dotnet48"])
    assert wine.verbs() == [["--unattended", "--no-isolate", "--optout", "dotnet48"]]
    assert not any("winecfg" in a for a in wine.argv)       # written, not run
    assert state(env, "winver") is State.OK
    assert '"winemenubuilder.exe"=""' in (env.prefix / "user.reg").read_text()
    assert state(env, "dotnet48") is State.OK


def test_a_failed_verb_is_retried_once_then_reported(env):
    (env.prefix / "drive_c/windows/Microsoft.NET/Framework64/v4.0.30319/clr.dll").unlink()
    wine = FakeWine(fails=5)
    env.ctx.options["run"] = wine
    with pytest.raises(InstallError, match="failed twice"):
        checks.fix(env.ctx, ["dotnet48"])
    assert wine.verbs() == [["--unattended", "--no-isolate", "--optout", "dotnet48"]] * 2


def test_a_verb_that_failed_twice_but_installed_counts_as_done(env):
    """R2: winetricks reports failure, but what the verb installs is there
    (Microsoft's clr.dll): the old installer went on, and so does the manager."""
    clr = env.prefix / "drive_c/windows/Microsoft.NET/Framework64/v4.0.30319/clr.dll"
    clr.unlink()

    class InstallsButFails(FakeWine):
        def __call__(self, argv, **kw):
            if argv[0] == "bash":
                clr.write_bytes(b"MZ microsoft")
            return super().__call__(argv, **kw)

    wine = InstallsButFails(fails=5)
    env.ctx.options["run"] = wine
    checks.fix(env.ctx, ["dotnet48"])
    assert len(wine.verbs()) == 1               # O5: there after the first failure, no second run
    assert state(env, "dotnet48") is State.OK
    assert any("what it installs is there" in line for line in env.log)


def test_a_stray_upper_case_temp_folder_is_folded_back(env):
    windows = env.prefix / "drive_c" / "windows"
    (windows / "Temp").mkdir()
    (windows / "Temp" / "left.reg").write_text("x")
    clr = env.prefix / "drive_c/windows/Microsoft.NET/Framework64/v4.0.30319/clr.dll"
    clr.unlink()
    env.ctx.options["run"] = FakeWine(effect=lambda verb: clr.write_bytes(b"MZ microsoft"))
    checks.fix(env.ctx, ["dotnet48"])
    assert not (windows / "Temp").exists() and (windows / "temp" / "left.reg").exists()


def test_fix_everything_waits_for_wine_first(env):
    (env.prefix / "Affinity-on-Linux-Wine").unlink()
    (env.prefix / "drive_c/windows/Microsoft.NET/Framework64/v4.0.30319/clr.dll").unlink()
    wine = FakeWine()
    env.ctx.options["run"] = wine
    # Wine itself cannot be fetched in this test catalog (a dummy URL), so
    # fixing everything fails at Wine and never reaches .NET.
    with pytest.raises((InstallError, KeyError)):
        checks.fix(env.ctx)
    assert wine.verbs() == []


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


# ── Wine ─────────────────────────────────────────────────────────────────────

@pytest.fixture
def wine_env(env, tmp_path):
    """Two revisions of 11.22 in the catalog, as real (tiny) archives, and a
    wineboot that does what the real one does to WinMetadata."""
    served = {}

    def build(ident, rev, recommended):
        data = tar_of("w", {"bin/wine": b"#!wine " + ident.encode(), "bin/wineserver": b"#!ws"})
        url = f"https://e.org/{ident}.tar.xz"
        served[url] = data
        return {"id": ident, "version": "11.22", "revision": rev, "recommended": recommended,
                "url": url, "sha256": sha(data), "size": len(data), "top": "w"}

    old = env.ctx.options["catalog"]
    cat = catalog.parse({"schema": 1, "wine": [build("11.22-r3", 3, True), build("11.22-r2", 2, False)],
                         "pieces": {}})
    object.__setattr__(cat, "pieces", old.pieces)
    calls = []

    def run(argv, **kw):
        calls.append(argv)
        if argv[1:] == ["wineboot", "-u"]:
            (env.prefix / "drive_c/windows/system32/WinMetadata/windows.foundation.winmd").write_bytes(b"w")

    inner = env.ctx.options["fetch"]

    def fetch(url, dest, progress, total):
        if url in served:
            Path(dest).write_bytes(served[url])
            if progress:
                progress(len(served[url]), total)
        else:
            inner(url, dest, progress, total)

    env.ctx.options.update(catalog=cat, run=run, fetch=fetch)
    env.calls = calls
    env.store_wine = tmp_path / "base" / "Store" / "wine"
    return env


def test_a_missing_wine_link_is_made_to_the_shared_build(wine_env):
    env = wine_env
    (env.prefix / "Affinity-on-Linux-Wine").unlink()
    checks.fix(env.ctx, ["wine"])
    link = env.prefix / "Affinity-on-Linux-Wine"
    assert link.resolve() == (env.store_wine / "11.22-r3").resolve()
    assert [a[1:] for a in env.calls] == [["wineboot", "-u"], ["-w"]]
    winmd = env.prefix / "drive_c/windows/system32/WinMetadata"
    assert (winmd / ".wine-shadowed/windows.foundation.winmd").exists()
    assert state(env, "winmetadata") is State.OK


def test_wineboot_making_its_own_folder_is_merged_after_an_update(wine_env):
    """A wineboot whose winmetadata lands beside the manager's WinMetadata
    (Python's mkdir is case-sensitive; Wine's lookup is not)."""
    env = wine_env

    def run(argv, **kw):
        env.calls.append(argv)
        if argv[1:] == ["wineboot", "-u"]:
            wines = env.prefix / "drive_c/windows/system32/winmetadata"
            wines.mkdir(exist_ok=True)
            (wines / "windows.foundation.winmd").write_bytes(b"w")
    env.ctx.options["run"] = run
    (env.prefix / "Affinity-on-Linux-Wine").unlink()
    checks.fix(env.ctx, ["wine"])
    assert [p.name for p in checks.metadata_folders(env.prefix)] == ["WinMetadata"]
    assert state(env, "winmetadata") is State.OK


def test_an_older_revision_is_updated_in_place(wine_env, tmp_path):
    env = wine_env
    r2 = env.store_wine / "11.22-r2"
    (r2 / "bin").mkdir(parents=True)
    (r2 / "bin" / "wine").write_text("#!")
    link = env.prefix / "Affinity-on-Linux-Wine"
    link.unlink()
    link.symlink_to(r2)
    assert state(env, "wine") is State.OUTDATED
    checks.fix(env.ctx, ["wine"])
    assert link.resolve().name == "11.22-r3" and state(env, "wine") is State.OK


def test_the_old_link_name_is_kept(wine_env, tmp_path):
    env = wine_env
    own = tmp_path / "own" / "ElementalWarrior-wine-11.22"
    (own / "bin").mkdir(parents=True)
    (own / "bin" / "wine").write_text("#!")
    (env.prefix / "Affinity-on-Linux-Wine").unlink()
    (env.prefix / "ElementalWarriorWine").symlink_to(own)
    checks.fix(env.ctx, ["wine"])                      # an unlisted 11.22: same version, in place
    assert (env.prefix / "ElementalWarriorWine").resolve().name == "11.22-r3"
    assert not (env.prefix / "Affinity-on-Linux-Wine").exists()
    assert (own / "bin" / "wine").exists()            # the old copy is left for Clean


def test_a_different_wine_version_is_left_to_clone(wine_env, tmp_path):
    env = wine_env
    own = tmp_path / "own" / "ElementalWarrior-wine-10.10"
    (own / "bin").mkdir(parents=True)
    (own / "bin" / "wine").write_text("#!")
    link = env.prefix / "Affinity-on-Linux-Wine"
    link.unlink()
    link.symlink_to(own)
    with pytest.raises(InstallError, match="Change Wine"):
        checks.fix(env.ctx, ["wine"])
    assert link.resolve() == own.resolve() and env.calls == []


def test_a_wine_folder_in_place_of_the_link_is_left_alone(wine_env):
    env = wine_env
    link = env.prefix / "Affinity-on-Linux-Wine"
    link.unlink()
    link.mkdir()                                       # no bin/wine: MISSING-ish, but a real folder
    with pytest.raises(InstallError, match="not a link"):
        checks.fix(env.ctx, ["wine"])
    assert link.is_dir() and not link.is_symlink()


def test_a_lost_link_in_an_old_installer_prefix_gets_the_old_name(wine_env):
    env = wine_env
    (env.prefix / "Affinity-on-Linux-Wine").unlink()
    (env.prefix / "ElementalWarrior-wine-11.22" / "bin").mkdir(parents=True)
    checks.fix(env.ctx, ["wine"])
    assert (env.prefix / "ElementalWarriorWine").resolve().name == "11.22-r3"
    assert not (env.prefix / "Affinity-on-Linux-Wine").exists()


def test_an_own_copy_of_a_listed_build_is_offered_for_sharing(wine_env, tmp_path):
    env = wine_env
    own = tmp_path / "own" / "ElementalWarrior-wine-11.22"
    (own / "bin").mkdir(parents=True)
    (own / "bin" / "wine").write_bytes(b"#!wine 11.22-r3")
    (own / "lib/wine/x86_64-unix").mkdir(parents=True)
    (own / "lib/wine/x86_64-unix/ntdll.so").write_bytes(b"r3")
    cat = env.ctx.options["catalog"]
    object.__setattr__(cat.wine[0], "fingerprint", {"lib/wine/x86_64-unix/ntdll.so": sha(b"r3")})
    (env.prefix / "Affinity-on-Linux-Wine").unlink()
    (env.prefix / "ElementalWarriorWine").symlink_to(own)
    comp = next(c for c in checks.components() if c.key == "wine")
    st = comp.status(env.ctx)
    assert st.state is State.OUTDATED and comp.action_label(st) == "Share"
    checks.fix(env.ctx, ["wine"])
    assert (env.prefix / "ElementalWarriorWine").resolve().name == "11.22-r3"
    assert env.calls == []                      # the same build: no wineboot
    assert (own / "bin" / "wine").exists()       # left for Clean
    assert comp.status(env.ctx).state is State.OK


def test_edge_update_is_switched_off_where_wine_keeps_the_services(env):
    reg = env.prefix / "system.reg"
    reg.write_text(reg.read_text() + "\n[System\\\\ControlSet001\\\\Services\\\\edgeupdate] 1\n"
                   '"Start"=dword:00000002\n"Type"=dword:00000010\n')
    (env.prefix / "user.reg").write_text((env.prefix / "user.reg").read_text().replace('"Version"="win7"\n', ""))
    env.ctx.options["run"] = FakeWine()
    checks.fix(env.ctx, ["webview2"])
    from affinity_manager import regfile
    values = regfile.read_values(reg, r"System\\ControlSet001\\Services\\edgeupdate")
    assert values['"Start"'].strip() == '"Start"=dword:00000004'
    assert any("edgeupdate service" in line for line in env.log)


def test_webview2_without_its_windows_7_setting_is_repaired_without_wine(env):
    reg = env.prefix / "user.reg"
    reg.write_text(reg.read_text().replace('"Version"="win7"\n', ""))
    assert state(env, "webview2") is State.BROKEN
    wine = FakeWine()
    env.ctx.options["run"] = wine
    checks.fix(env.ctx, ["webview2"])
    assert '"Version"="win7"' in reg.read_text() and wine.argv == []
    assert state(env, "webview2") is State.OK


def test_windows_11_is_written_as_winecfg_writes_it(env):
    """The values `winecfg -v win11` changes, measured on Wine 11.22 from the
    Windows 7 that dotnet48 leaves; both views of the key and the service pack."""
    sysreg = env.prefix / "system.reg"
    sysreg.write_text(sysreg.read_text().replace('"Microsoft Windows 11"', '"Microsoft Windows 7"')
                      .replace('"CurrentBuild"="22000"', '"CurrentBuild"="7601"')
                      .replace('"CSDVersion"=dword:00000000', '"CSDVersion"=dword:00000100'))
    assert state(env, "winver") is State.BROKEN
    env.ctx.options["run"] = FakeWine()
    checks.fix(env.ctx, ["winver"])
    assert state(env, "winver") is State.OK
    from affinity_manager import regfile
    for key in checks.WIN11_KEYS:
        values = {n: e.rstrip("\n") for n, e in regfile.read_values(sysreg, key).items()}
        assert values['"CurrentVersion"'] == '"CurrentVersion"="6.3"'
        assert values['"CurrentMajorVersionNumber"'] == '"CurrentMajorVersionNumber"=dword:0000000a'
        assert values['"UBR"'] == '"UBR"=dword:0000024c'
    control = regfile.read_values(sysreg, checks.WIN11_CONTROL_KEY)
    assert control['"CSDVersion"'].rstrip("\n") == '"CSDVersion"=dword:00000000'


def test_a_new_install_takes_the_chosen_wine_build(wine_env):
    env = wine_env
    (env.prefix / "Affinity-on-Linux-Wine").unlink()
    env.ctx.options["wine_build"] = "11.22-r2"
    steps = []
    checks.install_new(env.ctx, on_step=lambda c, what: steps.append((c.key, what)))
    assert (env.prefix / "Affinity-on-Linux-Wine").resolve() == (env.store_wine / "11.22-r2").resolve()
    assert steps == [("wine", "start"), ("wine", "check"), ("wine", "done")]


def test_a_wine_build_not_listed_is_refused(wine_env):
    (wine_env.prefix / "Affinity-on-Linux-Wine").unlink()
    wine_env.ctx.options["wine_build"] = "9.0-r1"
    with pytest.raises(InstallError, match="not in this manager's list"):
        checks.install_new(wine_env.ctx)


def test_a_new_install_leaves_out_what_was_switched_off(env):
    user = env.prefix / "user.reg"
    user.write_text(user.read_text().replace('"Version"="win7"', ''))
    assert state(env, "webview2") is State.BROKEN
    env.ctx.options["run"] = FakeWine()
    assert checks.install_new(env.ctx, skip={"webview2"}) == []
    assert state(env, "webview2") is State.BROKEN


def test_a_new_install_without_affinity_is_not_finished(env):
    (env.prefix / "drive_c/Program Files/Affinity/Affinity/Affinity.exe").unlink()
    env.ctx.options["run"] = FakeWine()
    env.ctx.options["affinity_installer"] = env.prefix / "missing-setup.exe"
    with pytest.raises(InstallError):
        checks.install_new(env.ctx)


def test_update_all_passes_a_row_it_cannot_fix_and_does_the_rest(wine_env, tmp_path):
    """A Wine version change is Change Wine's: Update all leaves it and carries on."""
    env = wine_env
    own = tmp_path / "own" / "ElementalWarrior-wine-10.10"
    (own / "bin").mkdir(parents=True)
    (own / "bin" / "wine").write_text("#!")
    link = env.prefix / "Affinity-on-Linux-Wine"
    link.unlink()
    link.symlink_to(own)
    wine = next(c for c in checks.components() if c.key == "wine")
    st = wine.status(env.ctx)
    assert st.state is State.OUTDATED and not st.action and "Change Wine" in st.detail
    (env.app / "aol-loader.dll").write_bytes(b"old")
    done = checks.fix(env.ctx)
    assert [c.key for c, _, _ in done] == ["loader"]
    assert link.resolve() == own.resolve()


def test_a_new_install_sizes_the_interface_from_the_desktop_scale(env):
    from affinity_manager import regfile
    env.ctx.options["desktop_scale"] = 1.5
    checks.install_new(env.ctx)
    reg = env.prefix / "user.reg"
    for key in checks.DPI_KEYS:
        assert regfile.read_values(reg, key)['"LogPixels"'].strip() == '"LogPixels"=dword:00000090'
    dpi = next(c for c in checks.components() if c.key == "dpi")
    assert dpi.status(env.ctx).detail == "interface at 150%, as the desktop"
    assert any("150%" in line for line in env.log)


def _dpi(env):
    return next(c for c in checks.components() if c.key == "dpi")


def test_a_size_unlike_the_desktops_is_advice_with_match_desktop_first(env):
    """Decision 14: one click matches the desktop; never a problem, never in
    Update all."""
    from affinity_manager import regfile
    for key in checks.DPI_KEYS:
        regfile.set_values(env.prefix / "user.reg", key, {'"LogPixels"': '"LogPixels"=dword:00000060'})
    env.ctx.options["desktop_scale"] = 1.5
    st = _dpi(env).status(env.ctx)
    assert st.state is State.OK and st.advice == "Differs"
    assert st.detail == "interface at 100%; the desktop is at 150%"
    choices = _dpi(env).choices(st)
    primary = [c for c in choices if c.primary]
    assert [c.label for c in primary] == ["Match desktop (150%)"] and primary[0].payload == 144
    assert [c.label for c in choices if c.checked] == ["100%"]
    assert "dpi" not in checks.fix(env.ctx, None)        # Update all leaves it alone


def test_choosing_a_size_writes_it_and_quiets_the_advice(env):
    env.ctx.options["desktop_scale"] = 1.5
    notes = checks.choose(env.ctx, "dpi", "size", 120)
    assert "125%" in notes[0]
    st = _dpi(env).status(env.ctx)
    assert st.detail == "interface at 125%, chosen here" and not st.advice
    assert not any(c.primary for c in _dpi(env).choices(st))
    checks.choose(env.ctx, "dpi", "match", 144)
    assert _dpi(env).status(env.ctx).detail == "interface at 150%, as the desktop"


def test_without_a_desktop_scale_it_only_reports(env):
    st = _dpi(env).status(env.ctx)
    assert not st.advice and st.values["desktop"] is None
    assert not any(c.key == "match" for c in _dpi(env).choices(st))


def test_an_odd_renderer_offers_no_button_and_update_all_passes_it(env):
    reg = env.prefix / "user.reg"
    reg.write_text(reg.read_text().replace('"renderer"="vulkan"', '"renderer"="gdi"'))
    st = next(c for c in checks.components() if c.key == "renderer").status(env.ctx)
    assert st.state is State.BROKEN and not st.action and "Change renderer" in st.detail
    checks.fix(env.ctx, None)                                  # passes it, does not fail
    with pytest.raises(checks.InstallError, match="Change renderer"):
        checks.fix(env.ctx, ["renderer"])


def _renderer():
    return next(c for c in checks.components() if c.key == "renderer")


def test_the_renderer_is_chosen_from_vulkan_or_opengl(env):
    """Decision 13: Vulkan or OpenGL; GDI is not offered, and an odd value is
    put right by choosing one."""
    reg = env.prefix / "user.reg"
    reg.write_text(reg.read_text().replace('"renderer"="vulkan"', '"renderer"="gdi"'))
    st = _renderer().status(env.ctx)
    assert [(c.label, c.checked) for c in _renderer().choices(st)] == [
        ("Vulkan (recommended)", False), ("OpenGL", False)]
    notes = checks.choose(env.ctx, "renderer", "renderer", "gl")
    assert notes[0].startswith("Wine's renderer is now OpenGL.")
    st = _renderer().status(env.ctx)
    assert st.detail == "OpenGL (chosen)"
    assert [c.label for c in _renderer().choices(st) if c.checked] == ["OpenGL"]
    with pytest.raises(InstallError):
        checks.choose(env.ctx, "renderer", "renderer", "gdi")


def test_a_build_in_a_store_under_another_base_counts_as_shared(wine_env, tmp_path):
    env = wine_env
    other = tmp_path / "other-base" / "Store" / "wine" / "11.22-r3"
    (other / "bin").mkdir(parents=True)
    (other / "bin" / "wine").write_bytes(b"#!wine 11.22-r3")
    (other / store.MARKER).write_text('{"kind": "wine", "id": "11.22-r3", "sha256": "x"}\n')
    link = env.prefix / "Affinity-on-Linux-Wine"
    link.unlink()
    link.symlink_to(other)
    comp = next(c for c in checks.components() if c.key == "wine")
    st = comp.status(env.ctx)
    assert st.state is State.OK and "shared" in st.detail and comp.action_label(st) is None
    # Without the marker it is somebody's own folder of that name, not a store build.
    (other / store.MARKER).unlink()
    assert store.linked_build(env.prefix) is None


def test_downloads_report_whole_percents_and_clear_the_note(env):
    from affinity_manager.setup.engine import download_note
    shown = []
    env.ctx.note = shown.append
    progress = download_note(env.ctx, "Affinity")
    total = 650 << 20
    for done in range(0, total + 1, 1 << 20):            # every megabyte, as the loop reports
        progress(done, total)
    assert len(shown) == 101 and shown[-1] == "Downloading Affinity: 650 of 650 MB"
    progress(5, 0)                                       # no length from the server: nothing
    assert len(shown) == 101


def test_a_store_download_is_shown_and_then_cleared(wine_env):
    env = wine_env
    shown = []
    env.ctx.note = shown.append
    (env.prefix / "Affinity-on-Linux-Wine").unlink()
    checks.fix(env.ctx, ["wine"])
    assert any(s.startswith("Downloading AoL-Manager-Wine-11.22-r3:") for s in shown) and shown[-1] == ""


# ── Change Wine (decision 17) ────────────────────────────────────────────────

@pytest.fixture
def three_wines(wine_env):
    """wine_env, plus AoL-Manager-Wine-11.21-r6: another version, to change to."""
    env = wine_env
    data = tar_of("w", {"bin/wine": b"#!wine 11.21-r6", "bin/wineserver": b"#!ws"})
    url = "https://e.org/11.21-r6.tar.xz"
    old = env.ctx.options["catalog"]
    entry = {"id": "11.21-r6", "version": "11.21", "revision": 6, "url": url,
             "sha256": sha(data), "size": len(data), "top": "w"}
    raw = [{"id": w.id, "version": w.version, "revision": w.revision, "recommended": w.recommended,
            "url": w.url, "sha256": w.sha256, "size": w.size, "top": w.top} for w in old.wine]
    cat = catalog.parse({"schema": 1, "wine": [*raw, entry], "pieces": {}})
    object.__setattr__(cat, "pieces", old.pieces)
    inner = env.ctx.options["fetch"]

    def fetch(u, dest, progress, total):
        if u == url:
            Path(dest).write_bytes(data)
        else:
            inner(u, dest, progress, total)

    env.ctx.options.update(catalog=cat, fetch=fetch)
    return env


def _wine(env):
    return next(c for c in checks.components() if c.key == "wine")


def test_change_wine_lists_the_table_with_the_current_build_ticked(three_wines):
    env = three_wines
    st = _wine(env).status(env.ctx)
    choices = _wine(env).choices(st)
    assert [c.label for c in choices] == ["AoL-Manager-Wine-11.22-r3, recommended", "AoL-Manager-Wine-11.22-r2", "AoL-Manager-Wine-11.21-r6"]
    assert [c.checked for c in choices] == [True, False, False]
    assert not choices[0].enabled
    assert [c.payload["kind"] for c in choices] == ["same", "version", "version"]   # older revision too
    assert _wine(env).choices_label(st) == "Change Wine"


def test_changing_wine_repoints_runs_wineboot_and_offers_undo(three_wines):
    env = three_wines
    link = env.prefix / "Affinity-on-Linux-Wine"
    first = link.resolve()
    notes = checks.choose(env.ctx, "wine", "build", {"id": "11.21-r6"})
    assert link.resolve() == (env.store_wine / "11.21-r6").resolve()
    assert ["wineboot", "-u"] in [a[1:] for a in env.calls]
    assert notes[0] == "Wine changed from 11.22-r3 to 11.21-r6."
    assert first.is_dir()                                # kept for Undo, until Clean
    st = _wine(env).status(env.ctx)
    assert st.state is State.OK and st.values["previous"] == "11.22-r3"
    undo = [c for c in _wine(env).choices(st) if c.key == "undo"]
    assert [c.label for c in undo] == ["Undo: back to AoL-Manager-Wine-11.22-r3"]
    notes = checks.choose(env.ctx, "wine", "undo", undo[0].payload)
    assert link.resolve() == first.resolve() and notes[0].startswith("Back to AoL-Manager-Wine-11.22-r3")
    assert _wine(env).status(env.ctx).values["previous"] == "11.21-r6"   # Undo undoes the Undo


def test_undo_wine_puts_back_the_metadata_the_build_ships(three_wines):
    """The build changed to ships no Windows.winmd, so the third-party copy
    goes in; going back to a build that ships its own must take that one
    again, not leave the copy offered as an update."""
    env = three_wines
    ship_winmd(env)                                      # 11.22-r3 ships its own
    checks.fix(env.ctx, ["winmetadata"])
    assert state(env, "winmetadata") is State.OK
    checks.choose(env.ctx, "wine", "build", {"id": "11.21-r6"})
    assert state(env, "winmetadata") is State.OK         # the change put the copy in
    notes = checks.choose(env.ctx, "wine", "undo", None)
    comp = next(c for c in checks.components() if c.key == "winmetadata")
    assert comp.status(env.ctx) == Status(State.OK, "Windows.winmd, from the Wine build")
    assert "WinRT metadata" in notes[-1]


def test_a_newer_revision_is_a_revision_change(three_wines):
    env = three_wines
    checks.choose(env.ctx, "wine", "build", {"id": "11.22-r2"})
    st = _wine(env).status(env.ctx)
    assert st.state is State.OUTDATED and st.available == "AoL-Manager-Wine-11.22-r3"     # Update available
    kinds = {c.payload["id"]: c.payload["kind"] for c in _wine(env).choices(st) if c.key == "build"}
    assert kinds == {"11.22-r3": "revision", "11.22-r2": "same", "11.21-r6": "version"}


def test_a_build_under_test_says_so_where_it_is_offered(wine_env):
    env = wine_env
    old = env.ctx.options["catalog"]
    raw = [{"id": w.id, "version": w.version, "revision": w.revision, "recommended": w.recommended,
            "url": w.url, "sha256": w.sha256, "size": w.size, "top": w.top} for w in old.wine]
    trial = dict(raw[0], id="11.22-r4", revision=4, recommended=False, testing=True)
    cat = catalog.parse({"schema": 1, "wine": [*raw, trial], "pieces": {}})
    object.__setattr__(cat, "pieces", old.pieces)
    env.ctx.options["catalog"] = cat
    link = env.prefix / "Affinity-on-Linux-Wine"
    assert link.resolve() == (env.store_wine / "11.22-r3").resolve()     # the fixture's
    st = _wine(env).status(env.ctx)
    assert st.state is State.OUTDATED and st.available == "AoL-Manager-Wine-11.22-r4, for testing"
    labels = [c.label for c in _wine(env).choices(st) if c.key == "build"]
    assert labels == ["AoL-Manager-Wine-11.22-r4, for testing", "AoL-Manager-Wine-11.22-r3, recommended", "AoL-Manager-Wine-11.22-r2"]


def test_undo_fetches_the_build_again_when_clean_removed_it(three_wines):
    env = three_wines
    link = env.prefix / "Affinity-on-Linux-Wine"
    checks.choose(env.ctx, "wine", "build", {"id": "11.21-r6"})
    store.remove_wine("11.22-r3", [], base=env.ctx.options["base"])
    assert not (env.store_wine / "11.22-r3").exists()
    checks.choose(env.ctx, "wine", "undo", None)
    assert link.resolve() == (env.store_wine / "11.22-r3").resolve()
    assert (link / "bin" / "wine").read_bytes() == b"#!wine 11.22-r3"


def test_change_wine_refuses_a_folder_and_a_running_prefix(three_wines, monkeypatch):
    env = three_wines
    link = env.prefix / "Affinity-on-Linux-Wine"
    target = link.resolve()
    link.unlink()
    link.mkdir()
    assert _wine(env).choices(_wine(env).status(env.ctx)) == []
    with pytest.raises(InstallError, match="not a link"):
        checks.choose(env.ctx, "wine", "build", {"id": "11.21-r6"})
    link.rmdir()
    link.symlink_to(target)

    class Busy:
        state = "running"

        def summary(self):
            return "Affinity is running"

    monkeypatch.setattr(liveness, "scan", lambda _p: Busy())
    with pytest.raises(InstallError):
        checks.choose(env.ctx, "wine", "build", {"id": "11.21-r6"})
    assert link.resolve() == target


def test_an_affinity_started_during_a_verb_is_not_ended(env, monkeypatch):
    """Started from the menu while winetricks ran: the retry would have run
    wineserver -k on it. The step stops and says so instead."""
    (env.prefix / "drive_c/windows/Microsoft.NET/Framework64/v4.0.30319/clr.dll").unlink()
    wine = FakeWine(fails=1)
    real_call = wine.__call__

    def call(argv, **kw):
        result = real_call(argv, **kw)
        if argv[0] == "bash":
            monkeypatch.setattr(liveness, "scan", lambda _p: Busy())
        return result
    env.ctx.options["run"] = call
    with pytest.raises(InstallError, match="started in this prefix"):
        checks.fix(env.ctx, ["dotnet48"])
    first_verb = next(i for i, a in enumerate(wine.argv) if a[0] == "bash")
    assert not any(a[-1] == "-k" for a in wine.argv[first_verb:])
    assert len(wine.verbs()) == 1                       # no retry either


def test_the_launcher_comes_out_of_the_loaders_release(env):
    """Installing the launcher alone unpacks the loader's release, once, in
    the loader's folder of the store; the loader then needs no second copy."""
    (env.app / "affinity-on-linux.exe").unlink()
    assert state(env, "launcher") is State.MISSING
    checks.fix(env.ctx, ["launcher"])
    assert (env.app / "affinity-on-linux.exe").read_bytes() == LAUNCHER
    kinds = sorted(d.name for d in (env.ctx.options["base"] / "Store").iterdir())
    assert "launcher" not in kinds and "loader" in kinds
    assert state(env, "launcher") is State.OK


def test_an_earlier_launcher_build_is_offered_the_update(env):
    (env.app / "affinity-on-linux.exe").write_bytes(b"MZ built with mcs, no version")
    comp = next(c for c in checks.components() if c.key == "launcher")
    st = comp.status(env.ctx)
    assert st.state is State.OUTDATED and "an earlier build" in st.detail


def test_change_wine_lists_the_newest_first_whatever_the_catalog_order():
    # The catalog had 11.22-r4, 12.0-rc1-r3, 12.0-rc1-r2, 11.22-r3, 11.21-r6,
    # and an 11.21 was picked where a 12 was meant (2026-12-07).
    wine = next(c for c in checks.components() if c.key == "wine")
    st = Status(State.OK, "AoL-Manager-Wine-11.22-r4", values={
        "changeable": True, "current": "11.22-r4", "previous": None,
        "builds": [("11.22-r4", "11.22", 4, True, False), ("12.0-rc1-r3", "12.0-rc1", 3, False, False),
                   ("12.0-rc1-r2", "12.0-rc1", 2, False, False), ("11.22-r3", "11.22", 3, False, False),
                   ("11.21-r6", "11.21", 6, False, False)]})
    assert [c.payload["id"] for c in wine.choices(st)] == [
        "12.0-rc1-r3", "12.0-rc1-r2", "11.22-r4", "11.22-r3", "11.21-r6"]


def test_the_wine_target_of_a_dangling_link_is_the_build_it_named(wine_env, tmp_path):
    # R82: a dangling link was repaired to the recommended build.
    env = wine_env
    link = env.prefix / "Affinity-on-Linux-Wine"
    link.unlink()
    link.symlink_to(env.store_wine / "11.21-r9")                 # gone, and not listed
    with pytest.raises(checks.InstallError, match="version change"):
        checks.WineCheck("wine", "Wine", "")._target(env.ctx)
    link.unlink()
    link.symlink_to(env.store_wine / "11.22-r2")                 # gone, listed
    assert checks.WineCheck("wine", "Wine", "")._target(env.ctx).id == "11.22-r3"


@pytest.mark.parametrize("name, expect", [
    ("ElementalWarrior-wine-11.22-r9", "newer than any revision"),
    ("wine-12.0-rc1-r5", "version change"),                    # no 12.0-rc1 in this list
])
def test_the_wine_target_never_downgrades_and_reads_an_rc(wine_env, tmp_path, name, expect):
    env = wine_env
    own = tmp_path / "own" / name
    (own / "bin").mkdir(parents=True)
    (own / "bin" / "wine").write_text("#!")
    link = env.prefix / "Affinity-on-Linux-Wine"
    link.unlink()
    link.symlink_to(own)
    with pytest.raises(checks.InstallError, match=expect):
        checks.WineCheck("wine", "Wine", "")._target(env.ctx)


def test_an_rc_folder_name_is_read_as_its_rc_version():
    # R82: the regex gave "12.0" for "12.0-rc1-r5", so an RC build raised.
    cat = catalog.load()
    rcs = [w for w in cat.wine if w.version == "12.0-rc2"]
    assert rcs
    got = checks.WineCheck._same_version(cat, "wine-12.0-rc2-r0", cat.recommended_wine())
    assert got.version == "12.0-rc2" and got.revision == max(w.revision for w in rcs)


def test_dotnet_that_reports_an_error_but_is_installed_counts_as_done(env):
    """O5: dotnet48's setup can fail after .NET is in; that is done, with no
    second four-minute run. A verb whose work is not there is still retried."""
    clr = env.prefix / "drive_c/windows/Microsoft.NET/Framework64/v4.0.30319/clr.dll"
    clr.unlink()
    class InstalledThenFails(FakeWine):
        def __call__(self, argv, **kw):
            if argv[0] == "bash":
                clr.write_bytes(b"MZ microsoft")
            return super().__call__(argv, **kw)

    wine = InstalledThenFails(fails=5)
    env.ctx.options["run"] = wine
    checks.fix(env.ctx, ["dotnet48"])
    assert len(wine.verbs()) == 1
    assert state(env, "dotnet48") is State.OK
    assert any("reported a problem, but" in line for line in env.log)


def test_the_wine_step_makes_a_new_prefix_folder(wine_env, tmp_path):
    # The command-line setup on a clean distribution (2026-12-15) stopped at
    # its first step: the Wine link went into a prefix folder that the
    # window's install makes first, and nothing else did.
    env = wine_env
    fresh = tmp_path / "fresh-prefix"
    ctx = type(env.ctx)(prefix=fresh, options=env.ctx.options)
    checks.WineCheck("wine", "Wine", "").install(ctx)
    assert (fresh / "Affinity-on-Linux-Wine").resolve() == (env.store_wine / "11.22-r3").resolve()


def test_the_wine_step_refuses_a_system_our_wine_cannot_run_on(wine_env, monkeypatch):
    from affinity_manager import hostlibs
    monkeypatch.setattr(hostlibs, "glibc_problem", lambda *a: "glibc 2.36 is too old")
    (wine_env.prefix / "Affinity-on-Linux-Wine").unlink()
    with pytest.raises(checks.InstallError, match="2.36"):
        checks.WineCheck("wine", "Wine", "").install(wine_env.ctx)


def test_the_wine_step_checks_glibc_against_the_builds_own_minimum(wine_env, monkeypatch):
    # R87: a build made with glibc235.h says "glibc": "2.35" in the catalog.
    from affinity_manager import hostlibs
    seen = []
    monkeypatch.setattr(hostlibs, "glibc_problem", lambda version, minimum: seen.append(minimum))
    (wine_env.prefix / "Affinity-on-Linux-Wine").unlink()
    checks.WineCheck("wine", "Wine", "").install(wine_env.ctx)
    assert seen == [(2, 38)]                # the test catalog's builds say nothing: 2.38


# ── decision 5: the C++ runtime by its overrides, no vc_redist, no MSXML ────


def _no_runtime(env):
    (env.prefix / "drive_c/windows/system32/vcruntime140.dll").write_bytes(b"MZ Wine builtin DLL")
    (env.prefix / "winetricks.log").write_text("dotnet48\n")


def test_the_runtime_step_writes_the_overrides_and_runs_nothing(env):
    _no_runtime(env)
    wine = FakeWine()
    env.ctx.options["run"] = wine
    done = checks.fix(env.ctx, ["vcrun2022"])
    assert [(c.key, b.state, a.state) for c, b, a in done] == [
        ("vcrun2022", State.MISSING, State.OK)]
    assert wine.argv == []                              # no winetricks, no vc_redist
    values = checks.regfile.read_values(env.prefix / "user.reg", r"Software\\Wine\\DllOverrides")
    for name, entry in checks.VC_RUNTIME_OVERRIDES.items():
        assert values[name].strip() == entry
    assert values['"d3d12"'].strip() == '"d3d12"="native,builtin"'    # the others kept
    assert (env.prefix / "winetricks.log").read_text() == "dotnet48\n"


def test_a_new_install_runs_neither_vcrun2022_nor_msxml(env):
    """fix(None), as install_new runs it, on a prefix with neither."""
    _no_runtime(env)
    wine = FakeWine()
    env.ctx.options["run"] = wine
    checks.fix(env.ctx)
    assert not any(v[-1] in ("vcrun2022", "msxml3", "msxml6") for v in wine.verbs())
    assert wine.verbs() == []
    assert state(env, "vcrun2022") is State.OK


def test_a_prefix_with_the_real_runtime_is_left_alone(env):
    before = (env.prefix / "user.reg").read_text()
    wine = FakeWine()
    env.ctx.options["run"] = wine
    assert checks.fix(env.ctx) == []
    assert (env.prefix / "user.reg").read_text() == before and wine.argv == []


def test_the_runtime_overrides_wait_for_a_quiet_prefix(env, monkeypatch):
    _no_runtime(env)
    monkeypatch.setattr(liveness, "scan", lambda _p: Busy())
    with pytest.raises(InstallError, match="running"):
        checks.fix(env.ctx, ["vcrun2022"])
    assert "*vcruntime140" not in (env.prefix / "user.reg").read_text()
