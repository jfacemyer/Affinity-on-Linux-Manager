"""Wine's window colors (O7), crypt32 (O1) and the display driver (O9),
carried from the old installer as check rows."""
import pytest

from affinity_manager import liveness, regfile
from affinity_manager.setup import checks, winelook
from affinity_manager.setup.engine import InstallError, State
from tests.test_setup_repair import env  # noqa: F401 -- the fixture: fake prefix, catalog and downloads


class Busy:
    state = liveness.RUNNING

    def summary(self):
        return "Affinity is running (pid 4242)."


@pytest.fixture
def ctx(env):  # noqa: F811
    return env.ctx


def comp(key):
    return next(c for c in checks.components() if c.key == key)


def user(ctx, key):
    return {n: e.rstrip("\r\n") for n, e in regfile.read_values(ctx.prefix / "user.reg", key).items()}


def light(ctx):
    """A manager-made prefix before O7: Wine's own light colors, theme on."""
    reg = ctx.prefix / "user.reg"
    regfile.set_values(reg, winelook.COLORS_KEY, winelook._entries(winelook.LIGHT))
    regfile.set_values(reg, winelook.THEME_KEY, {f'"{n}"': f'"{n}"={v}'
                                                 for n, v in winelook.LIGHT_THEME.items()})


# ── colors ───────────────────────────────────────────────────────────────────

def test_the_light_default_is_missing_and_made_dark(ctx):
    light(ctx)
    row = comp("colors")
    st = row.status(ctx)
    assert st.state is State.MISSING and "light gray" in st.detail
    assert row.action_label(st) == "Make dark"
    row.install(ctx)
    assert row.status(ctx).state is State.OK
    colors = user(ctx, winelook.COLORS_KEY)
    assert colors['"Window"'] == '"Window"="35 38 41"'
    assert colors['"ButtonFace"'] == '"ButtonFace"="49 54 58"'
    theme = user(ctx, winelook.THEME_KEY)
    assert theme['"ThemeActive"'] == '"ThemeActive"="0"'
    assert '"DllName"' not in theme and '"ColorName"' not in theme
    personalize = user(ctx, winelook.PERSONALIZE_KEY)
    assert personalize['"AppsUseLightTheme"'] == '"AppsUseLightTheme"=dword:00000000'


def test_the_misspelled_value_of_the_old_file_is_not_carried(ctx):
    assert "ButtonAlternativeFace" not in winelook.DARK


def test_a_new_install_gets_the_dark_colors(ctx):
    light(ctx)
    assert comp("colors") in [c for c, _b, _a in checks.fix(ctx)]
    assert comp("colors").status(ctx).state is State.OK


def test_light_is_a_choice_that_sticks_and_dark_comes_back(ctx):
    row = comp("colors")
    assert [c.checked for c in row.choices(row.status(ctx))] == [True, False, False]
    row.choose(ctx, "colors", "light")
    st = row.status(ctx)
    assert st.state is State.OK and "chosen" in st.detail
    assert user(ctx, winelook.THEME_KEY)['"ThemeActive"'] == '"ThemeActive"="1"'
    assert checks.fix(ctx) == []                    # a chosen light is not undone by Update all
    row.choose(ctx, "colors", "dark")
    assert row.status(ctx).detail.startswith("dark")
    assert user(ctx, winelook.MANAGER_KEY)['"WineColors"'] == '"WineColors"="dark"'


def test_the_visual_style_turned_back_on_is_kept(ctx):
    """R88: dark colors set here, then the style turned on by hand; Change
    Wine (fix) turned it off again."""
    light(ctx)
    comp("colors").install(ctx)
    regfile.set_values(ctx.prefix / "user.reg", winelook.THEME_KEY, {'"ThemeActive"': '"ThemeActive"="1"'})
    st = comp("colors").status(ctx)
    assert st.state is State.OK and "visual style on" in st.detail
    assert checks.fix(ctx) == []
    assert user(ctx, winelook.THEME_KEY)['"ThemeActive"'] == '"ThemeActive"="1"'


def test_dark_with_the_visual_style_is_a_choice(ctx):
    light(ctx)
    row = comp("colors")
    row.choose(ctx, "colors", "dark-styled")
    st = row.status(ctx)
    assert st.state is State.OK
    assert [c.checked for c in row.choices(st)] == [False, True, False]
    assert user(ctx, winelook.COLORS_KEY)['"Window"'] == '"Window"="35 38 41"'
    theme = user(ctx, winelook.THEME_KEY)
    assert theme['"ThemeActive"'] == '"ThemeActive"="1"' and '"DllName"' in theme
    assert checks.fix(ctx) == []
    row.choose(ctx, "colors", "dark")
    assert user(ctx, winelook.THEME_KEY)['"ThemeActive"'] == '"ThemeActive"="0"'


