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
from .winename import shown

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
    (the old installer's folders) or "11.22-r3" and "12.0-rc1-r2" (the
    shared store's), also with a suffix a test catalog adds
    ("12.0-rc1-r5-alttab"): a build under test is still that version."""
    name = Path(str(build)).name
    m = re.search(r"(?i)wine-(\d+)\.(\d+)", name) or re.fullmatch(
        r"(\d+)\.(\d+)(?:-rc\d+)?(?:-r\d+)?(?:-[A-Za-z0-9][\w.-]*)?", name)
    return (int(m.group(1)), int(m.group(2))) if m else None


def launch_wine(prefix) -> tuple[str, Path]:
    """(build name, wine binary) a launch of this prefix runs: the build the
    Wine link points to or, when the link is missing or broken, the
    prefix's newest Wine build by version, the one active_wine names too. FileNotFoundError when it has no Wine at all."""
    prefix = Path(prefix).expanduser()
    link = probe.wine_link(prefix) or prefix / probe.WINE_LINKS[1]
    wine = link / "bin" / "wine"
    if wine.is_file():
        return link.resolve().name, wine
    newest = probe.newest_build(prefix)
    if newest is None:
        raise FileNotFoundError(f"No Wine build in {prefix}")
    return newest, prefix / newest / "bin" / "wine"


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
    __slots__ = ("argv", "changes", "detail", "env", "group", "label", "risky", "wine")

    def __init__(self, group, label, detail, argv, env=None, risky=False, changes=False,
                 wine=""):
        self.group = group
        self.label = label
        # Which Wine row this is, for its menu entry: "" for the prefix's own
        # (the Wine link), else the build's name or "system Wine". Labels
        # repeat for every Wine, so the label alone named one entry file for
        # all of them (R52).
        self.wine = wine
        self.detail = detail
        self.argv = [str(a) for a in argv]
        self.env = dict(env or {})
        # Risky ones are not run on a double-click, because "shut the prefix
        # down" next to "launch" in a list is an accident waiting to happen.
        self.risky = risky
        # Can change the prefix behind the manager's back (winecfg, regedit,
        # winetricks): the window checks the prefix again when it closes.
        self.changes = changes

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


SYSTEM_WINE = "system Wine"
IN_USE, OWN, SYSTEM = "in use", "own", "system"
SYSTEM_WARNING = (
    "Runs your system's Wine, not this prefix's. A different Wine updates the prefix to "
    "itself as soon as it starts there: it re-registers Wine's own files and puts back "
    "the ones the manager set aside, and the prefix's own Wine updates it back on its "
    "next start. It does not load vkd3d-proton either, so nothing measured on it compares. "
    "The prefix is checked again afterwards. ")


def _wine_binaries(prefix: Path) -> list[tuple[str, Path, str]]:
    """(label, wine binary, kind) for every Wine this prefix can use, each
    once: the one the Wine link points to (kind IN_USE: what the menu entry
    starts Affinity with) first, the prefix's other builds after it (OWN),
    and the system's Wine last (SYSTEM), if there is one.

    A build is labeled by its own folder's name, never the link's: a link
    and the folder it points to are one Wine (both used to be listed), and
    the folder's name carries the version launch_env reads."""
    out: list[tuple[str, Path, str]] = []
    seen: set[Path] = set()
    link = probe.wine_link(prefix)
    in_use = None
    if link is not None and (link / "bin" / "wine").is_file():
        in_use = (link / "bin" / "wine").resolve()
        seen.add(in_use)
        # Through the link, not the build it points to today: a menu entry
        # made from this row follows Change Wine, and the store counts the
        # build as used (R53).
        out.append((in_use.parent.parent.name, link / "bin" / "wine", IN_USE))
    for name in probe.wine_builds(prefix):
        binary = (prefix / name / "bin" / "wine").resolve()
        if binary.is_file() and binary not in seen:
            seen.add(binary)
            out.append((binary.parent.parent.name, binary, OWN))
    system = shutil.which("wine")
    if system and Path(system).resolve() not in seen:
        out.append((SYSTEM_WINE, Path(system), SYSTEM))
    return out


def _group(kind_of: str, label: str, kind: str) -> str:
    """"Affinity (11.22-r3, the menu's)", "Wine tools (system Wine, careful)"."""
    note = {IN_USE: ", the menu's", SYSTEM: ", careful"}.get(kind, "")
    return f"{kind_of} ({shown(label)}{note})"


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
        for wine_label, wine, kind in _wine_binaries(prefix):
            system = kind == SYSTEM
            commands.append(
                Command(
                    group=_group("Affinity", wine_label, kind),
                    label=label,
                    detail=(SYSTEM_WARNING if system else "") + detail,
                    argv=[wine, exe],
                    env=launch_env(prefix, wine_label),
                    risky=system,
                    changes=system,
                    wine="" if kind == IN_USE else wine_label,
                )
            )

    tools = [
        ("winecfg", "Wine configuration", "Drives, graphics, DLL overrides and Windows version.", False),
        ("regedit", "Registry editor", "Where the DLL overrides and the DPI setting actually live.", False),
        ("winefile", "Wine file manager", "Browse the prefix as Windows sees it.", False),
        ("wineboot", "Restart the prefix", "Re-runs prefix initialization. Closes anything running in it.", True),
        ("winedbg", "Wine debugger", "Attach to a hung Affinity: 'attach 0x<pid>', 'bt all', 'detach'.", False),
    ]
    changing = {"winecfg", "regedit", "wineboot"}
    for wine_label, wine, kind in _wine_binaries(prefix):
        wine_dir = wine.parent
        system = kind == SYSTEM
        for tool, label, detail, risky in tools:
            binary = wine_dir / tool
            if not binary.is_file():
                continue
            commands.append(
                Command(
                    group=_group("Wine tools", wine_label, kind),
                    label=label,
                    detail=(SYSTEM_WARNING if system else "") + detail,
                    argv=[binary],
                    env=base_env,
                    risky=risky or system,
                    changes=tool in changing or system,
                    wine="" if kind == IN_USE else wine_label,
                )
            )
        server = wine_dir / "wineserver"
        if server.is_file():
            commands.append(
                Command(
                    group=_group("Wine tools", wine_label, kind),
                    label="Shut the prefix down",
                    detail="wineserver -k. Ends every process in this prefix, "
                    "including anything unsaved. The orderly way to stop it -- "
                    "kill -9 on wineserver orphans the prefix's services.",
                    argv=[server, "-k"],
                    env=base_env,
                    risky=True,
                    wine="" if kind == IN_USE else wine_label,
                )
            )

    tricks = winetricks_command(prefix, base_env)
    if tricks is not None:
        commands.append(tricks)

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


def pinned_winetricks(base: Path | None = None) -> Path | None:
    """The winetricks the manager pins and installs .NET with, if it is in
    the store (it arrives with the .NET step)."""
    from .setup import catalog as catalog_mod
    from .setup import store
    try:
        art = catalog_mod.load()["winetricks"]
    except (OSError, ValueError, KeyError):
        return None
    if not store.is_present(art, base):
        return None
    script = store.path_for(art, base) / "winetricks"
    return script if script.is_file() else None


# A terminal and how it is told what to run, most specific last-resort last.
TERMINALS = (("x-terminal-emulator", ["-e"]), ("konsole", ["-e"]), ("gnome-terminal", ["--"]),
             ("xfce4-terminal", ["-x"]), ("mate-terminal", ["-x"]), ("kitty", []),
             ("alacritty", ["-e"]), ("foot", []), ("xterm", ["-e"]))


def terminal(which=shutil.which) -> list[str] | None:
    for name, flag in TERMINALS:
        found = which(name)
        if found:
            return [found, *flag]
    return None


def winetricks_command(prefix: Path, base_env: dict, which=shutil.which,
                       pinned: Path | None = None) -> Command | None:
    """Winetricks for this prefix, from the manager's pinned copy (decision
    19), on the prefix's own Wine. Its window needs zenity or kdialog; with
    neither, a terminal set up for the prefix, to type winetricks verbs in."""
    script = pinned or pinned_winetricks()
    whose = "The manager's pinned winetricks"
    own_copy = script is not None
    if script is None:
        system = which("winetricks")
        if system is None:
            return None
        script, whose = Path(system), "The system's winetricks (the manager's comes with the .NET step)"
    env = dict(base_env, WINEDLLOVERRIDES="winemenubuilder.exe=d")
    on_wine, risky = "on this prefix's Wine", False
    try:
        _build, wine = launch_wine(prefix)
        env.update(WINE=str(wine), WINESERVER=str(wine.parent / "wineserver"))
    except FileNotFoundError:
        # Winetricks then runs whatever "wine" is on PATH: the system's (R57).
        on_wine, risky = "on your system's Wine: this prefix has no Wine of its own", True
        whose = SYSTEM_WARNING + whose
    note = " The manager does not track what it changes; the prefix is checked again when it closes."
    # Run by bash, not by itself: the store's copy is read-only (0444), not
    # executable, so running the script gave PermissionError (R81).
    run = ["bash", str(script)] if own_copy else [str(script)]
    if which("zenity") or which("kdialog"):
        return Command("Other", "Winetricks", f"{whose}, {on_wine}.{note}",
                       run, env=env, changes=True, risky=risky)
    term = terminal(which)
    lacking = "Its window needs zenity or kdialog, and neither is installed"
    if term is None:
        return Command("Other", "Winetricks",
                       f"{whose}, {on_wine}. {lacking}, nor a terminal the manager knows: copy "
                       f"this line and run it in a terminal with a verb, for example corefonts.{note}",
                       run, env=env, changes=True, risky=risky)
    # The env is in the command, not only the process: gnome-terminal and
    # xfce4-terminal hand the command to a running server, whose environment
    # it would otherwise get. This Wine comes first on PATH. The manager's
    # winetricks is a function running the script with bash, because bash
    # skips a file on PATH that is not executable, and then ran the system's
    # winetricks or none (R81).
    dirs = ([] if own_copy else [str(script.parent)]) \
        + ([str(Path(env["WINE"]).parent)] if "WINE" in env else [])
    shell_env = dict(env, PATH=":".join([*dirs, os.environ.get("PATH", "/usr/bin:/bin")]))
    message = (f"winetricks for {prefix.name}: type winetricks and a verb, for example "
               "winetricks corefonts")
    function = (f'winetricks() {{ bash {shlex.quote(str(script))} "$@"; }}; export -f winetricks; '
                if own_copy else "")
    hello = f"{function}echo {shlex.quote(message)}; exec bash -i"
    argv = [*term, "env", *(f"{k}={v}" for k, v in sorted(shell_env.items())), "bash", "-c", hello]
    return Command("Other", "Winetricks (in a terminal)",
                   f"{whose}, {on_wine}. {lacking}, so this opens a terminal set up for the "
                   f"prefix; type winetricks and a verb there, for example winetricks "
                   f"corefonts.{note}",
                   argv, env={}, changes=True, risky=risky)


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
