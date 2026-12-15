"""Start and check (item 16, part 2): start Affinity, watch it come up, say
what it is really using, then leave it open.

Affinity's Log.txt records failures ("[OpenCL] Not available", renderer
errors) but almost nothing about a good start, so the positive answers come
from the running process itself, read-only from /proc:

  /proc/<pid>/maps    which files are mapped: vkd3d-proton's d3d12.dll from
                      beside Affinity.exe (or Wine's own), the Vulkan driver
                      (a GPU's, or lavapipe, which is the CPU), the OpenCL
                      driver, the Affinity on Linux loader's assemblies.
  /proc/<pid>/fdinfo  the GPU driver holding a DRM client (xe, i915, amdgpu,
                      nvidia...), which is "GPU used" without asking the GPU.

Ready means: the Affinity.exe of this prefix exists, its Log.txt has been
written since the start, the renderer is up (d3d12.dll is mapped), and its
CPU has been quiet for a few seconds -- or, with no renderer to see, quiet
for longer. (A "Setting screen DPI" line was tried as the interface marker
and is not written by every prefix.) Nothing is attached to the process
and nothing is sent to it. A finding that cannot be made says "unknown",
never "fine".
"""

from __future__ import annotations

import json
import os
import re
import time
from collections.abc import Callable
from dataclasses import asdict, dataclass, field
from pathlib import Path

from . import liveness, probe

OK, PROBLEM, UNKNOWN = "ok", "problem", "unknown"
READY_TIMEOUT = 240.0
QUIET_SECONDS = 3.0
QUIET_SECONDS_NO_RENDERER = 10.0
QUIET_TICKS_PER_SECOND = 10        # under a tenth of one core counts as quiet
SAMPLE = 0.5
# Harmless: Wine's SetColorSpace1 stub refusing plain sRGB (performance notes).
HARMLESS = ("DXRenderer.cpp(1014)",
            # Wine has no per-user color profiles (WCS); Affinity carries on.
            "ColourProfileManager.cpp",
            # No tablet attached: Affinity reports it and carries on.
            "Wintab: ")

VULKAN_DRIVERS = {
    "libvulkan_intel_hasvk": "Intel", "libvulkan_intel": "Intel", "libvulkan_radeon": "AMD (RADV)", "amdvlk": "AMD (AMDVLK)",
    "libnvidia-glcore": "NVIDIA", "libGLX_nvidia": "NVIDIA", "libvulkan_nouveau": "NVIDIA (NVK)",
    "libvulkan_lvp": "lavapipe",
}
OPENCL_DRIVERS = {
    "libigdrcl": "Intel compute runtime", "libamdocl": "AMD ROCm", "libRusticlOpenCL": "Rusticl",
    "libMesaOpenCL": "Clover", "libnvidia-opencl": "NVIDIA",
}


@dataclass
class Finding:
    what: str
    state: str
    detail: str


@dataclass
class Report:
    prefix: str
    started: str                         # ISO time of the start
    pid: int | None = None
    ready_after: float | None = None     # seconds from start to ready
    outcome: str = ""                    # one sentence for the user
    running: bool = False                # Affinity still running when the check ended
    # Running, but showing no window at all (queue O10): the case the old
    # launcher answered by resetting the profile. Offered, never done.
    no_window: bool = False
    findings: list[Finding] = field(default_factory=list)
    log_errors: list[str] = field(default_factory=list)

    @property
    def worst(self) -> str:
        states = {f.state for f in self.findings}
        return PROBLEM if PROBLEM in states else UNKNOWN if UNKNOWN in states else OK


# ── who is running ───────────────────────────────────────────────────────────

