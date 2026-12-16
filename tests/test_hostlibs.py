"""The system libraries our Wine needs, checked by library (decision 3).
Measured on 2026-12-15 in clean containers of Ubuntu 24.04, Debian 12 and
13, Fedora 45, openSUSE Tumbleweed and Arch. The package names here are
the ones that made a window, TLS and Vulkan work there."""
import os
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from affinity_manager import gpus, hostlibs, hosttools
from affinity_manager.setup.engine import InstallError

INTEL = gpus.Gpu("0000:00:02.0", "8086", "3e92", "i915", True, True, "Intel UHD Graphics 630")
AMD = gpus.Gpu("0000:03:00.0", "1002", "73bf", "amdgpu", False, False, "AMD Radeon RX 6800")
NVIDIA = gpus.Gpu("0000:01:00.0", "10de", "2484", "nvidia", True, False, "NVIDIA RTX 3070")


@pytest.fixture
def real(host_has_every_library, monkeypatch):
    """The real functions, not conftest's computer that has everything."""
    for name in ("glibc_problem", "missing", "vulkan_missing"):
        monkeypatch.setattr(hostlibs, name, getattr(host_has_every_library, name))
    return hostlibs


@pytest.mark.parametrize("version, ok", [((2, 36), False), ((2, 35), False), ((2, 38), True),
                                         ((2, 41), True), ((3, 0), True)])
def test_our_wine_needs_glibc_2_38(real, version, ok):
    # Every release since 11.21 calls glibc's C23 __isoc23_* functions:
    # Debian 12 said "version GLIBC_2.38 not found" and ran nothing.
    problem = real.glibc_problem(version)
    assert (problem is None) == ok
    if not ok:
        assert "2.38" in problem and "Debian 12" in problem


def test_another_c_library_is_refused(real):
    assert "does not use glibc" in real.glibc_problem(None)


def test_glibc_version_is_read_from_the_running_library(monkeypatch):
    monkeypatch.setattr(hostlibs.os, "confstr", lambda name: "glibc 2.39")
    assert hostlibs.glibc_version() == (2, 39)
    monkeypatch.setattr(hostlibs.os, "confstr", lambda name: "")
    assert hostlibs.glibc_version() is None


LDCONFIG = """1234 libs found in cache `/etc/ld.so.cache'
\tlibgnutls.so.30 (libc6,x86-64) => /usr/lib/libgnutls.so.30
\tlibX11.so.6 (libc6,x86-64) => /usr/lib/libX11.so.6
\tlibvulkan.so.1 (libc6) => /usr/lib32/libvulkan.so.1
"""


def test_only_64_bit_libraries_count(monkeypatch):
    # Our Wine's Unix side is 64-bit only (new WoW64): a 32-bit copy is no use.
    monkeypatch.setattr(hostlibs, "_ldconfig_text", lambda: LDCONFIG)
    hostlibs._known.cache_clear()
    try:
        known = hostlibs._known()
        assert {"libgnutls.so.30", "libX11.so.6"} <= known
        assert "libvulkan.so.1" not in known
    finally:
        hostlibs._known.cache_clear()


def test_a_library_is_found_in_the_cache_or_a_library_folder(tmp_path):
    (tmp_path / "libfreetype.so.6").write_text("")
    assert hostlibs.present("libX11.so.6", frozenset({"libX11.so.6"}), dirs=())
    assert hostlibs.present("libfreetype.so.6", frozenset(), dirs=(str(tmp_path),))
    assert not hostlibs.present("libgnutls.so.30", frozenset(), dirs=(str(tmp_path),))


def test_required_and_recommended_are_told_apart(real):
    everything = frozenset(lib.soname for lib in hostlibs.LIBRARIES)
    assert real.missing(True, everything, ()) == []
    nothing = frozenset()
    required = real.missing(True, nothing, ())
    recommended = real.missing(False, nothing, ())
    assert {lib.soname for lib in recommended} == {"libOpenCL.so.1", "libcups.so.2"}
    assert {"libX11.so.6", "libgnutls.so.30", "libfreetype.so.6", "libvulkan.so.1"} <= \
        {lib.soname for lib in required}


