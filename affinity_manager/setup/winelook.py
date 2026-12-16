"""Three registry settings carried from the old installer (queue O1, O7, O9):
Wine's own window colors, the crypt32 override, and the display driver.

Each is a check row like the others in checks.py: status() reads user.reg
and never writes; a change needs the prefix quiet, because the wineserver
writes the registry back from memory when it exits.
"""

from __future__ import annotations

import re

from .. import affinityupdate, regfile
from . import checks
from .engine import Choice, Context, InstallError, State, Status

# ── Wine's window colors (O7) ────────────────────────────────────────────────

COLORS_KEY = r"Control Panel\\Colors"
THEME_KEY = r"Software\\Microsoft\\Windows\\CurrentVersion\\ThemeManager"
PERSONALIZE_KEY = r"Software\\Microsoft\\Windows\\CurrentVersion\\Themes\\Personalize"
MANAGER_KEY = affinityupdate.MANAGER_KEY
COLORS_MARK = "WineColors"          # "dark", "dark-styled" or "light": what was chosen here

# The old installer's wine-dark-theme.reg (AffinityOnLinux, from Zeinok's gist),
# which it imported into every prefix. Its "ButtonAlternativeFace" is a
# misspelling Wine never reads (the value is ButtonAlternateFace), so it is
# left out rather than carried.
DARK = {
    "ActiveBorder": "49 54 58", "ActiveTitle": "49 54 58", "AppWorkSpace": "60 64 72",
    "Background": "49 54 58", "ButtonDkShadow": "154 154 154", "ButtonFace": "49 54 58",
    "ButtonHilight": "119 126 140", "ButtonLight": "60 64 72", "ButtonShadow": "60 64 72",
    "ButtonText": "219 220 222", "GradientActiveTitle": "49 54 58",
    "GradientInactiveTitle": "49 54 58", "GrayText": "155 155 155", "Hilight": "119 126 140",
    "HilightText": "255 255 255", "InactiveBorder": "49 54 58", "InactiveTitle": "49 54 58",
    "InactiveTitleText": "219 220 222", "InfoText": "159 167 180", "InfoWindow": "49 54 58",
    "Menu": "49 54 58", "MenuBar": "49 54 58", "MenuHilight": "119 126 140",
    "MenuText": "219 220 222", "Scrollbar": "73 78 88", "TitleText": "219 220 222",
    "Window": "35 38 41", "WindowFrame": "49 54 58", "WindowText": "219 220 222",
}

# What wineboot writes on Wine 12 (read from a manager-made prefix, 12-11), for
# going back to Wine's own look.
LIGHT = {
    "ActiveBorder": "255 255 255", "ActiveTitle": "50 150 250", "AppWorkSpace": "128 128 128",
    "Background": "37 111 149", "ButtonAlternateFace": "255 255 255",
    "ButtonDkShadow": "106 106 106", "ButtonFace": "245 245 245", "ButtonHilight": "255 255 255",
    "ButtonLight": "227 227 227", "ButtonShadow": "166 166 166", "ButtonText": "0 0 0",
    "GradientActiveTitle": "50 150 250", "GradientInactiveTitle": "128 128 128",
    "GrayText": "106 106 106", "Hilight": "48 150 250", "HilightText": "255 255 255",
    "HotTrackingColor": "48 150 250", "InactiveBorder": "255 255 255",
    "InactiveTitle": "128 128 128", "InactiveTitleText": "200 200 200", "InfoText": "0 0 0",
    "InfoWindow": "255 255 255", "Menu": "255 255 255", "MenuBar": "255 255 255",
    "MenuHilight": "48 150 250", "MenuText": "0 0 0", "Scrollbar": "255 255 255",
    "TitleText": "0 0 0", "Window": "255 255 255", "WindowFrame": "158 158 158",
    "WindowText": "0 0 0",
}
LIGHT_THEME = {"ColorName": '"Blue"',
               "DllName": '"C:\\\\windows\\\\resources\\\\themes\\\\aero\\\\aero.msstyles"',
               "LoadedBefore": '"1"', "SizeName": '"NormalSize"', "ThemeActive": '"1"'}


def _entries(values: dict[str, str]) -> dict[str, str]:
    return {f'"{n}"': f'"{n}"="{v}"' for n, v in values.items()}


