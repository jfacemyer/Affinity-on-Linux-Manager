"""The read-only checks behind "Check this prefix", on a fake prefix.

The fake is built to look like what the installer makes: registry files in
Wine's text format, files beside Affinity.exe, a Wine link. Each test breaks
one thing and expects that one check, and only it, to say so.
"""
import hashlib
import os
from pathlib import Path

import pytest

from affinity_manager.setup import catalog, checks, winelook
from affinity_manager.setup.engine import Context, State, survey


def sha(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


LOADER = {"aol-bootstrap.dll": b"boot", "aol-loader.dll": b"loader", "0Harmony.dll": b"h",
          "aol/plugins/aol-fixes.dll": b"fixes"}
VKD3D = {"x64/d3d12.dll": b"d3d12", "x64/d3d12core.dll": b"core"}
TITLE = {"aol/plugins/aol-document-title.dll": b"title"}
WINMD = b"winmd"
LAUNCHER = b"launcher"
NTDLL = b"ntdll r3"


def art(kind, ident, files=None, data=b"dl"):
    return {"id": ident, "version": ident, "url": f"https://e.org/{kind}", "sha256": sha(data),
            "size": 1, "files": {k: sha(v) for k, v in (files or {}).items()}}


def fake_catalog():
    wine = {"id": "11.22-r3", "version": "11.22", "revision": 3, "recommended": True,
            "url": "https://e.org/w", "sha256": "a" * 64, "size": 1,
            "fingerprint": {"lib/wine/x86_64-unix/ntdll.so": sha(NTDLL)}}
    return catalog.parse({"schema": 1, "wine": [wine, dict(wine, id="11.22-r2", revision=2, recommended=False,
                                                         fingerprint={})],
                          "pieces": {"loader": art("loader", "1.0.2", LOADER),
                                     "vkd3d-proton": art("vkd3d", "3.1", VKD3D),
                                     "document-title": art("title", "1.0.0", TITLE),
                                     "winmetadata": art("winmd", "10.4", {"Windows.winmd": WINMD}),
                                     "launcher": dict(art("launcher", "x", {"affinity-on-linux.exe": LAUNCHER},
                                                          data=LAUNCHER))}})


FONTS_KEY = r"Software\\Microsoft\\Windows NT\\CurrentVersion\\Fonts"
FONTS_KEY_WIN = r"Software\\Microsoft\\Windows\\CurrentVersion\\Fonts"   # real prefixes have both


def reg(sections: dict[str, dict[str, str]]) -> str:
    out = ["WINE REGISTRY Version 2", ""]
    for key, values in sections.items():
        out.append(f"[{key}] 1700000000")
        out.extend(f'"{k}"={v}' for k, v in values.items())
        out.append("")
    return "\n".join(out) + "\n"


def build_prefix(root: Path) -> Path:
    p = root / "prefix"
    (p / "dosdevices").mkdir(parents=True)
    win = p / "drive_c" / "windows"
    sys32 = win / "system32"
    (sys32 / "WinMetadata").mkdir(parents=True)
    (sys32 / "WinMetadata" / "Windows.winmd").write_bytes(WINMD)
    (sys32 / "msvcp140.dll").write_bytes(b"MZ" + b"Wine builtin DLL")    # as in real prefixes
    (sys32 / "vcruntime140.dll").write_bytes(b"MZ microsoft")
    clr = win / "Microsoft.NET" / "Framework64" / "v4.0.30319"
    clr.mkdir(parents=True)
    (clr / "clr.dll").write_bytes(b"MZ microsoft")
    for name in checks.WINRT_FACADES:
        facade = checks.winrt_facade(p, name)
        facade.parent.mkdir(parents=True)
        facade.write_bytes(b"MZ facade")
    (win / "Fonts").mkdir()
    fonts = {}
    for name, file in checks.CORE_FONTS:
        (win / "Fonts" / file).write_bytes(b"ttf")
        fonts[f"{name} (TrueType)"] = f'"{file}"'
    (p / "system.reg").write_text(reg({
        FONTS_KEY: fonts,
        FONTS_KEY_WIN: dict(fonts),
        r"Software\\Microsoft\\NET Framework Setup\\NDP\\v4\\Full": {"Release": "dword:00080eb1"},
        r"Software\\Microsoft\\Windows NT\\CurrentVersion": {"ProductName": '"Microsoft Windows 11"',
                                                             "CurrentBuild": '"22000"'},
        r"Software\\Wow6432Node\\Microsoft\\Windows NT\\CurrentVersion": {
            "ProductName": '"Microsoft Windows 11"', "CurrentBuild": '"22000"'},
        r"System\\ControlSet001\\Control\\Windows": {"CSDVersion": "dword:00000000"},
    }))
    (p / "user.reg").write_text(reg({
        r"Control Panel\\Desktop": {"LogPixels": "dword:000000c0"},
        r"Software\\Wine\\DllOverrides": {"d3d12": '"native,builtin"', "d3d12core": '"native,builtin"'},
        r"Software\\Wine\\Direct3D": {"renderer": '"vulkan"'},
        r"Software\\Wine\\Fonts\\Replacements": {"Segoe UI": '"Tahoma"', "Segoe UI Symbol": '"Arial"'},
        r"Software\\Wine\\AppDefaults\\msedgewebview2.exe": {"Version": '"win7"'},
        r"Control Panel\\Colors": {n: f'"{v}"' for n, v in winelook.DARK.items()},
        r"Software\\Microsoft\\Windows\\CurrentVersion\\ThemeManager": {"ThemeActive": '"0"'},
    }))
    (p / "winetricks.log").write_text("dotnet48\nvcrun2022\ncorefonts\nmsxml3\nmsxml6\n")
    app = p / "drive_c" / "Program Files" / "Affinity" / "Affinity"
    app.mkdir(parents=True)
    (app / "Affinity.exe").write_bytes(b"MZ")
    (clr / "ngen.exe").write_bytes(b"MZ microsoft")
    ni = win / "assembly" / "NativeImages_v4.0.30319_64" / "Affinity" / "ce80f7f2" / "Affinity.ni.exe"
    ni.parent.mkdir(parents=True)
    ni.write_bytes(b"MZ native image")
    later = (app / "Affinity.exe").stat().st_mtime + 60
    os.utime(ni, (later, later))                 # made after the Affinity it compiled
    for rel, data in {**LOADER, **TITLE}.items():
        (app / rel).parent.mkdir(parents=True, exist_ok=True)
        (app / rel).write_bytes(data)
    for rel, data in VKD3D.items():
        (app / rel.rsplit("/", 1)[-1]).write_bytes(data)
    (app / "affinity-on-linux.exe").write_bytes(LAUNCHER)
    webview = p / "drive_c" / "Program Files (x86)" / "Microsoft" / "EdgeWebView" / "Application" / "142.0"
    webview.mkdir(parents=True)
    (webview / "msedgewebview2.exe").write_bytes(b"MZ")
    wine = root / "base" / "Store" / "wine" / "11.22-r3"
    (wine / "bin").mkdir(parents=True)
    (wine / "bin" / "wine").write_text("#!")
    (p / "Affinity-on-Linux-Wine").symlink_to(wine)
    return p


@pytest.fixture
def prefix(tmp_path, monkeypatch):
    p = build_prefix(tmp_path)
    vendors = tmp_path / "vendors"
    vendors.mkdir()
    monkeypatch.setattr(checks.probe, "affinity_version", lambda _p: "3.3.3.5004")
    return p


def ctx_for(prefix: Path) -> Context:
    return Context(prefix=prefix, options={"catalog": fake_catalog(), "base": prefix.parent / "base",
                                           "opencl_vendors": prefix.parent / "vendors"})


def states(prefix: Path) -> dict[str, tuple[State, str]]:
    return {c.key: (s.state, s.detail) for c, s in survey(checks.components(), ctx_for(prefix))}


def only_problem(prefix: Path) -> dict[str, tuple[State, str]]:
    return {k: v for k, v in states(prefix).items() if v[0] is not State.OK}


def test_a_complete_prefix_is_all_ok(prefix):
    assert only_problem(prefix) == {}


def test_nothing_is_written(prefix):
    before = {p: p.stat().st_mtime_ns for p in prefix.rglob("*") if p.is_file()}
    states(prefix)
    after = {p: p.stat().st_mtime_ns for p in prefix.rglob("*") if p.is_file()}
    assert before == after


def app(prefix):
    return prefix / "drive_c" / "Program Files" / "Affinity" / "Affinity"


def test_older_wine_revision_offers_the_newer(prefix, tmp_path):
    link = prefix / "Affinity-on-Linux-Wine"
    r2 = tmp_path / "base" / "Store" / "wine" / "11.22-r2"
    (r2 / "bin").mkdir(parents=True)
    (r2 / "bin" / "wine").write_text("#!")
    link.unlink()
    link.symlink_to(r2)
    assert only_problem(prefix) == {"wine": (State.OUTDATED, "AoL-Manager-Wine-11.22-r2 (shared)")}


def test_own_copy_is_identified_by_fingerprint(prefix, tmp_path):
    own = tmp_path / "own" / "ElementalWarrior-wine-11.22"
    (own / "bin").mkdir(parents=True)
    (own / "bin" / "wine").write_text("#!")
    (own / "lib/wine/x86_64-unix").mkdir(parents=True)
    (own / "lib/wine/x86_64-unix/ntdll.so").write_bytes(NTDLL)
    (prefix / "Affinity-on-Linux-Wine").unlink()
    (prefix / "ElementalWarriorWine").symlink_to(own)
    assert states(prefix)["wine"] == (State.OUTDATED, "AoL-Manager-Wine-11.22-r3 (its own copy)")
    (own / "lib/wine/x86_64-unix/ntdll.so").write_bytes(b"another build")
    state, detail = states(prefix)["wine"]
    assert state is State.OUTDATED and "does not list" in detail


def test_dangling_wine_link_is_broken(prefix, tmp_path):
    (prefix / "Affinity-on-Linux-Wine").unlink()
    (prefix / "Affinity-on-Linux-Wine").symlink_to(tmp_path / "gone")
    assert only_problem(prefix)["wine"][0] is State.BROKEN


def test_a_font_registered_from_another_wine_is_broken(prefix):
    text = (prefix / "system.reg").read_text().replace(
        '"Webdings (TrueType)"="webdings.ttf"',
        '"Webdings (TrueType)"="webdings.ttf"\n"Microsoft Yahei (TrueType)"="Z:\\\\usr\\\\share\\\\wine\\\\fonts\\\\msyh.ttf"')
    (prefix / "system.reg").write_text(text)
    state, detail = only_problem(prefix)["fonts"]
    assert state is State.BROKEN and "Microsoft Yahei" in detail


def test_fonts_from_the_prefixs_own_wine_are_fine(prefix):
    """Wine registers its own Marlett, Symbol and Wingdings from its own
    folder when the host has none (an empty ~/.fonts): that is not the Yahei
    bug. Found by a first install under a clean home, which stopped here."""
    own = (prefix / "Affinity-on-Linux-Wine").resolve() / "share" / "wine" / "fonts" / "marlett.ttf"
    windows = "Z:" + str(own).replace("/", "\\\\")
    text = (prefix / "system.reg").read_text().replace(
        '"Webdings (TrueType)"="webdings.ttf"',
        f'"Webdings (TrueType)"="webdings.ttf"\n"Marlett (TrueType)"="{windows}"')
    (prefix / "system.reg").write_text(text)
    assert states(prefix)["fonts"][0] is State.OK


def test_missing_font_registrations_are_broken(prefix):
    text = (prefix / "system.reg").read_text().replace('"Tahoma Bold (TrueType)"="tahomabd.ttf"\n', "")
    (prefix / "system.reg").write_text(text)
    state, detail = only_problem(prefix)["fonts"]
    assert state is State.BROKEN and "Tahoma Bold" in detail


def test_shadowing_winmd_files_are_broken(prefix):
    (prefix / "drive_c/windows/system32/WinMetadata/Windows.Foundation.winmd").write_bytes(b"x")
    assert only_problem(prefix)["winmetadata"][0] is State.BROKEN


def test_missing_winrt_facades_are_missing(prefix):
    checks.winrt_facade(prefix, "System.Runtime.WindowsRuntime").unlink()
    state, detail = only_problem(prefix)["winrt-facades"]
    assert state is State.MISSING and "Canva sign-in" in detail


def test_older_loader_is_outdated_and_apl_leftovers_are_broken(prefix):
    (app(prefix) / "aol-loader.dll").write_bytes(b"older")
    assert only_problem(prefix)["loader"][0] is State.OUTDATED
    (app(prefix) / "aol-loader.dll").write_bytes(LOADER["aol-loader.dll"])
    (app(prefix) / "AffinityHook.exe").write_bytes(b"MZ")
    assert only_problem(prefix)["loader"][0] is State.BROKEN


def title(prefix):
    return app(prefix) / "aol/plugins/aol-document-title.dll"


def test_the_document_title_is_optional(prefix):
    title(prefix).unlink()
    assert only_problem(prefix) == {"document-title": (State.OFF, "optional: the document's name in the menu bar")}


def test_a_title_the_old_fixes_showed_is_missing_so_update_all_keeps_it(prefix):
    title(prefix).unlink()
    config = app(prefix) / "aol/config"
    config.mkdir(parents=True)
    (config / "fixes.toml").write_text("[menu-bar]\ndocument_title_in_menu_bar = true\n")
    assert only_problem(prefix)["document-title"][0] is State.MISSING
    (config / "fixes.toml").write_text("[menu-bar]\ndocument_title_in_menu_bar = false\n")
    assert only_problem(prefix)["document-title"][0] is State.OFF


def test_the_document_title_reports_a_different_version_and_its_setting(prefix):
    title(prefix).write_bytes(b"other")
    assert only_problem(prefix)["document-title"][0] is State.OUTDATED
    title(prefix).write_bytes(TITLE["aol/plugins/aol-document-title.dll"])
    (app(prefix) / "aol/config").mkdir(parents=True)
    (app(prefix) / "aol/config/document_title.toml").write_text("document_title_in_menu_bar = false\n")
    assert "turned off" in states(prefix)["document-title"][1]


def test_the_document_title_waits_for_the_fixes_that_leave_it_alone(prefix, monkeypatch):
    real = checks.probe._pe_product_version
    monkeypatch.setattr(checks.probe, "_pe_product_version",
                        lambda p: "1.0.2" if p.name == "aol-fixes.dll" else real(p))
    state, detail = states(prefix)["document-title"]
    assert state is State.OK and "1.1.0" in detail


def test_a_catalog_without_the_document_title_has_no_button(prefix):
    ctx = ctx_for(prefix)
    del ctx.options["catalog"].pieces["document-title"]
    comp = next(c for c in checks.components() if c.key == "document-title")
    st = comp.status(ctx)
    assert st.state is State.UNKNOWN and not st.action


def test_vkd3d_without_overrides_is_broken(prefix):
    text = (prefix / "user.reg").read_text().replace('"d3d12"="native,builtin"\n', "")
    (prefix / "user.reg").write_text(text)
    state, detail = only_problem(prefix)["vkd3d-proton"]
    assert state is State.BROKEN and "overrides" in detail


def test_wrong_vkd3d_file_is_broken(prefix):
    (app(prefix) / "d3d12.dll").write_bytes(b"wine's own")
    assert only_problem(prefix)["vkd3d-proton"][0] is State.BROKEN


def test_no_affinity(prefix):
    (app(prefix) / "Affinity.exe").unlink()
    assert only_problem(prefix)["affinity"][0] is State.MISSING


def test_missing_dotnet_and_renderer(prefix):
    (prefix / "drive_c/windows/Microsoft.NET/Framework64/v4.0.30319/clr.dll").unlink()
    (prefix / "user.reg").write_text((prefix / "user.reg").read_text().replace('"renderer"="vulkan"\n', ""))
    problems = only_problem(prefix)
    assert problems["dotnet48"][0] is State.MISSING
    assert problems["renderer"][0] is State.MISSING
    assert set(problems) == {"dotnet48", "renderer"}


def test_one_failing_check_does_not_hide_the_rest(prefix, monkeypatch):
    monkeypatch.setattr(checks.FontsCheck, "status", lambda self, ctx: 1 / 0)
    result = states(prefix)
    assert result["fonts"][0] is State.UNKNOWN
    assert result["affinity"][0] is State.OK


@pytest.mark.parametrize("scale, dpi", [
    (1.0, 96), (1.25, 120), (1.5, 144), (1.75, 168), (2.0, 192), (0.8, 96), (6.0, 480), (1.1, 108),
])
def test_the_interface_size_is_96_times_the_desktop_scale(scale, dpi):
    assert checks.desktop_dpi(scale) == dpi


def test_wine_mono_and_wines_own_cpp_runtime_are_not_mistaken_for_microsofts(prefix):
    win = prefix / "drive_c/windows"
    (win / "Microsoft.NET/Framework64/v4.0.30319/clr.dll").write_bytes(b"MZ Wine builtin DLL")
    (win / "system32/vcruntime140.dll").write_bytes(b"MZ Wine builtin DLL")
    problems = only_problem(prefix)
    assert problems["dotnet48"][0] is State.MISSING and problems["vcrun2022"][0] is State.MISSING


def test_a_fonts_full_name_is_read_from_the_file(tmp_path):
    """The name table's full name (ID 4), Windows English first."""
    import struct
    name = "Extra Sans Bold".encode("utf-16-be")
    records = struct.pack(">HHHHHH", 3, 1, 0x409, 4, len(name), 0)
    table = struct.pack(">HHH", 0, 1, 6 + len(records)) + records + name
    head = struct.pack(">IHHHH", 0x00010000, 1, 0, 0, 0)
    entry = struct.pack(">4sIII", b"name", 0, 12 + 16, len(table))
    font = tmp_path / "x.ttf"
    font.write_bytes(head + entry + table)
    assert checks.regfile.font_full_name(font) == "Extra Sans Bold"
    (tmp_path / "bad.ttf").write_bytes(b"ttf")
    assert checks.regfile.font_full_name(tmp_path / "bad.ttf") is None


def test_segoe_ui_without_a_stand_in_is_broken_and_fonts_fix_sets_tahoma(prefix):
    """O14: Wine has no Segoe UI; the export presets' hyphens drew as boxes
    in whatever host font Wine fell back to."""
    ctx = Context(prefix=prefix)
    reg = prefix / "user.reg"
    reg.write_text(reg.read_text().replace('"Segoe UI"="Tahoma"\n', ""))
    status = checks.FontsCheck("fonts", "", "").status(ctx)
    assert status.state is State.BROKEN and "Segoe UI" in status.detail
    logs = []
    checks.FontsCheck("fonts", "", "").install(Context(prefix=prefix, log=logs.append))
    assert '"Segoe UI"="Tahoma"' in reg.read_text()
    assert checks.FontsCheck("fonts", "", "").status(ctx).state is State.OK
    assert any("Tahoma for Segoe UI" in line for line in logs)


def test_a_prefix_with_the_real_segoe_ui_needs_no_stand_in(prefix):
    reg = prefix / "user.reg"
    reg.write_text(reg.read_text().replace('"Segoe UI"="Tahoma"\n', ""))
    (prefix / "drive_c/windows/Fonts/segoeui.ttf").write_bytes(b"font")
    assert checks.missing_replacements(prefix) == []


def test_segoe_ui_symbol_without_a_stand_in_is_broken_and_fonts_fix_sets_arial(prefix):
    """O14: characters Tahoma lacks go to Segoe UI Symbol, which Wine lacks;
    the Auto-Correct list's arrows drew as boxes. Arial has them."""
    ctx = Context(prefix=prefix)
    reg = prefix / "user.reg"
    reg.write_text(reg.read_text().replace('"Segoe UI Symbol"="Arial"\n', ""))
    assert checks.missing_replacements(prefix) == ["Segoe UI Symbol"]
    status = checks.FontsCheck("fonts", "", "").status(ctx)
    assert status.state is State.BROKEN and "Segoe UI Symbol" in status.detail
    logs = []
    checks.FontsCheck("fonts", "", "").install(Context(prefix=prefix, log=logs.append))
    text = reg.read_text()
    assert '"Segoe UI Symbol"="Arial"' in text and text.count('"Segoe UI"="Tahoma"') == 1
    assert checks.FontsCheck("fonts", "", "").status(ctx).state is State.OK
    assert any("Arial for Segoe UI Symbol" in line for line in logs)


def test_both_stand_ins_are_set_in_one_fix(prefix):
    reg = prefix / "user.reg"
    reg.write_text(reg.read_text().replace('"Segoe UI"="Tahoma"\n', "")
                   .replace('"Segoe UI Symbol"="Arial"\n', ""))
    assert checks.missing_replacements(prefix) == ["Segoe UI", "Segoe UI Symbol"]
    checks.FontsCheck("fonts", "", "").install(Context(prefix=prefix, log=lambda _l: None))
    assert checks.missing_replacements(prefix) == []


def test_a_prefix_with_the_real_segoe_ui_symbol_needs_no_stand_in(prefix):
    """Each real font only excuses its own stand-in."""
    reg = prefix / "user.reg"
    reg.write_text(reg.read_text().replace('"Segoe UI"="Tahoma"\n', "")
                   .replace('"Segoe UI Symbol"="Arial"\n', ""))
    (prefix / "drive_c/windows/Fonts/seguisym.ttf").write_bytes(b"font")
    assert checks.missing_replacements(prefix) == ["Segoe UI"]


# ── decision 5: no MSXML, and the C++ runtime by its overrides alone ─────────


def _as_new_install(prefix: Path) -> None:
    """A prefix the new install made: Wine's own vcruntime140.dll in
    system32, no runtime overrides, and neither vcrun2022 nor MSXML in
    winetricks.log."""
    (prefix / "drive_c/windows/system32/vcruntime140.dll").write_bytes(b"MZ Wine builtin DLL")
    (prefix / "winetricks.log").write_text("dotnet48\n")


def test_no_row_asks_for_msxml(prefix):
    """Affinity never loads msxml (T9): a prefix without it is complete."""
    _as_new_install(prefix)
    user = prefix / "user.reg"
    checks.regfile.set_values(user, r"Software\\Wine\\DllOverrides", checks.VC_RUNTIME_OVERRIDES)
    assert "msxml" not in {c.key for c in checks.components()}
    assert only_problem(prefix) == {}


def test_the_runtime_row_reads_the_overrides(prefix):
    _as_new_install(prefix)
    st = only_problem(prefix)["vcrun2022"]
    assert st[0] is State.MISSING and "Wine's own runtime" in st[1]
    user = prefix / "user.reg"
    half = dict(list(checks.VC_RUNTIME_OVERRIDES.items())[:5])
    checks.regfile.set_values(user, r"Software\\Wine\\DllOverrides", half)
    st = only_problem(prefix)["vcrun2022"]
    assert st[0] is State.BROKEN and st[1].startswith("6 of 11")
    checks.regfile.set_values(user, r"Software\\Wine\\DllOverrides", checks.VC_RUNTIME_OVERRIDES)
    assert "vcrun2022" not in only_problem(prefix)


def test_overrides_without_the_asterisk_count_too(prefix):
    _as_new_install(prefix)
    checks.regfile.set_values(prefix / "user.reg", r"Software\\Wine\\DllOverrides",
                              {f'"{d}"': f'"{d}"="native,builtin"' for d in checks.VC_RUNTIME_DLLS})
    assert "vcrun2022" not in only_problem(prefix)


def test_a_prefix_with_the_real_runtime_is_ok_without_the_overrides(prefix):
    """Made before the change: vc_redist's vcruntime140.dll in system32."""
    assert "*vcruntime140" not in (prefix / "user.reg").read_text()
    assert "vcrun2022" not in only_problem(prefix)


def test_the_overrides_are_what_winetricks_vcrun2022_writes():
    """load_vcrun2022 in the pinned winetricks 20260125: both
    w_override_dlls calls, each name with winetricks' asterisk."""
    assert set(checks.VC_RUNTIME_DLLS) == {
        "concrt140", "msvcp140", "msvcp140_1", "msvcp140_2", "msvcp140_atomic_wait",
        "msvcp140_codecvt_ids", "vcamp140", "vccorlib140", "vcomp140", "vcruntime140",
        "vcruntime140_1"}
    assert checks.VC_RUNTIME_OVERRIDES['"*vcruntime140_1"'] == '"*vcruntime140_1"="native,builtin"'