def affinity_anywhere(proc_root: str = "/proc") -> list[tuple[int, str]]:
    """[(pid, WINEPREFIX)] of every Affinity.exe on the machine, whatever its
    prefix. By comm, never by command line (which matches the searcher)."""
    out = []
    root = Path(proc_root)
    try:
        entries = [e for e in root.iterdir() if e.name.isdigit()]
    except OSError:
        return out
    for e in entries:
        try:
            if (e / "comm").read_text().strip() != "Affinity.exe":
                continue
            env = (e / "environ").read_bytes().split(b"\0")
        except OSError:
            continue
        prefix = next((i[11:].decode("utf-8", "replace") for i in env
                       if i.startswith(b"WINEPREFIX=")), "")
        out.append((int(e.name), prefix))
    return sorted(out)


def log_path(prefix: Path) -> Path | None:
    users = Path(prefix) / "drive_c" / "users"
    for name in [probe.windows_user(prefix) or "", os.environ.get("USER", "")]:
        if name:
            p = users / name / "AppData/Roaming/Affinity/Affinity/3.0/Log.txt"
            if p.parent.is_dir():
                return p
    # Before the first start there is no Log.txt yet, but its folder may be.
    found = sorted(users.glob("*/AppData/Roaming/Affinity/Affinity/3.0"))
    return found[0] / "Log.txt" if found else None


def _read(path: Path | None) -> str:
    try:
        return path.read_text(errors="replace") if path else ""
    except OSError:
        return ""


def _cpu_ticks(pid: int, proc_root: str = "/proc") -> int | None:
    try:
        raw = Path(f"{proc_root}/{pid}/stat").read_text()
        fields = raw[raw.rindex(")") + 2:].split()
        return int(fields[11]) + int(fields[12])
    except (OSError, ValueError, IndexError):
        return None


# ── waiting ──────────────────────────────────────────────────────────────────

def wait_ready(prefix: Path, started: float, *, timeout: float = READY_TIMEOUT,
               proc_root: str = "/proc", clock: Callable[[], float] = time.monotonic,
               sleep: Callable[[float], None] = time.sleep,
               cancelled: Callable[[], bool] = lambda: False) -> tuple[int | None, float | None, str]:
    """(pid, seconds to ready, outcome). started is time.time() at launch;
    the deadline runs on the monotonic clock."""
    t0 = clock()
    log = log_path(prefix)
    pid = None
    last = None
    quiet_since = None
    while clock() - t0 < timeout:
        if cancelled():
            return pid, None, "The check was stopped."
        pids = liveness.scan(prefix, proc_root).running_pids
        affinity = [p for p, _ in affinity_anywhere(proc_root) if p in pids]
        if pid is None and affinity:
            pid = affinity[0]
        if pid is not None and not Path(f"{proc_root}/{pid}").exists():
            return pid, None, "Affinity closed during startup."
        if pid is not None:
            log = log or log_path(prefix)
            written = False
            try:
                written = bool(log) and log.stat().st_mtime >= started - 1
            except OSError:
                pass
            drawing = any(m.lower().endswith("/d3d12.dll") for m in _maps(pid, proc_root))
            ticks = _cpu_ticks(pid, proc_root)
            now = clock()
            if ticks is not None and last is not None:
                rate = (ticks - last[0]) / max(now - last[1], 1e-3)
                if rate < QUIET_TICKS_PER_SECOND:
                    quiet_since = quiet_since if quiet_since is not None else now
                else:
                    quiet_since = None
            if ticks is not None:
                last = (ticks, now)
            need = QUIET_SECONDS if drawing else QUIET_SECONDS_NO_RENDERER
            if written and quiet_since is not None and now - quiet_since >= need:
                return pid, round(quiet_since - t0, 1), "Affinity is up."
        sleep(SAMPLE)
    if pid is None:
        return None, None, f"Affinity did not start within {int(timeout)} seconds."
    return pid, None, f"Affinity started but was still busy after {int(timeout)} seconds."


# ── what it is using ─────────────────────────────────────────────────────────

