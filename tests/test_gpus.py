"""Which GPU Affinity runs on (decision 13), on a made-up /sys."""
from pathlib import Path

import pytest

from affinity_manager import commands, gpus
from affinity_manager.setup import checks
from affinity_manager.setup.engine import Context, InstallError, State

IDS = """\
# a cut of pci.ids
10de  NVIDIA Corporation
\t25a2  GA107M [GeForce RTX 3050 Mobile]
\t\t1043 1e52  a subsystem line
8086  Intel Corporation
\t9a49  TigerLake-LP GT2 [Iris Xe Graphics]
\t56a1  DG2 [Arc A750]
C 03  Display controller
"""


def card(root: Path, n: int, pci: str, vendor: str, device: str, driver: str, boot_vga: bool,
         vram: int | None = None) -> None:
    dev = root / "devices" / pci
    dev.mkdir(parents=True)
    for name, text in {"vendor": f"0x{vendor}", "device": f"0x{device}", "class": "0x030000",
                       "boot_vga": "1" if boot_vga else "0"}.items():
        (dev / name).write_text(text + "\n")
    if vram is not None:
        (dev / "mem_info_vram_total").write_text(str(vram))
    drv = root / "drivers" / driver
    drv.mkdir(parents=True, exist_ok=True)
    (dev / "driver").symlink_to(drv)
    drm = root / "class" / "drm"
    drm.mkdir(parents=True, exist_ok=True)
    (drm / f"card{n}").mkdir()
    (drm / f"card{n}" / "device").symlink_to(dev)
    (drm / f"card{n}-eDP-1").mkdir()                   # a connector: not a card


@pytest.fixture
def laptop(tmp_path):
    """A hybrid laptop: the screen on Intel's integrated GPU, an NVIDIA idle."""
    sys_root = tmp_path / "sys"
    card(sys_root, 0, "0000:00:02.0", "8086", "9a49", "i915", True)
    card(sys_root, 1, "0000:01:00.0", "10de", "25a2", "nvidia", False)
    ids = tmp_path / "pci.ids"
    ids.write_text(IDS)
    return gpus.listing(sys_root, (ids,))


def test_listing_names_and_orders_them(laptop):
    assert [(g.name, g.integrated, g.boot_vga) for g in laptop] == [
        ("Intel TigerLake-LP GT2 [Iris Xe Graphics]", True, True),
        ("NVIDIA GA107M [GeForce RTX 3050 Mobile]", False, False)]
    assert laptop[1].key == "10de:25a2@0000:01:00.0"


def test_an_unknown_device_is_named_by_its_ids(tmp_path):
    card(tmp_path / "sys", 0, "0000:03:00.0", "1002", "7480", "amdgpu", True, vram=8 << 30)
    (g,) = gpus.listing(tmp_path / "sys", (tmp_path / "none.ids",))
    assert g.name == "AMD GPU 1002:7480" and not g.integrated


def test_a_choice_is_found_by_address_then_by_ids(laptop):
    nv = laptop[1]
    assert gpus.find(nv.key, laptop) == nv
    assert gpus.find("10de:25a2@0000:02:00.0", laptop) == nv      # moved slot
    assert gpus.find("1002:7480@0000:01:00.0", laptop) is None     # another card there
    assert gpus.find(None, laptop) is None and gpus.find("junk", laptop) is None


def test_launch_variables_per_driver(laptop):
    intel, nv = laptop
    assert gpus.env_for(nv) == {"__NV_PRIME_RENDER_OFFLOAD": "1", "__GLX_VENDOR_LIBRARY_NAME": "nvidia",
                                "__VK_LAYER_NV_optimus": "NVIDIA_only"}
    assert gpus.env_for(intel) == {"DRI_PRIME": "pci-0000_00_02_0", "MESA_VK_DEVICE_SELECT": "8086:9a49",
                                   "MESA_VK_DEVICE_SELECT_FORCE_DEFAULT_DEVICE": "1"}
    assert gpus.env_for(None) == {}


def test_the_choice_lives_in_the_prefix_and_reaches_the_launch(laptop, tmp_path, monkeypatch):
    prefix = tmp_path / "pfx"
    prefix.mkdir()
    gpus.choose(prefix, laptop[1])
    assert gpus.chosen(prefix) == laptop[1].key
    monkeypatch.setattr(gpus, "listing", lambda *a, **k: laptop)
    env = commands.launch_env(prefix, "nowhere")
    assert env["__NV_PRIME_RENDER_OFFLOAD"] == "1"
    gpus.choose(prefix, None)
    assert gpus.chosen(prefix) is None and "__NV_PRIME_RENDER_OFFLOAD" not in commands.launch_env(prefix, "x")


