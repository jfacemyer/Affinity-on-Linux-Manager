"""Which GPU Affinity runs on (decision 13).

The system default unless he chooses one. A choice is saved in the prefix by
vendor, device and PCI address -- never a list position, which changes when
a card is added or a driver loads in another order -- and found again by
address first, then by vendor and device (the same card in another slot).
At launch it becomes the variables the driver in charge reads:

  Mesa (amdgpu, radeon, i915, xe, nouveau)  DRI_PRIME=pci-0000_03_00_0 for
      OpenGL, MESA_VK_DEVICE_SELECT=vendor:device for Vulkan (the renderer
      the manager sets, and vkd3d-proton), with
      MESA_VK_DEVICE_SELECT_FORCE_DEFAULT_DEVICE=1 so Vulkan lists only that
      GPU: without it Affinity still saw the other one, and the old launcher
      set it too.
  NVIDIA's own driver  the PRIME render offload variables.

A laptop whose display runs on its integrated GPU while a faster one sits
idle gets a suggestion on the GPU row, never a switch made for him.

A prefix the old installer made may carry its choice in .gpu_config
("nvidia_0", "amd_1", "intel_0" or "auto": a maker and a place among that
maker's cards in PCI order). Until a choice is made here, that one is kept
(queue O4, his word 2026-12-15: keep the previous choice, offer the others).
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

CHOICE_FILE = ".affinity-manager-gpu"
OLD_CHOICE_FILE = ".gpu_config"         # the old installer's
DEFAULT_MARK = "default"                # chosen here: the system default, over an old choice
OLD_MAKERS = {"nvidia": "10de", "amd": "1002", "intel": "8086"}
PCI_IDS = (Path("/usr/share/hwdata/pci.ids"), Path("/usr/share/misc/pci.ids"))
VENDORS = {"8086": "Intel", "1002": "AMD", "10de": "NVIDIA"}
MESA_DRIVERS = {"amdgpu", "radeon", "i915", "xe", "nouveau"}


@dataclass(frozen=True)
class Gpu:
    pci: str                # "0000:0b:00.0"
    vendor: str             # "8086"
    device: str             # "56a1"
    driver: str             # "i915", "amdgpu", "nvidia", ...
    boot_vga: bool          # drives the boot display: the system's default
    integrated: bool
    name: str               # "Intel DG2 [Arc A750]", or "Intel GPU 8086:56a1"

    @property
    def key(self) -> str:
        return f"{self.vendor}:{self.device}@{self.pci}"

    @property
    def label(self) -> str:
        kind = "integrated" if self.integrated else "discrete"
        return f"{self.name} ({kind}, {self.driver or 'no driver'})"


def _read(path: Path) -> str:
    try:
        return path.read_text().strip()
    except OSError:
        return ""


def _names(vendor: str, device: str, ids: tuple[Path, ...] = PCI_IDS) -> str:
    """The device's name from the PCI ID list, or an empty string."""
    for path in ids:
        try:
            lines = path.read_text(errors="replace").splitlines()
        except OSError:
            continue
        inside = False
        for line in lines:
            if not line or line.startswith("#"):
                continue
            if not line.startswith("\t"):
                if inside:
                    return ""
                inside = line[:4].lower() == vendor
            elif inside and not line.startswith("\t\t") and line[1:5].lower() == device:
                return line[5:].strip()
        return ""
    return ""


def _integrated(pci: str, vendor: str, driver: str, dev: Path) -> bool:
    """On the CPU, roughly: Intel's at 00:02.0, or an AMD GPU with only a
    carve-out of video memory. NVIDIA's are never."""
    if vendor == "8086":
        return pci.endswith(":00:02.0")
    if vendor == "1002" and driver == "amdgpu":
        vram = _read(dev / "mem_info_vram_total")
        return vram.isdigit() and int(vram) < 2 * 1024 ** 3
    return False


def listing(sys_root: Path = Path("/sys"), ids: tuple[Path, ...] = PCI_IDS) -> list[Gpu]:
    """Every display-class PCI device with a DRM card, the default first."""
    out: dict[str, Gpu] = {}
    for card in sorted((sys_root / "class" / "drm").glob("card[0-9]*")):
        if "-" in card.name:
            continue                    # a connector (card1-DP-1), not a card
        dev = (card / "device").resolve()
        if not _read(dev / "class").startswith("0x03"):
            continue
        pci = dev.name
        vendor = _read(dev / "vendor").removeprefix("0x").lower()
        device = _read(dev / "device").removeprefix("0x").lower()
        driver_link = dev / "driver"
        driver = driver_link.resolve().name if driver_link.exists() else ""
        named = _names(vendor, device, ids)
        maker = VENDORS.get(vendor, f"GPU {vendor}")
        name = f"{maker} {named}" if named else f"{maker} GPU {vendor}:{device}"
        out[pci] = Gpu(pci, vendor, device, driver, _read(dev / "boot_vga") == "1",
                       _integrated(pci, vendor, driver, dev), name)
    return sorted(out.values(), key=lambda g: (not g.boot_vga, g.pci))