def _maps(pid: int, proc_root: str) -> list[str]:
    try:
        lines = Path(f"{proc_root}/{pid}/maps").read_text(errors="replace").splitlines()
    except OSError:
        return []
    return sorted({ln.split(None, 5)[5] for ln in lines if len(ln.split(None, 5)) == 6})


GPU_VENDORS = {"0x8086": "Intel", "0x1002": "AMD", "0x10de": "NVIDIA"}


def _gpu_drivers(pid: int, proc_root: str, sys_root: str = "/sys") -> list[str]:
    """"i915, Intel GPU 0000:0b:00.0 (8086:56a1)" for each DRM device held."""
    held: dict[str, str] = {}
    for f in Path(f"{proc_root}/{pid}/fdinfo").glob("*"):
        try:
            fields = dict(ln.split(":", 1) for ln in f.read_text(errors="replace").splitlines()
                          if ":" in ln)
        except OSError:
            continue
        driver = fields.get("drm-driver", "").strip()
        if driver:
            held[fields.get("drm-pdev", "").strip()] = driver
    out = []
    for pdev, driver in sorted(held.items()):
        dev = Path(sys_root) / "bus/pci/devices" / pdev
        try:
            vendor = (dev / "vendor").read_text().strip()
            device = (dev / "device").read_text().strip()
            out.append(f"{driver}, {GPU_VENDORS.get(vendor, 'a')} GPU {pdev} "
                       f"({vendor[2:]}:{device[2:]})")
        except OSError:
            out.append(f"{driver} {pdev}".strip())
    return out


# The GPU maker a kernel driver serves, and the one each Vulkan driver drives.
DRM_VENDORS = {"i915": "Intel", "xe": "Intel", "amdgpu": "AMD", "radeon": "AMD",
               "nouveau": "NVIDIA", "nvidia": "NVIDIA", "nvidia-drm": "NVIDIA"}
VULKAN_VENDORS = {"Intel": "Intel", "AMD (RADV)": "AMD", "AMD (AMDVLK)": "AMD",
                  "NVIDIA": "NVIDIA", "NVIDIA (NVK)": "NVIDIA"}


def _held_vendors(pid: int, proc_root: str, sys_root: str = "/sys") -> set[str]:
    """The makers of the GPUs whose render nodes Affinity holds open."""
    out = set()
    for f in Path(f"{proc_root}/{pid}/fdinfo").glob("*"):
        try:
            fields = dict(ln.split(":", 1) for ln in f.read_text(errors="replace").splitlines()
                          if ":" in ln)
        except OSError:
            continue
        driver = fields.get("drm-driver", "").strip()
        if not driver:
            continue
        vendor = DRM_VENDORS.get(driver)
        if vendor is None:
            try:
                code = (Path(sys_root) / "bus/pci/devices" / fields.get("drm-pdev", "").strip()
                        / "vendor").read_text().strip()
                vendor = GPU_VENDORS.get(code)
            except OSError:
                vendor = None
        if vendor:
            out.add(vendor)
    return out


def _all(paths: list[str], table: dict[str, str]) -> list[str]:
    """Every driver of the table in the map, in its order, once each."""
    found: list[str] = []
    for p in paths:
        base = p.rsplit("/", 1)[-1]
        for key, name in table.items():
            if base.startswith(key):
                if name not in found:
                    found.append(name)
                break
    return found


def _vulkan_finding(maps: list[str], held: set[str]) -> Finding:
    """The Vulkan loader maps every installed driver into the process
    (measured: intel, intel_hasvk, lvp and radeon in one), so the first in
    the map says nothing (R36). The one that counts is the one for the GPU
    whose render node Affinity holds; holding none, with lavapipe loaded,
    is the slow software fallback."""
    loaded = _all(maps, VULKAN_DRIVERS)
    if not loaded:
        return Finding("Vulkan", UNKNOWN, "No Vulkan driver is loaded.")
    used = [name for name in loaded if VULKAN_VENDORS.get(name) in held]
    if used:
        return Finding("Vulkan", OK, f"Vulkan runs on the {' and '.join(used)} driver.")
    if "lavapipe" in loaded:
        return Finding("Vulkan", PROBLEM, "Vulkan runs on lavapipe, the CPU: Affinity holds no "
                       "GPU that a loaded Vulkan driver serves.")
    return Finding("Vulkan", UNKNOWN, f"Vulkan drivers are loaded ({', '.join(loaded)}), but "
                   "Affinity holds no GPU that one of them serves.")


