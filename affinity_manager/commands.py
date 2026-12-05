"""Every way a given prefix can be run, as a command you can copy or execute.

A prefix is not one configuration. It usually holds several Wine builds, and
Affinity can be started through the plugin hook, directly, or through the
file-manager handler -- each of which behaves differently and is the right
answer to a different question. Working out the incantation by hand, correctly,
every time is how people end up running the wrong Wine and drawing conclusions
from it.

Each entry carries both an argv/env pair for running and a ready-to-paste shell
line, built from the same data so the thing you copy is the thing that runs.
"""

from __future__ import annotations

import os
import re
import shlex
import shutil
import subprocess
from pathlib import Path

from . import probe

# Affinity deadlocks at startup when OpenCL initialises on a real GPU, on Wine
# 11.11 to 11.18. The Affinity patch set fixes it from 11.19 (its OpenCL event
# callback patch), so launches on those builds leave opencl alone and Affinity's
# own preference decides. A build whose version cannot be read -- system wine --
# keeps it off. A build the catalog lists follows its "opencl" field instead.
AFFINITY_ENV = {"WINEDLLOVERRIDES": "opencl=d"}
OPENCL_DEADLOCK = ((11, 11), (11, 19))
DEADLOCKS = "it deadlocks Affinity on this Wine build"


def wine_build_version(build: str):
    """(major, minor) from a build name, or None: "ElementalWarrior-wine-11.19"
    (the old installer's folders) or "11.22-r3" (the shared store's)."""
    name = Path(str(build)).name
    m = re.search(r"wine-(\d+)\.(\d+)", name) or re.fullmatch(r"(\d+)\.(\d+)(?:-r\d+)?", name)
    return (int(m.group(1)), int(m.group(2))) if m else None


def launch_wine(prefix) -> tuple[str, Path]:
    """(build name, wine binary) a launch of this prefix runs: the build the
    Wine link points to, or the prefix's first Wine build when the link is
    missing or broken. FileNotFoundError when it has no Wine at all."""
    prefix = Path(prefix).expanduser()
    link = probe.wine_link(prefix) or prefix / probe.WINE_LINKS[1]
    wine = link / "bin" / "wine"
    if wine.is_file():
        return link.resolve().name, wine
    builds = probe.wine_builds(prefix)
    if not builds:
        raise FileNotFoundError(f"No Wine build in {prefix}")
    return builds[0], prefix / builds[0] / "bin" / "wine"


def opencl_off(build: str, catalog=None) -> str | None:
    """Why Affinity runs with OpenCL off on this Wine build, or None when
    OpenCL is left to Affinity. The one place this is decided: launch_env
    applies it and the state panel's OpenCL row reports it, so the two cannot
    disagree."""
    name = Path(str(build)).name
    if catalog is None:
        from .setup import catalog as catalog_mod
        try:
            catalog = catalog_mod.load()
        except (OSError, ValueError):
            catalog = None
    listed = catalog.wine_by_id(name) if catalog is not None else None
    if listed is not None:
        return DEADLOCKS if listed.opencl == "off" else None
    version = wine_build_version(name)
    if version is None:
        return "this Wine build's version cannot be read, and OpenCL deadlocks Affinity on some"
    low, high = OPENCL_DEADLOCK
    return DEADLOCKS if low <= version < high else None


def affinity_env(build: str, catalog=None) -> dict:
    """Environment Affinity is launched with on this Wine build."""
    return dict(AFFINITY_ENV) if opencl_off(build, catalog) else {}


# What the installer launches Affinity with on the Vulkan renderer (its
# get_vulkan_runtime_env_vars and launch environment). A menu entry the manager
# writes has to carry the same, or Affinity started from the menu runs
# differently from Affinity started by the installer: on KWin/Xwayland, with
# present_wait left on, its menus did not draw at all (discussion #216).
VULKAN_ENV = {
    "WINEDEBUG": "-all",
    "DXVK_ASYNC": "0",
    "DXVK_CONFIG": "d3d9.deferSurfaceCreation = True; d3d9.shaderModel = 1",
    "DXVK_LOG_LEVEL": "none",
    "VKD3D_DEBUG": "none",
    "VKD3D_FEATURE_LEVEL": "12_1",
    "VKD3D_SHADER_DEBUG": "none",
    "VKD3D_SHADER_MODEL": "6_5",
}
D3D12_OVERRIDES = "d3d12=n,b;d3d12core=n,b"


