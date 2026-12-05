"""OpenCL is turned off only on the Wine builds where it deadlocks Affinity."""
from affinity_manager.commands import affinity_env, wine_build_version


def test_build_versions_are_read_from_the_name():
    assert wine_build_version("ElementalWarrior-wine-11.19") == (11, 19)
    assert wine_build_version("ElementalWarrior-wine-11.12-v4") == (11, 12)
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