def _user_reg(ctx: Context):
    reg = ctx.prefix / "user.reg"
    if not reg.is_file():
        raise InstallError("The prefix has no user.reg yet; set up Wine first.")
    return reg


def set_dark(ctx: Context, styled: bool = False) -> None:
    """The old installer's import, written straight into user.reg: the
    colors, the visual style off (an active theme draws over them), and the
    apps-use-dark flags. styled keeps Wine's visual style on with them."""
    checks.require_quiet(ctx.prefix)
    reg = _user_reg(ctx)
    regfile.set_values(reg, COLORS_KEY, _entries(DARK))
    if styled:
        regfile.set_values(reg, THEME_KEY, {f'"{n}"': f'"{n}"={v}' for n, v in LIGHT_THEME.items()})
    else:
        regfile.remove_values(reg, THEME_KEY, ["ColorName", "DllName", "LoadedBefore", "SizeName"])
        regfile.set_values(reg, THEME_KEY, {'"ThemeActive"': '"ThemeActive"="0"'})
    regfile.set_values(reg, PERSONALIZE_KEY, {
        '"AppsUseLightTheme"': '"AppsUseLightTheme"=dword:00000000',
        '"SystemUsesLightTheme"': '"SystemUsesLightTheme"=dword:00000000'})
    mark = "dark-styled" if styled else "dark"
    regfile.set_values(reg, MANAGER_KEY, {f'"{COLORS_MARK}"': f'"{COLORS_MARK}"="{mark}"'})


def set_light(ctx: Context) -> None:
    checks.require_quiet(ctx.prefix)
    reg = _user_reg(ctx)
    regfile.set_values(reg, COLORS_KEY, _entries(LIGHT))
    regfile.set_values(reg, THEME_KEY, {f'"{n}"': f'"{n}"={v}' for n, v in LIGHT_THEME.items()})
    regfile.remove_values(reg, PERSONALIZE_KEY, ["AppsUseLightTheme", "SystemUsesLightTheme"])
    regfile.set_values(reg, MANAGER_KEY, {f'"{COLORS_MARK}"': f'"{COLORS_MARK}"="light"'})


class WineColorsCheck(checks.Check):
    """Wine's own windows (file pickers, message boxes, Serif's setup) in
    the dark colors the old installer gave them, to sit beside Affinity's
    dark interface. Wine's light default is a choice, never a fault once
    chosen; colors someone set by hand are left as they are. So is the
    visual style turned back on after the manager set the dark colors:
    wineboot never turns it on over a 0 (wine.inf adds it no-clobber), so
    on there is someone's choice, and Change Wine must not undo it (R88)."""

    CHOICES = (("dark", "Dark, to match Affinity"),
               ("dark-styled", "Dark, with Wine's visual style on"),
               ("light", "Wine's own light colors"))

    def status(self, ctx: Context) -> Status:
        colors = {n: checks._string(v) for n, v in checks._reg(ctx.prefix, "user.reg", COLORS_KEY).items()}
        mark = checks._string(checks._reg(ctx.prefix, "user.reg", MANAGER_KEY).get(COLORS_MARK))
        chose_light = mark == "light"
        styled = checks._string(checks._reg(ctx.prefix, "user.reg", THEME_KEY).get("ThemeActive")) != "0"
        if all(colors.get(n) == v for n, v in DARK.items()):
            if styled and mark in ("dark", "dark-styled"):
                # set here with the style off, or chosen with it on: on now
                # is a choice
                return Status(State.OK, "dark, with Wine's visual style on (chosen)",
                              values={"now": "dark-styled"})
            if styled:
                # aero.msstyles paints over the colors: the old installer
                # turned the visual style off with them.
                return Status(State.MISSING, "the dark colors are set, but Wine's visual style "
                              "is on and paints over them", values={"now": "default"})
            return Status(State.OK, "dark, to match Affinity", values={"now": "dark"})
        if chose_light:
            return Status(State.OK, "Wine's own light colors (chosen)", values={"now": "light"})
        if not colors or colors.get("Window") == LIGHT["Window"]:
            return Status(State.MISSING, "Wine's light default: its dialogs and file pickers are "
                          "light gray beside Affinity's dark interface", values={"now": "default"})
        return Status(State.OK, "colors set by hand, left as they are", values={"now": "custom"})

    def action_label(self, status: Status) -> str | None:
        return "Make dark" if status.state is State.MISSING else None

    def choices(self, status: Status) -> list[Choice]:
        now = status.values.get("now")
        return [Choice(label, "colors", value, checked=now == value) for value, label in self.CHOICES]

    def choices_label(self, status: Status) -> str:
        return "Change colors"

    def choose(self, ctx: Context, key: str, payload: object) -> list[str]:
        if key != "colors" or payload not in dict(self.CHOICES):
            return super().choose(ctx, key, payload)
        if payload == "light":
            set_light(ctx)
        else:
            set_dark(ctx, styled=payload == "dark-styled")
        look = {"dark": "dark", "dark-styled": "dark, with Wine's visual style on",
                "light": "in Wine's own light colors"}[str(payload)]
        return [f"Wine's windows are now {look}. It takes effect the next time Affinity starts."]

    def install(self, ctx: Context) -> None:
        """Dark, keeping a choice of the visual style made here: with the
        style on, wineboot writes the theme's light colors over the dark
        ones, and repairing that must not also turn the style off."""
        mark = checks._string(checks._reg(ctx.prefix, "user.reg", MANAGER_KEY).get(COLORS_MARK))
        styled = mark == "dark-styled"
        set_dark(ctx, styled=styled)
        ctx.log("Gave Wine's own windows the dark colors"
                + (", with Wine's visual style on as chosen" if styled else ""))