def _first(paths: list[str], table: dict[str, str]) -> str | None:
    for p in paths:
        base = p.rsplit("/", 1)[-1]
        for key, name in table.items():
            if base.startswith(key):
                return name
    return None


def evidence(prefix: Path, pid: int, log_text: str, proc_root: str = "/proc") -> list[Finding]:
    maps = _maps(pid, proc_root)
    if not maps:
        return [Finding("Process", UNKNOWN, "Affinity's memory map could not be read.")]
    # The map lists real paths; a prefix reached through a symlink must be
    # compared by its real path too.
    app = str(probe.affinity_dir(Path(prefix).resolve())).rstrip("/") + "/"
    out = []

    d3d12 = [p for p in maps if p.lower().endswith("/d3d12.dll")]
    if any(p.startswith(app) for p in d3d12):
        out.append(Finding("vkd3d-proton", OK, "Affinity loaded vkd3d-proton's d3d12.dll."))
    elif d3d12:
        out.append(Finding("vkd3d-proton", PROBLEM, "Affinity loaded Wine's own d3d12.dll, "
                           "not vkd3d-proton: check the d3d12 overrides."))
    else:
        out.append(Finding("vkd3d-proton", UNKNOWN, "No d3d12.dll is loaded yet."))

    out.append(_vulkan_finding(maps, _held_vendors(pid, proc_root)))

    gpus = _gpu_drivers(pid, proc_root)
    out.append(Finding("GPU", OK, f"Affinity holds the GPU through {', '.join(gpus)}.") if gpus
               else Finding("GPU", UNKNOWN, "Affinity holds no GPU device the kernel reports."))

    if "[OpenCL] Not available" in log_text:
        out.append(Finding("OpenCL", PROBLEM, "Affinity says OpenCL is not available."))
    else:
        cl = _first(maps, OPENCL_DRIVERS)
        out.append(Finding("OpenCL", OK, f"OpenCL runs on {cl}.") if cl
                   else Finding("OpenCL", UNKNOWN, "No OpenCL driver is loaded (yet)."))

    names = {p.rsplit("/", 1)[-1].lower() for p in maps}
    if {"aol-loader.dll", "aol-fixes.dll"} <= names:
        out.append(Finding("Loader", OK, "The Affinity on Linux loader and its fixes are loaded."))
    elif "aol-loader.dll" in names:
        out.append(Finding("Loader", PROBLEM, "The loader is loaded but its fixes are not."))
    elif (probe.affinity_dir(prefix) / "aol-loader.dll").is_file():
        out.append(Finding("Loader", PROBLEM, "The loader is installed but did not load: was "
                           "Affinity started without affinity-on-linux.exe?"))
    else:
        out.append(Finding("Loader", UNKNOWN, "The loader is not installed."))
    return out


ERROR_WORDS = re.compile(r"error|exception|fail|e_notimpl|not available", re.IGNORECASE)


def log_errors(text: str) -> list[str]:
    return [ln.strip() for ln in text.splitlines()
            if ERROR_WORDS.search(ln) and not any(h in ln for h in HARMLESS)][:40]


# ── the whole check ──────────────────────────────────────────────────────────

class Refused(RuntimeError):
    """The message is for the user."""


def _has_window(pid: int) -> bool | None:
    from .setup import raisewindow
    return raisewindow.has_window(pid)