def runtime_env(prefix, session_type=None, nvidia=None) -> dict:
    """The installer's Vulkan runtime environment, for a prefix on the Vulkan
    renderer (or with none set, which the installer treats as Vulkan). Empty
    for a prefix set to gl or gdi. The session type is read when the entry is
    written, as the installer does."""
    from . import renderer
    chosen = (renderer.renderer_setting(prefix) or "vulkan").lower()
    if chosen != "vulkan":
        return {}
    if session_type is None:
        session_type = os.environ.get("XDG_SESSION_TYPE", "")
    if nvidia is None:
        nvidia = Path("/proc/driver/nvidia").exists()
    env = dict(VULKAN_ENV)
    env["WINEDLLOVERRIDES"] = D3D12_OVERRIDES
    if session_type.lower() == "wayland":
        env["VKD3D_DISABLE_EXTENSIONS"] = "VK_KHR_present_id,VK_KHR_present_wait"
        if nvidia:
            env["VKD3D_CONFIG"] = "swapchain_legacy"
    else:
        env["VKD3D_DISABLE_EXTENSIONS"] = "VK_KHR_present_id"
    return env


def launch_env(prefix, build: str, **kwargs) -> dict:
    """Everything Affinity in this prefix is launched with on this build:
    WINEPREFIX, the Vulkan runtime environment and the OpenCL guard, with the
    DLL overrides of both joined rather than one replacing the other."""
    env = {"WINEPREFIX": str(prefix), **runtime_env(prefix, **kwargs)}
    # A Wine link names no version ("Affinity-on-Linux-Wine"): the build it
    # points to does. Read from the link's name, every manager-built prefix
    # launched with OpenCL off.
    link = Path(prefix) / str(build)
    if link.is_symlink():
        build = link.resolve().name
    for key, value in affinity_env(build).items():
        if key == "WINEDLLOVERRIDES" and env.get(key):
            value = f"{env[key]};{value}"
        env[key] = value
    env.update(user_env(prefix))
    from . import gpus
    env.update(gpus.launch_env(prefix))         # the GPU chosen for it, if any (decision 13)
    return env


def user_env(prefix) -> dict:
    """USER for a prefix that runs under a fixed Windows user name (an AppImage
    install): Wine names the Windows user after it."""
    name = probe.windows_user(prefix)
    return {"USER": name} if name else {}


class Command:
    __slots__ = ("group", "label", "detail", "argv", "env", "risky")

    def __init__(self, group, label, detail, argv, env=None, risky=False):
        self.group = group
        self.label = label
        self.detail = detail
        self.argv = [str(a) for a in argv]
        self.env = dict(env or {})
        # Risky ones are not run on a double-click, because "shut the prefix
        # down" next to "launch" in a list is an accident waiting to happen.
        self.risky = risky

    @property
    def shell(self) -> str:
        env = " ".join(f"{k}={shlex.quote(v)}" for k, v in sorted(self.env.items()))
        cmd = " ".join(shlex.quote(a) for a in self.argv)
        return f"{env} {cmd}".strip()

    def run(self) -> subprocess.Popen:
        env = dict(os.environ)
        env.update(self.env)
        return subprocess.Popen(
            self.argv,
            env=env,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            start_new_session=True,
        )


def _wine_binaries(prefix: Path) -> list[tuple[str, Path]]:
    """(label, wine binary) for every Wine this prefix can use.

    The prefix's own builds first, because those are the ones AffinityOnLinux
    installed and the ones Affinity is meant to run on. System wine is offered
    last and only if present -- it will not load Affinity's vkd3d-proton, so
    anything measured on it is measuring Wine's own wined3d fallback instead."""
    out = []
    for name in probe.wine_builds(prefix):
        binary = prefix / name / "bin" / "wine"
        if binary.is_file():
            out.append((name, binary))
    system = shutil.which("wine")
    if system:
        out.append(("system wine (wined3d fallback -- not comparable)", Path(system)))
    return out


def _appimage_commands(prefix: Path) -> list[Command]:
    from . import appimagerun
    out = []
    try:
        out.append(appimagerun.launch_command(prefix))
    except FileNotFoundError as exc:
        out.append(Command("Affinity (AppImage)", "Affinity -- cannot start",
                           str(exc), ["true"]))
    out += appimagerun.tool_commands(prefix)
    out.append(Command(
        group="Other", label="Open the prefix directory",
        detail="The prefix itself, in your file manager.",
        argv=[shutil.which("xdg-open") or "xdg-open", str(prefix)], env={}))
    return out