# ── crypt32 (O1) ─────────────────────────────────────────────────────────────

OVERRIDES_KEY = r"Software\\Wine\\DllOverrides"
CRYPT32_NAMES = ("*crypt32", "crypt32")
CRYPT32_MARK = "Crypt32Before"      # the override as it was, for Undo


def _native_first(value: str | None) -> bool:
    first = (value or "").split(",")[0].strip().lower()
    return first in ("native", "n")


class Crypt32Check(checks.Check):
    """winetricks' crypt32 puts Microsoft's crypt32.dll in with a native
    override. It cannot check certificate chains against Wine's stores, so
    every HTTPS connection from the prefix fails: Canva sign-in, Affinity's
    update check, the Help window. The manager never installs it; prefixes
    from elsewhere can have it. The repair sets Wine's own (the old
    installer's repair_crypt32_override), and remembers what was there so
    it can be put back."""

    def _overrides(self, ctx: Context) -> dict[str, str | None]:
        values = checks._reg(ctx.prefix, "user.reg", OVERRIDES_KEY)
        return {n: checks._string(values[n]) for n in CRYPT32_NAMES if n in values}

    def status(self, ctx: Context) -> Status:
        found = self._overrides(ctx)
        before = checks._string(checks._reg(ctx.prefix, "user.reg", MANAGER_KEY).get(CRYPT32_MARK))
        values = {"undo": bool(before)}
        if any(_native_first(v) for v in found.values()):
            return Status(State.BROKEN, "Microsoft's crypt32 replaces Wine's, which breaks HTTPS "
                          "(Canva sign-in, update checks, Help)", values=values)
        return Status(State.OK, "Wine's own", values=values)

    def choices(self, status: Status) -> list[Choice]:
        if not status.values.get("undo"):
            return []
        return [Choice("Put Microsoft's crypt32 back", "undo",
                       tooltip="Undo the repair: HTTPS from this prefix fails again")]

    def choose(self, ctx: Context, key: str, payload: object) -> list[str]:
        if key != "undo":
            return super().choose(ctx, key, payload)
        checks.require_quiet(ctx.prefix)
        reg = _user_reg(ctx)
        before = checks._string(checks._reg(ctx.prefix, "user.reg", MANAGER_KEY).get(CRYPT32_MARK))
        if not before:
            raise InstallError("There is no earlier crypt32 setting to go back to.")
        restore = {}
        for pair in before.split(";"):
            name, _, value = pair.partition("=")
            if name in CRYPT32_NAMES:
                restore[f'"{name}"'] = f'"{name}"="{value}"'
        regfile.set_values(reg, OVERRIDES_KEY, restore)
        regfile.remove_values(reg, MANAGER_KEY, [CRYPT32_MARK])
        return ["Microsoft's crypt32 is back. HTTPS from this prefix will fail again."]

    def install(self, ctx: Context) -> None:
        checks.require_quiet(ctx.prefix)
        reg = _user_reg(ctx)
        found = self._overrides(ctx)
        native = {n: v for n, v in found.items() if _native_first(v)}
        if not native:
            return
        regfile.set_values(reg, MANAGER_KEY, {f'"{CRYPT32_MARK}"': f'"{CRYPT32_MARK}"="'
                           + ";".join(f"{n}={v}" for n, v in native.items()) + '"'})
        regfile.set_values(reg, OVERRIDES_KEY, {f'"{n}"': f'"{n}"="builtin"' for n in native})
        ctx.log("Set crypt32 back to Wine's own, so HTTPS works from this prefix")


