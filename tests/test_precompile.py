"""Affinity's code precompiled with ngen (O2)."""
import os

from affinity_manager import regfile
from affinity_manager.setup import checks, precompile
from affinity_manager.setup.engine import State
from tests.test_setup_repair import FakeWine, env  # noqa: F401 -- the fixture

IMAGES = "drive_c/windows/assembly/NativeImages_v4.0.30319_64/Affinity"


def row():
    return next(c for c in checks.components() if c.key == "native-images")


def clear(env):  # noqa: F811
    for ni in precompile.images(env.prefix):
        ni.unlink()


class Ngen(FakeWine):
    """ngen install makes Affinity's image, or nothing when it fails."""

    def __init__(self, prefix, works=True):
        super().__init__()
        self.prefix = prefix
        self.works = works

    def __call__(self, argv, **kw):
        if self.works and any(a.endswith("ngen.exe") for a in argv):
            ni = self.prefix / IMAGES / "ab12" / "Affinity.ni.exe"
            ni.parent.mkdir(parents=True, exist_ok=True)
            ni.write_bytes(b"MZ native image")
        return super().__call__(argv, **kw)


def test_an_old_installers_images_count_by_date(env):  # noqa: F811
    assert row().status(env.ctx).state is State.OK
    exe = env.app / "Affinity.exe"
    newer = precompile.images(env.prefix)[0].stat().st_mtime + 60
    os.utime(exe, (newer, newer))                       # Affinity updated since
    st = row().status(env.ctx)
    assert st.state is State.OUTDATED and row().action_label(st) == "Precompile"


def test_no_images_is_optional_and_a_new_install_makes_them(env):  # noqa: F811
    clear(env)
    st = row().status(env.ctx)
    assert st.state is State.OFF and st.action and "slower" in st.detail
    assert checks.fix(env.ctx) == []                    # Update all leaves it out
    ngen = Ngen(env.prefix)
    env.ctx.options["run"] = ngen
    checks.fix(env.ctx, ["native-images"])
    runs = [a for a in ngen.argv if any(x.endswith("ngen.exe") for x in a)]
    assert len(runs) == 1
    assert runs[0][-3:] == [r"C:\windows\Microsoft.NET\Framework64\v4.0.30319\ngen.exe", "install",
                            r"C:\Program Files\Affinity\Affinity\Affinity.exe"]
    st = row().status(env.ctx)
    assert st.state is State.OK and "3.3.3.5004" in st.detail
    data = regfile.read_values(env.prefix / "user.reg", checks.MANAGER_KEY)['"NativeImagesFor"']
    assert data.rstrip() == '"NativeImagesFor"="3.3.3.5004"'


def test_an_affinity_update_makes_the_recorded_images_stale(env, monkeypatch):  # noqa: F811
    regfile.set_values(env.prefix / "user.reg", checks.MANAGER_KEY,
                       {'"NativeImagesFor"': '"NativeImagesFor"="3.3.2.1000"'})
    st = row().status(env.ctx)
    assert st.state is State.OUTDATED and st.available == "3.3.3.5004"


def test_a_failed_ngen_is_said_and_a_new_install_carries_on(env):  # noqa: F811
    clear(env)
    ngen = Ngen(env.prefix, works=False)
    env.ctx.options["run"] = ngen
    checks.fix(env.ctx, None, include_updates=False, include_optional=True)
    assert any("ngen made no native images" in line for line in env.log)
    assert row().status(env.ctx).state is State.OFF


def test_without_affinity_or_ngen_there_is_nothing_to_do(env):  # noqa: F811
    (env.prefix / precompile.NGEN).unlink()
    st = row().status(env.ctx)
    assert st.state is State.OFF and not st.action