def for_prefix(prefix) -> list[Command]:
    prefix = Path(prefix).expanduser()
    from . import appimage
    inst = appimage.inspect(prefix)
    if inst is not None and inst.kind == appimage.LINKED:
        return _appimage_commands(prefix)
    app = probe.affinity_dir(prefix)
    base_env = {"WINEPREFIX": str(prefix), **user_env(prefix)}
    commands: list[Command] = []

    launchers = [
        (
            "affinity-on-linux.exe",
            "Affinity, with the fixes",
            "Starts Affinity as the menu and a double-clicked document do: "
            "loads the Affinity on Linux fixes, and hands a document to an "
            "Affinity that is already running.",
        ),
        (
            "AffinityHook.exe",
            "Affinity, with AffinityPluginLoader",
            "An install from before the Affinity on Linux fixes: starts "
            "Affinity through AffinityPluginLoader's hook.",
        ),
        (
            "Affinity.exe",
            "Affinity, without the fixes",
            "Starts Affinity directly. Use this to find out whether a problem "
            "belongs to Affinity or to the fixes.",
        ),
    ]
    for exe_name, label, detail in launchers:
        exe = app / exe_name
        if not exe.is_file():
            continue
        for wine_label, wine in _wine_binaries(prefix):
            commands.append(
                Command(
                    group=f"Affinity ({wine_label})",
                    label=label,
                    detail=detail,
                    argv=[wine, exe],
                    env=launch_env(prefix, wine_label),
                )
            )

    tools = [
        ("winecfg", "Wine configuration", "Drives, graphics, DLL overrides and Windows version.", False),
        ("regedit", "Registry editor", "Where the DLL overrides and the DPI setting actually live.", False),
        ("winefile", "Wine file manager", "Browse the prefix as Windows sees it.", False),
        ("wineboot", "Restart the prefix", "Re-runs prefix initialisation. Closes anything running in it.", True),
        ("winedbg", "Wine debugger", "Attach to a hung Affinity: 'attach 0x<pid>', 'bt all', 'detach'.", False),
    ]
    for wine_label, wine in _wine_binaries(prefix):
        wine_dir = wine.parent
        for tool, label, detail, risky in tools:
            binary = wine_dir / tool
            if not binary.is_file():
                continue
            commands.append(
                Command(
                    group=f"Wine tools ({wine_label})",
                    label=label,
                    detail=detail,
                    argv=[binary],
                    env=base_env,
                    risky=risky,
                )
            )
        server = wine_dir / "wineserver"
        if server.is_file():
            commands.append(
                Command(
                    group=f"Wine tools ({wine_label})",
                    label="Shut the prefix down",
                    detail="wineserver -k. Ends every process in this prefix, "
                    "including anything unsaved. The orderly way to stop it -- "
                    "kill -9 on wineserver orphans the prefix's services.",
                    argv=[server, "-k"],
                    env=base_env,
                    risky=True,
                )
            )

    winetricks = shutil.which("winetricks")
    if winetricks:
        commands.append(
            Command(
                group="Other",
                label="Winetricks",
                detail="Install redistributables and fonts into this prefix.",
                argv=[winetricks],
                env=base_env,
            )
        )

    commands.append(
        Command(
            group="Other",
            label="Open the prefix directory",
            detail="The prefix itself, in your file manager.",
            argv=[shutil.which("xdg-open") or "xdg-open", str(prefix)],
            env={},
        )
    )
    return commands


def grouped(prefix) -> dict[str, list[Command]]:
    out: dict[str, list[Command]] = {}
    for command in for_prefix(prefix):
        out.setdefault(command.group, []).append(command)
    return out


def launch_affinity(prefix, *, wine_build: str | None = None) -> subprocess.Popen:
    """Start Affinity in a prefix.

    Goes through affinity-on-linux.exe when it is there, so the Affinity on
    Linux fixes load and a running Affinity is not joined by a second; then
    AffinityPluginLoader's AffinityHook.exe; then Affinity.exe. opencl is disabled on the builds where,
    on a real GPU, it deadlocks Affinity at startup (Wine 11.11 to 11.18)."""
    prefix = Path(prefix).expanduser()
    from . import appimage, appimagerun
    inst = appimage.inspect(prefix)
    if inst is not None and inst.kind == appimage.LINKED:
        # Wine is inside the AppImage, which knows how to start it.
        return appimagerun.launch_command(prefix).run()
    app = probe.affinity_dir(prefix)
    exe = next((app / n for n in ("affinity-on-linux.exe", "AffinityHook.exe", "Affinity.exe")
                if (app / n).is_file()), None)
    if exe is None:
        raise FileNotFoundError(f"No Affinity found in {prefix}")

    build = wine_build or probe.active_wine(prefix)
    if not build:
        raise FileNotFoundError(f"No Wine build found in {prefix}")

    # active_wine labels a guess from the symlink "<build> (link)": a label for
    # people, not a directory. Used as one, the path did not exist and Affinity
    # was started under system Wine -- none of the patches, and a black UI.
    build = build.removesuffix(" (link)")
    wine = prefix / build / "bin" / "wine"
    if not wine.is_file():
        wine = (probe.wine_link(prefix) or prefix / probe.WINE_LINKS[1]) / "bin" / "wine"
    if not wine.is_file():
        # Never system Wine: it is not the build this prefix was set up with.
        raise FileNotFoundError(f"No Wine build {build} in {prefix}")

    env = dict(os.environ)
    env.update(launch_env(prefix, build))
    return subprocess.Popen(
        [str(wine), str(exe)],
        env=env,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        start_new_session=True,
    )