def test_dark_styled_survives_wineboot_writing_the_light_colors(ctx):
    """Change Wine on a prefix set to dark with the visual style: wineboot
    wrote the theme's light colors back, and the repair turned the style off
    and forgot the choice (12-16, his Default prefix)."""
    light(ctx)
    row = comp("colors")
    row.choose(ctx, "colors", "dark-styled")
    regfile.set_values(ctx.prefix / "user.reg", winelook.COLORS_KEY, winelook._entries(winelook.LIGHT))
    assert row.status(ctx).state is State.MISSING
    assert row in [c for c, _b, _a in checks.fix(ctx)]
    st = row.status(ctx)
    assert st.state is State.OK and st.values["now"] == "dark-styled"
    assert user(ctx, winelook.THEME_KEY)['"ThemeActive"'] == '"ThemeActive"="1"'
    assert user(ctx, winelook.MANAGER_KEY)['"WineColors"'] == '"WineColors"="dark-styled"'
    assert user(ctx, winelook.COLORS_KEY)['"Window"'] == '"Window"="35 38 41"'


def test_colors_set_by_hand_are_left_alone(ctx):
    regfile.set_values(ctx.prefix / "user.reg", winelook.COLORS_KEY, {'"Window"': '"Window"="10 20 30"'})
    st = comp("colors").status(ctx)
    assert st.state is State.OK and "by hand" in st.detail


def test_colors_wait_for_a_quiet_prefix(ctx, monkeypatch):
    light(ctx)
    monkeypatch.setattr(liveness, "scan", lambda _p: Busy())
    with pytest.raises(InstallError):
        comp("colors").install(ctx)
    assert comp("colors").status(ctx).state is State.MISSING


# ── crypt32 ──────────────────────────────────────────────────────────────────

def test_no_override_is_wines_own(ctx):
    st = comp("crypt32").status(ctx)
    assert st.state is State.OK and comp("crypt32").choices(st) == []


@pytest.mark.parametrize("name,value", [("*crypt32", "native"), ("crypt32", "native,builtin"),
                                        ("*crypt32", "n,b")])
def test_microsofts_crypt32_is_repaired_and_can_be_put_back(ctx, name, value):
    reg = ctx.prefix / "user.reg"
    regfile.set_values(reg, winelook.OVERRIDES_KEY, {f'"{name}"': f'"{name}"="{value}"'})
    row = comp("crypt32")
    st = row.status(ctx)
    assert st.state is State.BROKEN and "HTTPS" in st.detail
    row.install(ctx)
    st = row.status(ctx)
    assert st.state is State.OK
    assert user(ctx, winelook.OVERRIDES_KEY)[f'"{name}"'] == f'"{name}"="builtin"'
    assert [c.key for c in row.choices(st)] == ["undo"]
    row.choose(ctx, "undo", None)
    assert user(ctx, winelook.OVERRIDES_KEY)[f'"{name}"'] == f'"{name}"="{value}"'
    assert row.status(ctx).state is State.BROKEN


def test_wines_own_set_by_the_old_installer_is_fine(ctx):
    regfile.set_values(ctx.prefix / "user.reg", winelook.OVERRIDES_KEY,
                       {'"*crypt32"': '"*crypt32"="builtin"'})
    assert comp("crypt32").status(ctx).state is State.OK


# ── display driver ───────────────────────────────────────────────────────────

def test_x11_by_default_needs_nothing(ctx):
    st = comp("display").status(ctx)
    assert st.state is State.OK and not st.advice and comp("display").choices(st) == []


@pytest.mark.parametrize("value", ["wayland", "wayland,x11", "Wayland"])
def test_wayland_first_is_advice_and_switched_only_on_a_click(ctx, value):
    regfile.set_values(ctx.prefix / "user.reg", winelook.DRIVERS_KEY, {'"Graphics"': f'"Graphics"="{value}"'})
    row = comp("display")
    st = row.status(ctx)
    assert st.state is State.OK and st.advice == "Wayland"
    assert checks.fix(ctx) == []                    # never switched behind his back
    assert [c.key for c in row.choices(st)] == ["x11"]
    row.choose(ctx, "x11", None)
    assert user(ctx, winelook.DRIVERS_KEY)['"Graphics"'] == '"Graphics"="x11"'
    assert not row.status(ctx).advice


def test_x11_then_wayland_is_not_flagged(ctx):
    regfile.set_values(ctx.prefix / "user.reg", winelook.DRIVERS_KEY, {'"Graphics"': '"Graphics"="x11,wayland"'})
    assert not comp("display").status(ctx).advice


# ── OpenCL's leftover override (O3) ──────────────────────────────────────────