# ── the display driver (O9) ──────────────────────────────────────────────────

DRIVERS_KEY = r"Software\\Wine\\Drivers"


def _wayland_first(value: str | None) -> bool:
    return (value or "").split(",")[0].strip().lower() == "wayland"


class DisplayDriverCheck(checks.Check):
    """Wine's display driver. Wine tries X11 first by default, and every
    window fix in our Wine builds is in its X11 driver, so a prefix set to
    Wayland loses them all. Said as advice, and switched back only on his
    click: setting Wayland may have been deliberate."""

    def status(self, ctx: Context) -> Status:
        value = checks._string(checks._reg(ctx.prefix, "user.reg", DRIVERS_KEY).get("Graphics"))
        if _wayland_first(value):
            return Status(State.OK, f"Wayland (Graphics={value}): our window fixes are all in "
                          "the X11 driver, so this prefix runs without them", advice="Wayland",
                          values={"wayland": True})
        return Status(State.OK, "X11" + (f" (Graphics={value})" if value else ""),
                      values={"wayland": False})

    def choices(self, status: Status) -> list[Choice]:
        if not status.values.get("wayland"):
            return []
        return [Choice("Switch to X11", "x11", primary=True,
                       tooltip="Wine's X11 driver, where our window fixes are")]

    def choices_label(self, status: Status) -> str:
        return "Change driver"

    def choose(self, ctx: Context, key: str, payload: object) -> list[str]:
        if key != "x11":
            return super().choose(ctx, key, payload)
        checks.require_quiet(ctx.prefix)
        regfile.set_values(_user_reg(ctx), DRIVERS_KEY, {'"Graphics"': '"Graphics"="x11"'})
        return ["Wine uses its X11 driver from the next start."]


# ── affinity:// in Windows' registry (O8) ────────────────────────────────────

URL_COMMAND_KEY = r"Software\\Classes\\affinity\\shell\\open\\command"


def _windows_path(prefix, path) -> str:
    rel = path.relative_to(prefix / "drive_c")
    return "C:\\" + "\\".join(rel.parts)


def url_command_exe(ctx: Context):
    """The Affinity.exe that Windows' own affinity:// registration starts, as
    a path in the prefix, or None when nothing is registered."""
    data = checks._reg(ctx.prefix, "system.reg", URL_COMMAND_KEY).get("@") or ""
    if not (data.startswith('"') and data.endswith('"')):
        return None
    command = re.sub(r"\\(.)", r"\1", data[1:-1])     # a .reg string's \\ and \" escapes
    if not command:
        return None
    exe = command.split('"')[1] if command.startswith('"') else command.split(" ")[0]
    if not exe.lower().startswith("c:\\"):
        return None
    return ctx.prefix / "drive_c" / exe[3:].replace("\\", "/")


def url_command_broken(ctx: Context) -> bool:
    """Early 3.x setups registered affinity:// for C:\\Program Files\\Affinity\\
    Affinity.exe, one folder short of where Affinity is, so `wine start` of a
    sign-in link failed wherever the manager's router did not catch it first.
    True when the registration names an Affinity.exe that is not there."""
    exe = url_command_exe(ctx)
    return exe is not None and not exe.is_file()


def repair_url_command(ctx: Context, affinity_exe) -> bool:
    """Point the registration at the Affinity.exe that is there (the old
    installer's repair_affinity_url_protocol_command). False when there is
    nothing to repair."""
    if not url_command_broken(ctx):
        return False
    path = _windows_path(ctx.prefix, affinity_exe).replace("\\", "\\\\")
    regfile.set_values(ctx.prefix / "system.reg", URL_COMMAND_KEY,
                       {"@": f'@="\\"{path}\\" \\"%1\\""'})
    return True