# The commands that worked in the containers (openSUSE's image had no gnutls).
@pytest.mark.parametrize("fam, expected", [
    ("apt", "sudo apt install libgnutls30t64 libvulkan1"),
    ("dnf", "sudo dnf install gnutls vulkan-loader"),
    ("zypper", "sudo zypper install libgnutls30 libvulkan1"),
    ("pacman", "sudo pacman -S --needed gnutls vulkan-icd-loader"),
])
def test_one_command_per_distribution(fam, expected):
    libs = [lib for lib in hostlibs.LIBRARIES if lib.soname in ("libgnutls.so.30", "libvulkan.so.1")]
    assert hostlibs.command(libs, fam) == expected


def test_every_library_has_a_package_for_every_family():
    for lib in hostlibs.LIBRARIES:
        assert set(lib.packages) == set(hosttools.COMMANDS), lib.soname


def test_no_command_on_a_read_only_or_unknown_system():
    assert hostlibs.command(list(hostlibs.LIBRARIES), None) is None


def test_the_vulkan_driver_must_match_the_gpu(real):
    assert real.vulkan_missing([INTEL], ["intel_icd.x86_64.json"]) == []
    # llvmpipe draws on the CPU: not a driver for Affinity.
    gone = real.vulkan_missing([INTEL], ["lvp_icd.x86_64.json"])
    assert len(gone) == 1 and gone[0].packages["pacman"] == "vulkan-intel"
    assert gone[0].packages["zypper"] == "libvulkan_intel"
    gone = real.vulkan_missing([AMD], ["intel_icd.json"])
    assert gone[0].packages["apt"] == "mesa-vulkan-drivers"
    assert gone[0].packages["zypper"] == "libvulkan_radeon"


def test_nvidia_has_its_own_driver_or_nouveau(real):
    assert real.vulkan_missing([NVIDIA], ["nvidia_icd.json"]) == []
    assert real.vulkan_missing([NVIDIA], ["nouveau_icd.x86_64.json"]) == []
    gone = real.vulkan_missing([NVIDIA], [])
    assert gone and gone[0].packages == {}
    text = hostlibs.advice(gone, "dnf")
    assert "NVIDIA's own driver package" in text


def test_one_drawing_gpu_of_two_is_enough(real):
    assert real.vulkan_missing([INTEL, AMD], ["radeon_icd.x86_64.json"]) == []
    assert len(real.vulkan_missing([INTEL, AMD], ["lvp_icd.json"])) == 2


def test_with_no_gpu_found_any_hardware_driver_will_do(real):
    assert real.vulkan_missing([], ["intel_icd.json"]) == []
    assert len(real.vulkan_missing([], ["lvp_icd.json"])) == 1


def test_icd_files_are_read_from_the_driver_folders(tmp_path, monkeypatch):
    monkeypatch.delenv("VK_DRIVER_FILES", raising=False)
    monkeypatch.delenv("VK_ICD_FILENAMES", raising=False)
    (tmp_path / "intel_icd.x86_64.json").write_text("{}")
    assert hostlibs.icd_names([tmp_path, tmp_path / "absent"]) == ["intel_icd.x86_64.json"]
    monkeypatch.setenv("VK_DRIVER_FILES", str(tmp_path / "intel_icd.x86_64.json"))
    assert hostlibs.icd_names() == ["intel_icd.x86_64.json"]


def test_the_wine_step_refuses_with_the_command(real, monkeypatch):
    monkeypatch.setattr(hostlibs, "glibc_problem", lambda *a: None)
    monkeypatch.setattr(hosttools, "family", lambda *a: "apt")
    have = frozenset(lib.soname for lib in hostlibs.LIBRARIES if lib.soname != "libgnutls.so.30")
    with pytest.raises(InstallError) as caught:
        hostlibs.require(InstallError, known=have, dirs=())
    assert "GnuTLS" in str(caught.value) and "sudo apt install libgnutls30t64" in str(caught.value)
    monkeypatch.setattr(hostlibs, "glibc_problem", lambda *a: "glibc 2.36 is too old")
    with pytest.raises(InstallError, match="2.36"):
        hostlibs.require(InstallError, known=have, dirs=())


_QAPP = None


