"""OpenCL is turned off only on the Wine builds where it deadlocks Affinity."""
from affinity_manager.commands import affinity_env, wine_build_version


def test_build_versions_are_read_from_the_name():
    assert wine_build_version("ElementalWarrior-wine-11.19") == (11, 19)
    assert wine_build_version("ElementalWarrior-wine-11.12-v4") == (11, 12)
    assert wine_build_version("ElementalWarrior-wine-12.0-rc1") == (12, 0)
    assert wine_build_version("11.22-r3") == (11, 22)
    assert wine_build_version("AoL-Manager-Wine-12.0-rc2-r2") == (12, 0)
    assert wine_build_version("12.0-rc1-r2") == (12, 0)
    assert wine_build_version("12.0-rc1-r5-alttab") == (12, 0)
    assert wine_build_version("11.22-r4-test2") == (11, 22)
    assert wine_build_version("system wine (wined3d fallback -- not comparable)") is None


def test_opencl_is_off_from_11_11_to_11_18():
    for build in ("ElementalWarrior-wine-11.11", "ElementalWarrior-wine-11.16", "ElementalWarrior-wine-11.18"):
        assert affinity_env(build) == {"WINEDLLOVERRIDES": "opencl=d"}


def test_opencl_is_left_alone_from_11_19_and_before_11_11():
    assert affinity_env("ElementalWarrior-wine-11.19") == {}
    assert affinity_env("ElementalWarrior-wine-11.0") == {}


def test_an_unknown_build_keeps_it_off():
    assert affinity_env("system wine (wined3d fallback -- not comparable)") == {"WINEDLLOVERRIDES": "opencl=d"}


def test_a_store_build_name_is_read():
    assert affinity_env("11.22-r3") == {}
    assert affinity_env("11.12-r1") == {"WINEDLLOVERRIDES": "opencl=d"}


def test_a_wine_link_is_followed_to_its_build(tmp_path):
    from affinity_manager.commands import launch_env
    store = tmp_path / "Store" / "wine" / "11.22-r3"
    store.mkdir(parents=True)
    prefix = tmp_path / "p"
    prefix.mkdir()
    (prefix / "Affinity-on-Linux-Wine").symlink_to(store)
    env = launch_env(prefix, "Affinity-on-Linux-Wine", session_type="x11")
    assert "opencl" not in env.get("WINEDLLOVERRIDES", "")


def _catalog(opencl):
    from affinity_manager.setup.catalog import Catalog, WineBuild
    build = WineBuild(kind="wine", id="11.23-r1", version="11.23", url="https://x", sha256="0" * 64,
                      size=1, top="", files={}, note="", revision=1, recommended=True,
                      opencl=opencl, fingerprint={})
    return Catalog(wine=(build,), pieces={})


def test_the_catalog_decides_for_a_build_it_lists():
    from affinity_manager.commands import opencl_off
    assert opencl_off("11.23-r1", _catalog("off"))
    assert affinity_env("11.23-r1", _catalog("off")) == {"WINEDLLOVERRIDES": "opencl=d"}
    assert opencl_off("11.23-r1", _catalog("works")) is None


def test_the_panel_row_reports_what_the_launch_does(tmp_path, monkeypatch):
    """The row and the launch ask the same question about the same build."""
    from affinity_manager.commands import launch_env
    from affinity_manager.setup import catalog, checks
    from affinity_manager.setup.engine import Context
    for opencl in ("off", "works"):
        cat = _catalog(opencl)
        monkeypatch.setattr(catalog, "load", lambda *a, cat=cat: cat)
        build = tmp_path / opencl / "Store" / "wine" / "11.23-r1"
        (build / "bin").mkdir(parents=True)
        (build / "bin" / "wine").write_text("")
        prefix = tmp_path / opencl / "p"
        prefix.mkdir()
        (prefix / "Affinity-on-Linux-Wine").symlink_to(build)
        vendors = tmp_path / opencl / "vendors"
        vendors.mkdir()
        (vendors / "libigdrcl.so").write_text("")
        (vendors / "intel.icd").write_text(f"{vendors / 'libigdrcl.so'}\n")
        row = next(c for c in checks.components() if c.key == "opencl").status(
            Context(prefix=prefix, options={"opencl_vendors": vendors}))
        env = launch_env(prefix, "Affinity-on-Linux-Wine", session_type="x11")
        launched_off = "opencl=d" in env.get("WINEDLLOVERRIDES", "")
        assert launched_off == (opencl == "off")
        assert (row.advice == "OFF") == launched_off, (opencl, row.detail)


def test_no_opencl_driver_says_off(tmp_path, monkeypatch):
    from affinity_manager.setup import catalog, checks
    from affinity_manager.setup.engine import Context, State
    cat = _catalog("works")
    monkeypatch.setattr(catalog, "load", lambda *a: cat)
    build = tmp_path / "Store" / "wine" / "11.23-r1"
    (build / "bin").mkdir(parents=True)
    (build / "bin" / "wine").write_text("")
    prefix = tmp_path / "p"
    prefix.mkdir()
    (prefix / "Affinity-on-Linux-Wine").symlink_to(build)
    monkeypatch.setattr(checks, "_gpus", lambda ctx: [])
    row = next(c for c in checks.components() if c.key == "opencl").status(
        Context(prefix=prefix, options={"opencl_vendors": tmp_path / "none"}))
    assert row.state is State.OK and row.advice == "OFF"
    assert row.detail.startswith("no OpenCL driver")


def test_an_icd_whose_library_is_gone_is_no_driver(tmp_path, monkeypatch):
    """R30: a driver package removed leaves its .icd file behind."""
    from affinity_manager.setup import catalog, checks
    from affinity_manager.setup.engine import Context
    cat = _catalog("works")
    monkeypatch.setattr(catalog, "load", lambda *a: cat)
    build = tmp_path / "Store" / "wine" / "11.23-r1"
    (build / "bin").mkdir(parents=True)
    (build / "bin" / "wine").write_text("")
    prefix = tmp_path / "p"
    prefix.mkdir()
    (prefix / "Affinity-on-Linux-Wine").symlink_to(build)
    monkeypatch.setattr(checks, "_gpus", lambda ctx: [])
    vendors, libs = tmp_path / "vendors", tmp_path / "lib"
    vendors.mkdir()
    libs.mkdir()
    (vendors / "amd.icd").write_text("libamdocl64.so\n")
    (vendors / "gone.icd").write_text("/opt/none/libgone.so\n")
    row = next(c for c in checks.components() if c.key == "opencl")
    opts = {"opencl_vendors": vendors, "opencl_lib_dirs": [str(libs)]}
    st = row.status(Context(prefix=prefix, options=dict(opts)))
    assert st.advice == "OFF" and "amd.icd, gone.icd name an OpenCL driver whose library" in st.detail
    (libs / "libamdocl64.so").write_text("")
    st = row.status(Context(prefix=prefix, options=dict(opts)))
    assert st.advice == "" and st.detail == "on (amd.icd)"


def test_a_test_build_with_a_suffix_keeps_opencl_on():
    # R86: a test catalog's "12.0-rc1-r5-alttab" was unreadable, so OpenCL went off
    # whenever the test catalog was not loaded.
    assert affinity_env("12.0-rc1-r5-alttab") == {}
    assert affinity_env("11.12-r1-test") == {"WINEDLLOVERRIDES": "opencl=d"}