def test_a_chosen_mesa_gpu_is_the_only_one_vulkan_shows(laptop, tmp_path, monkeypatch):
    """R29: with a Mesa GPU chosen, Affinity sees only that one (the old
    launcher's MESA_VK_DEVICE_SELECT_FORCE_DEFAULT_DEVICE), in every launch
    the manager builds; with none chosen, nothing is forced."""
    prefix = tmp_path / "pfx"
    prefix.mkdir()
    monkeypatch.setattr(gpus, "listing", lambda *a, **k: laptop)
    assert "MESA_VK_DEVICE_SELECT_FORCE_DEFAULT_DEVICE" not in commands.launch_env(prefix, "x")
    gpus.choose(prefix, laptop[0])
    env = commands.launch_env(prefix, "x")
    assert env["MESA_VK_DEVICE_SELECT"] == "8086:9a49"
    assert env["MESA_VK_DEVICE_SELECT_FORCE_DEFAULT_DEVICE"] == "1"


def _gpu():
    return next(c for c in checks.components() if c.key == "gpu")


def ctx_for(tmp_path, found):
    prefix = tmp_path / "pfx"
    prefix.mkdir(exist_ok=True)
    return Context(prefix=prefix, options={"gpus": found})


def test_a_hybrid_laptop_gets_a_suggestion_never_a_switch(laptop, tmp_path):
    ctx = ctx_for(tmp_path, laptop)
    st = _gpu().status(ctx)
    assert st.state is State.OK and st.advice == "Faster GPU"
    assert "GeForce RTX 3050" in st.detail and gpus.chosen(ctx.prefix) is None
    choices = _gpu().choices(st)
    assert [c.label for c in choices if c.primary] == ["Use NVIDIA GA107M [GeForce RTX 3050 Mobile]"]
    assert [c.label for c in choices if c.checked] == ["System default (Intel TigerLake-LP GT2 [Iris Xe Graphics])"]


def test_choosing_saves_it_and_a_gone_card_says_so(laptop, tmp_path):
    ctx = ctx_for(tmp_path, laptop)
    notes = checks.choose(ctx, "gpu", "gpu", laptop[1].key)
    assert notes == ["Affinity runs on NVIDIA GA107M [GeForce RTX 3050 Mobile] from its next start."]
    st = _gpu().status(ctx)
    assert st.detail.endswith("chosen here") and not st.advice
    ctx.options["gpus"] = laptop[:1]                     # the NVIDIA card is gone
    st = _gpu().status(ctx)
    assert st.advice == "Gone"
    assert [c.label for c in _gpu().choices(st) if c.primary] == ["Use the system default"]
    checks.choose(ctx, "gpu", "gpu", None)
    assert gpus.chosen(ctx.prefix) is None
    with pytest.raises(InstallError):
        checks.choose(ctx, "gpu", "gpu", laptop[1].key)


def test_one_gpu_offers_no_choice(tmp_path):
    card(tmp_path / "sys", 0, "0000:0b:00.0", "8086", "56a1", "xe", True)
    found = gpus.listing(tmp_path / "sys", (tmp_path / "none.ids",))
    st = _gpu().status(ctx_for(tmp_path, found))
    assert st.detail == "Intel GPU 8086:56a1, the system default" and _gpu().choices(st) == []


def test_opencl_off_names_the_driver_for_the_gpu(laptop):
    assert "compute runtime" in gpus.opencl_advice(laptop[0])
    assert "NVIDIA" in gpus.opencl_advice(laptop[1])
    assert gpus.opencl_advice(None) == "install your GPU maker's OpenCL driver"


def test_the_old_installers_choice_is_kept_until_one_is_made_here(laptop, tmp_path, monkeypatch):
    """O4: an adopted prefix keeps the old installer's .gpu_config choice,
    the GPU row shows it checked among the others, and choosing here (the
    default included) replaces it for good."""
    prefix = tmp_path / "pfx"
    prefix.mkdir()
    (prefix / ".gpu_config").write_text("nvidia_0\n")
    intel, nv = laptop
    assert gpus.old_choice(prefix, laptop) == nv
    assert gpus.chosen(prefix, laptop) == nv.key and not gpus.chosen_here(prefix)
    monkeypatch.setattr(gpus, "listing", lambda *a, **k: laptop)
    assert commands.launch_env(prefix, "x")["__NV_PRIME_RENDER_OFFLOAD"] == "1"
    ctx = ctx_for(tmp_path, laptop)
    st = _gpu().status(ctx)
    assert "chosen in the old installer" in st.detail
    assert [c.label for c in _gpu().choices(st) if c.checked] == [nv.label]
    _gpu().choose(ctx, "gpu", None)                  # the system default, over the old choice
    assert gpus.chosen(prefix, laptop) is None
    assert "__NV_PRIME_RENDER_OFFLOAD" not in commands.launch_env(prefix, "x")
    _gpu().choose(ctx, "gpu", intel.key)
    assert gpus.chosen(prefix, laptop) == intel.key and "chosen here" in _gpu().status(ctx).detail


@pytest.mark.parametrize("text,want", [("auto", None), ("", None), ("amd_0", None),
                                       ("intel_7", 0), ("INTEL_0", 0), ("nvidia_x", None)])
def test_old_choices_that_name_no_card_are_the_default(laptop, tmp_path, text, want):
    prefix = tmp_path / "pfx"
    prefix.mkdir()
    (prefix / ".gpu_config").write_text(text)
    got = gpus.old_choice(prefix, laptop)
    assert got == (laptop[want] if want is not None else None)