def _dialog(tmp_path, monkeypatch):
    from PyQt6.QtWidgets import QApplication

    import AffinityLinuxManager as app
    from affinity_manager import registry
    from affinity_manager import release as release_mod
    global _QAPP
    _QAPP = QApplication.instance() or QApplication([])     # kept: a dropped one aborts Qt
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    monkeypatch.setattr(registry, "manager_dir", lambda: tmp_path / "meta")
    monkeypatch.setattr(registry, "base_dir", lambda: tmp_path / "base")
    monkeypatch.setattr(release_mod, "current",
                        lambda *a, **k: release_mod.Release("3.3.3.5004", "2026-12-01"))
    monkeypatch.setattr(hosttools.shutil, "which", lambda c: "/usr/bin/" + c)
    monkeypatch.setattr(hosttools, "family", lambda *a: "pacman")
    return app.NewPrefixDialog(None, registry.Registry(tmp_path / "prefixes.json"))


def test_the_install_waits_for_a_required_library(tmp_path, monkeypatch):
    gnutls = next(lib for lib in hostlibs.LIBRARIES if lib.soname == "libgnutls.so.30")
    missing = [gnutls]
    monkeypatch.setattr(hostlibs, "missing", lambda required=True, *a, **k: missing if required else [])
    d = _dialog(tmp_path, monkeypatch)
    try:
        assert not d.tools_box.isHidden() and not d.ok.isEnabled()
        assert d.tools_command.text() == "sudo pacman -S --needed gnutls"
        assert "GnuTLS" in d.tools_text.text()
        missing.clear()
        d._check_tools()
        assert d.tools_box.isHidden() and d.ok.isEnabled()
    finally:
        d.reject()


def test_a_glibc_too_old_stops_the_install_with_no_command(tmp_path, monkeypatch):
    monkeypatch.setattr(hostlibs, "glibc_problem", lambda *a: "This system's C library is glibc 2.36.")
    d = _dialog(tmp_path, monkeypatch)
    try:
        assert not d.ok.isEnabled() and "2.36" in d.tools_text.text()
        assert d.tools_command.isHidden()
    finally:
        d.reject()


def test_a_missing_vulkan_driver_is_said_but_does_not_hold_the_install(tmp_path, monkeypatch):
    monkeypatch.setattr(hostlibs, "vulkan_missing",
                        lambda *a, **k: [hostlibs.VulkanDriver(INTEL.name,
                                                               hostlibs.VULKAN_DRIVERS["8086"][1])])
    d = _dialog(tmp_path, monkeypatch)
    try:
        assert not d.tools_box.isHidden() and d.ok.isEnabled()
        assert d.tools_command.text() == "sudo pacman -S --needed vulkan-intel"
        assert "draw slowly or not at all" in d.tools_text.text()
    finally:
        d.reject()


# ── a build's own minimum (R87) ──────────────────────────────────────────────

@pytest.mark.parametrize("version, ok", [((2, 34), False), ((2, 35), True), ((2, 36), True)])
def test_a_build_made_for_glibc_2_35_runs_on_ubuntu_22_04(real, version, ok):
    # The builder's glibc235.h: run on Ubuntu 22.04 and Debian 12 (12-15).
    problem = real.glibc_problem(version, (2, 35))
    assert (problem is None) == ok
    if not ok:
        assert "2.35" in problem and "Ubuntu 22.04" in problem and "too old" not in problem


def _raw_wine(**more):
    raw = {"id": "12.0-rc1-r6", "version": "12.0-rc1", "url": "https://example.invalid/w.tar.zst",
           "sha256": "0" * 64, "size": 1, "revision": 6}
    raw.update(more)
    return raw


def test_the_catalog_reads_a_builds_glibc_and_defaults_to_2_38():
    from affinity_manager.setup import catalog
    assert catalog._wine(_raw_wine()).glibc == (2, 38)
    assert catalog._wine(_raw_wine(glibc="2.35")).glibc == (2, 35)
    with pytest.raises(catalog.CatalogError, match="glibc"):
        catalog._wine(_raw_wine(glibc="new"))


def test_require_uses_the_minimum_it_is_given(real, monkeypatch):
    seen = []
    monkeypatch.setattr(hostlibs, "glibc_problem", lambda version, minimum: seen.append(minimum))
    hostlibs.require(InstallError, known=frozenset(lib.soname for lib in hostlibs.LIBRARIES),
                     dirs=(), glibc=(2, 35))
    assert seen == [(2, 35)]