def test_a_leftover_opencl_off_is_removed_where_the_wine_does_not_need_it(ctx):
    reg = ctx.prefix / "user.reg"
    regfile.set_values(reg, r"Software\\Wine\\DllOverrides", {'"opencl"': '"opencl"=""'})
    row = comp("opencl")
    st = row.status(ctx)
    assert st.state is State.BROKEN and "older Wine" in st.detail
    assert comp("opencl") in [c for c, _b, _a in checks.fix(ctx)]
    assert '"opencl"' not in user(ctx, r"Software\\Wine\\DllOverrides")
    assert row.status(ctx).state is State.OK
    assert '"d3d12"' in user(ctx, r"Software\\Wine\\DllOverrides")       # the rest stays


def test_an_opencl_override_with_a_value_is_not_the_leftover(ctx):
    regfile.set_values(ctx.prefix / "user.reg", r"Software\\Wine\\DllOverrides",
                       {'"opencl"': '"opencl"="native,builtin"'})
    assert comp("opencl").status(ctx).state is State.OK


# ── affinity:// in Windows' registry (O8) ────────────────────────────────────

URL = r"Software\\Classes\\affinity\\shell\\open\\command"


def register(ctx, exe):
    regfile.set_values(ctx.prefix / "system.reg", URL, {"@": f'@="\\"{exe}\\" \\"%1\\""'})


def test_a_registration_one_folder_short_is_repaired(ctx):
    register(ctx, r"C:\\Program Files\\Affinity\\Affinity.exe")
    row = comp("launcher")
    st = row.status(ctx)
    assert st.state is State.BROKEN and "affinity://" in st.detail
    assert comp("launcher") in [c for c, _b, _a in checks.fix(ctx)]
    assert winelook.url_command_exe(ctx) == ctx.prefix / "drive_c/Program Files/Affinity/Affinity/Affinity.exe"
    assert row.status(ctx).state is State.OK
    data = regfile.read_values(ctx.prefix / "system.reg", URL)["@"]
    assert data.rstrip() == r'@="\"C:\\Program Files\\Affinity\\Affinity\\Affinity.exe\" \"%1\""'


def test_the_registration_affinity_3_3_writes_is_fine(ctx):
    register(ctx, r"C:\\Program Files\\Affinity\\Affinity\\Affinity.exe")
    assert comp("launcher").status(ctx).state is State.OK
    assert checks.fix(ctx) == []


def test_no_registration_is_not_a_fault(ctx):
    assert winelook.url_command_exe(ctx) is None
    assert comp("launcher").status(ctx).state is State.OK


def test_dark_colors_under_an_active_visual_style_are_not_dark(ctx):
    """aero.msstyles paints over [Control Panel\\Colors]; the old installer
    set ThemeActive=0 with the colors, and so does the row."""
    regfile.set_values(ctx.prefix / "user.reg", winelook.THEME_KEY,
                       {f'"{n}"': f'"{n}"={v}' for n, v in winelook.LIGHT_THEME.items()})
    row = comp("colors")
    st = row.status(ctx)
    assert st.state is State.MISSING and "visual style" in st.detail
    row.install(ctx)
    assert user(ctx, winelook.THEME_KEY)['"ThemeActive"'] == '"ThemeActive"="0"'
    assert row.status(ctx).state is State.OK


def test_the_dark_set_is_the_old_installers(ctx):
    """Every value the old installer's 12-02 prefix shows, less the misspelled
    one and the two Wine defaults its import never touched."""
    from_12_02 = {
        "ActiveBorder": "49 54 58", "ActiveTitle": "49 54 58", "AppWorkSpace": "60 64 72",
        "Background": "49 54 58", "ButtonDkShadow": "154 154 154", "ButtonFace": "49 54 58",
        "ButtonHilight": "119 126 140", "ButtonLight": "60 64 72", "ButtonShadow": "60 64 72",
        "ButtonText": "219 220 222", "GradientActiveTitle": "49 54 58",
        "GradientInactiveTitle": "49 54 58", "GrayText": "155 155 155", "Hilight": "119 126 140",
        "HilightText": "255 255 255", "InactiveBorder": "49 54 58", "InactiveTitle": "49 54 58",
        "InactiveTitleText": "219 220 222", "InfoText": "159 167 180", "InfoWindow": "49 54 58",
        "Menu": "49 54 58", "MenuBar": "49 54 58", "MenuHilight": "119 126 140",
        "MenuText": "219 220 222", "Scrollbar": "73 78 88", "TitleText": "219 220 222",
        "Window": "35 38 41", "WindowFrame": "49 54 58", "WindowText": "219 220 222"}
    assert winelook.DARK == from_12_02