def default(gpus: list[Gpu]) -> Gpu | None:
    return next((g for g in gpus if g.boot_vga), gpus[0] if gpus else None)


def find(key: str | None, gpus: list[Gpu]) -> Gpu | None:
    """The GPU a saved choice names: same address and IDs, else the same IDs
    anywhere (moved to another slot); None when it is not there."""
    if not key or "@" not in key:
        return None
    ids, pci = key.split("@", 1)
    exact = [g for g in gpus if g.pci == pci and f"{g.vendor}:{g.device}" == ids]
    if exact:
        return exact[0]
    same = [g for g in gpus if f"{g.vendor}:{g.device}" == ids]
    return same[0] if same else None


def old_choice(prefix, gpus: list[Gpu] | None = None) -> Gpu | None:
    """The GPU the old installer's .gpu_config names, found among these (the
    old installer's own fallback for a place past the end: the maker's
    first); None for "auto", no file, or no card of that maker."""
    text = _read(Path(prefix).expanduser() / OLD_CHOICE_FILE).lower()
    maker, _, place = text.partition("_")
    vendor = OLD_MAKERS.get(maker)
    if vendor is None or not place.isdigit():
        return None
    found = listing() if gpus is None else gpus
    same = sorted((g for g in found if g.vendor == vendor), key=lambda g: g.pci)
    if not same:
        return None
    return same[int(place)] if int(place) < len(same) else same[0]


def chosen_here(prefix) -> bool:
    """Whether a choice was made in the manager (the default included)."""
    return bool(_read(Path(prefix).expanduser() / CHOICE_FILE))


def chosen(prefix, gpus: list[Gpu] | None = None) -> str | None:
    """The saved choice for a prefix, or None for the system default: the
    manager's, else the old installer's."""
    text = _read(Path(prefix).expanduser() / CHOICE_FILE)
    if text:
        return None if text == DEFAULT_MARK else text
    old = old_choice(prefix, gpus)
    return old.key if old is not None else None


def choose(prefix, gpu: Gpu | None) -> None:
    """Save (or, with None, forget) the choice. A file in the prefix, not the
    registry, so it travels with clones and needs no stopped Wine: it only
    changes how Affinity is launched. Choosing the default over an old
    installer's choice is saved too, or the old one would come back."""
    prefix = Path(prefix).expanduser()
    path = prefix / CHOICE_FILE
    if gpu is not None:
        path.write_text(gpu.key + "\n")
    elif _read(prefix / OLD_CHOICE_FILE).lower() not in ("", "auto"):
        path.write_text(DEFAULT_MARK + "\n")
    else:
        path.unlink(missing_ok=True)


def env_for(gpu: Gpu | None) -> dict[str, str]:
    """The launch variables that put Affinity on this GPU."""
    if gpu is None:
        return {}
    if gpu.driver == "nvidia":
        if gpu.boot_vga:
            return {}                   # it is the default already; offload is for the other case
        return {"__NV_PRIME_RENDER_OFFLOAD": "1", "__GLX_VENDOR_LIBRARY_NAME": "nvidia",
                "__VK_LAYER_NV_optimus": "NVIDIA_only"}
    return {"DRI_PRIME": "pci-" + gpu.pci.replace(":", "_").replace(".", "_"),
            "MESA_VK_DEVICE_SELECT": f"{gpu.vendor}:{gpu.device}",
            "MESA_VK_DEVICE_SELECT_FORCE_DEFAULT_DEVICE": "1"}


def launch_env(prefix, gpus: list[Gpu] | None = None) -> dict[str, str]:
    """For commands.launch_env: the chosen GPU's variables, or nothing for
    the default or a chosen GPU that is no longer there."""
    found = listing() if gpus is None else gpus
    key = chosen(prefix, found)
    if key is None:
        return {}
    return env_for(find(key, found))


def suggestion(gpus: list[Gpu]) -> Gpu | None:
    """On a hybrid laptop, the faster GPU when the display runs on the
    integrated one: offered, never applied."""
    first = default(gpus)
    if first is None or not first.integrated:
        return None
    return next((g for g in gpus if not g.integrated and g.driver), None)


OPENCL_ADVICE = {
    "8086": "Intel's OpenCL driver is the compute runtime (intel-compute-runtime, or "
            "intel-opencl-icd on Debian and Ubuntu)",
    "1002": "AMD's OpenCL driver is ROCm's (rocm-opencl-runtime), or Mesa's rusticl",
    "10de": "NVIDIA's OpenCL comes with its driver (the opencl-nvidia or "
            "libnvidia-compute package)",
}


def opencl_advice(gpu: Gpu | None) -> str:
    if gpu is None:
        return "install your GPU maker's OpenCL driver"
    return OPENCL_ADVICE.get(gpu.vendor, "install your GPU maker's OpenCL driver")