def run(prefix: Path, launch: Callable[[], object], *, proc_root: str = "/proc",
        wait: Callable[..., tuple[int | None, float | None, str]] = wait_ready,
        cancelled: Callable[[], bool] = lambda: False,
        has_window: Callable[[int], bool | None] = _has_window) -> Report:
    prefix = Path(prefix).expanduser()
    running = affinity_anywhere(proc_root)
    if running:
        where = ", ".join(sorted({Path(p).name or "?" for _, p in running}))
        raise Refused(f"Affinity is already running ({where}). Close it first: a check "
                      "starts Affinity itself, and a second Affinity can take the first down.")
    started = time.time()
    report = Report(str(prefix), time.strftime("%Y-%m-%dT%H:%M:%S", time.localtime(started)))
    launch()
    pid, ready, outcome = wait(prefix, started, proc_root=proc_root, cancelled=cancelled)
    report.pid, report.ready_after, report.outcome = pid, ready, outcome
    text = _read(log_path(prefix))
    report.log_errors = log_errors(text)
    report.running = pid is not None and Path(f"{proc_root}/{pid}").exists()
    if pid is not None and report.running:
        report.findings = evidence(prefix, pid, text, proc_root)
        if has_window(pid) is False:
            report.no_window = True
            report.findings.insert(0, Finding(
                "Window", PROBLEM, "Affinity is running but shows no window. A damaged profile "
                "can do this; starting with a fresh one (yours kept aside) is offered."))
    if ready is None:
        # Never seen, or seen and gone (a crash during startup), is a problem;
        # still running but not settled in time is unknown.
        report.findings.insert(0, Finding("Startup", UNKNOWN if report.running else PROBLEM, outcome))
    else:
        report.findings.insert(0, Finding("Startup", OK, f"Ready after {ready:.0f} seconds."))
    return report


KEEP = 10      # results kept per prefix; only the newest is ever shown


def saved(prefix, folder: Path) -> list[tuple[Path, dict]]:
    """This prefix's saved results, oldest first.

    Exactly <folder name>-<timestamp>.json: "Test-*" would also match
    "Test-2-...". And each result names its prefix, which settles two
    prefixes with the same folder name in different places."""
    prefix = Path(prefix).expanduser().resolve()
    pattern = re.compile(re.escape(prefix.name) + r"-\d{4}-\d{2}-\d{2}T\d{6}\.json")
    out = []
    for f in sorted(Path(folder).glob(f"{glob_escape(prefix.name)}-*.json")):
        if not pattern.fullmatch(f.name):
            continue
        try:
            data = json.loads(f.read_text())
        except (OSError, ValueError):
            continue
        if isinstance(data, dict) and \
                Path(str(data.get("prefix", ""))).expanduser().resolve() == prefix:
            out.append((f, data))
    return out


def glob_escape(text: str) -> str:
    """A folder name as a literal glob ("[draft] 3" holds brackets)."""
    return re.sub(r"([*?\[])", r"[\1]", text)


def save(report: Report, folder: Path, keep: int = KEEP) -> Path:
    """Kept with its date, one file per check, and the oldest past the
    newest `keep` of this prefix's deleted."""
    folder.mkdir(parents=True, exist_ok=True)
    name = f"{Path(report.prefix).name}-{report.started.replace(':', '')}.json"
    path = folder / name
    path.write_text(json.dumps(asdict(report), indent=2) + "\n")
    for old, _data in saved(report.prefix, folder)[:-keep]:
        old.unlink(missing_ok=True)
    return path


def summary(report: Report) -> str:
    lines = [report.outcome, ""]
    marks = {OK: "OK", PROBLEM: "Problem", UNKNOWN: "Unknown"}
    lines += [f"{marks[f.state]}: {f.what}. {f.detail}" for f in report.findings]
    if report.log_errors:
        lines += ["", "Affinity's log reports:"] + [f"  {e}" for e in report.log_errors[:8]]
    if report.running:
        lines += ["", "Check done. You can close Affinity or keep using it."]
    return "\n".join(lines)
