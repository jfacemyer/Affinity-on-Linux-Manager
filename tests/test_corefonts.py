"""The core fonts installed directly from Microsoft's original installers,
mirror first (queue R12), and winetricks' crypt32 never run."""
import dataclasses
import hashlib
from pathlib import Path

import pytest

from affinity_manager.setup import catalog, checks, corefonts, winerun
from affinity_manager.setup.engine import InstallError, State
from tests.test_setup_repair import FakeWine, env  # noqa: F401 -- the fixture

SHIPPED = catalog.load(environ={})


def sha(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def test_the_shipped_packages_cover_every_core_font_and_are_pinned():
    pkgs = SHIPPED.fonts
    assert len(pkgs) == 12
    assert {f for p in pkgs for f in p.fonts} == {file for _, file in checks.CORE_FONTS}
    for p in pkgs:
        assert p.mirror == ("https://github.com/jfacemyer/Affinity-on-Linux-Manager/"
                            f"releases/download/corefonts-1/{p.file}")
        assert p.origin.startswith(("https://github.com/pushcx/corefonts/raw/master/",
                                    "https://downloads.sourceforge.net/corefonts/"))
    # The old installer's pins, which match winetricks' own.
    assert {p.file: p.sha256[:12] for p in pkgs}["IELPKTH.CAB"] == "c1be3fb8f004"
    assert SHIPPED["winetricks"].note.startswith("Used for .NET 4.8")
    assert "MSXML" not in SHIPPED["winetricks"].note and "Visual C++" not in SHIPPED["winetricks"].note


class Cab(FakeWine):
    """cabextract: writes the package's fonts, in Microsoft's mixed case."""

    def __init__(self, holds):
        super().__init__()
        self.holds = holds

    def __call__(self, argv, **kw):
        if argv[0].endswith("cabextract"):
            self.argv.append(argv)
            out = Path(argv[argv.index("-d") + 1])
            for name in self.holds[Path(argv[-1]).name.split("-", 1)[1]]:
                (out / name.upper()).write_bytes(b"font " + name.encode())
            return type("R", (), {"returncode": 0, "stdout": b"", "stderr": b""})()
        return super().__call__(argv, **kw)


def fonts_env(env, mirror_up=True, origin_up=True):  # noqa: F811
    """env with the shipped packages' layout, served by a fake network."""
    served, pkgs = {}, []
    for p in SHIPPED.fonts:
        data = b"MS installer " + p.file.encode()
        if mirror_up:
            served[p.mirror] = data
        if origin_up:
            served[p.origin] = data
        pkgs.append(dataclasses.replace(p, sha256=sha(data), size=len(data)))
    cat = dataclasses.replace(env.ctx.options["catalog"], fonts=tuple(pkgs))
    asked = []
    rest = env.ctx.options["fetch"]          # the env's other pieces

    def fetch(url, dest, progress, total):
        if not url.startswith("https://e.org/"):
            asked.append(url)
            if url not in served:
                raise OSError("404")
            Path(dest).write_bytes(served[url])
            return
        rest(url, dest, progress, total)

    cab = Cab({p.file: p.fonts for p in pkgs})
    env.ctx.options.update(catalog=cat, fetch=fetch, run=cab, which=lambda n: f"/usr/bin/{n}")
    return asked, cab


def remove_fonts(env):  # noqa: F811
    fonts = env.prefix / "drive_c/windows/Fonts"
    for _, file in checks.CORE_FONTS:
        (fonts / file).unlink(missing_ok=True)


def test_fonts_come_from_the_mirror_and_are_registered(env):  # noqa: F811
    remove_fonts(env)
    asked, cab = fonts_env(env)
    assert state(env) is State.MISSING
    checks.fix(env.ctx, ["fonts"])
    assert state(env) is State.OK
    assert all("/corefonts-1/" in url for url in asked) and len(asked) == 12
    assert not any("winetricks" in " ".join(a) for a in cab.argv)
    fonts = env.prefix / "drive_c/windows/Fonts"
    assert (fonts / "arial.ttf").read_bytes() == b"font arial.ttf"
    assert not (fonts / "ARIAL.TTF").exists()
    logged = (env.prefix / "winetricks.log").read_text().split()
    assert {"tahoma", "corefonts", "arial"} <= set(logged)


def test_without_the_mirror_the_fonts_come_from_their_origin(env):  # noqa: F811
    remove_fonts(env)
    asked, _ = fonts_env(env, mirror_up=False)
    checks.fix(env.ctx, ["fonts"])
    assert state(env) is State.OK
    assert any("pushcx/corefonts" in u for u in asked)
    assert any("sourceforge" in u for u in asked)


@pytest.mark.parametrize("why", ["no cabextract", "nowhere to get them"])
def test_otherwise_winetricks_installs_them(env, why, monkeypatch):  # noqa: F811
    remove_fonts(env)
    fonts_env(env, mirror_up=why != "nowhere to get them", origin_up=why != "nowhere to get them")
    if why == "no cabextract":
        env.ctx.options["which"] = lambda n: None
    tricks = []

    def fake_winetricks(ctx, verb, script, installed=None):
        tricks.append(verb)
        fonts = ctx.prefix / "drive_c/windows/Fonts"
        for _, file in checks.CORE_FONTS:
            (fonts / file).write_bytes(b"from winetricks")
    monkeypatch.setattr(winerun, "winetricks", fake_winetricks)
    checks.fix(env.ctx, ["fonts"])
    assert tricks == ["corefonts", "tahoma"]
    assert any("using winetricks" in line for line in env.log)
    assert state(env) is State.OK


def test_a_package_that_lacks_a_font_is_refused(env):  # noqa: F811
    remove_fonts(env)
    _, cab = fonts_env(env)
    cab.holds["arial32.exe"] = ("arial.ttf",)
    with pytest.raises(corefonts.Unavailable, match="arialbd.ttf"):
        corefonts.install(env.ctx, env.ctx.options["catalog"].fonts,
                          env.prefix / "drive_c/windows/Fonts")


@pytest.mark.parametrize("verb", ["crypt32", "CRYPT32", "crypt32=native"])
def test_winetricks_crypt32_never_runs(env, verb):  # noqa: F811
    env.ctx.options["run"] = FakeWine()
    with pytest.raises(InstallError, match="never run"):
        winerun.winetricks(env.ctx, verb, Path("/nonexistent/winetricks"))
    assert env.ctx.options["run"].argv == []


def state(env):  # noqa: F811
    comp = next(c for c in checks.components() if c.key == "fonts")
    return comp.status(env.ctx).state
