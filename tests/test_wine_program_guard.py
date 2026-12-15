"""R78: a Wine step never ends an Affinity started while it downloaded."""
import types

import pytest

from affinity_manager import liveness
from affinity_manager.setup import winerun
from affinity_manager.setup.engine import Context, InstallError


def setup(tmp_path, monkeypatch, states):
    ctx = Context(prefix=tmp_path / "p")
    (ctx.prefix / "drive_c" / "windows").mkdir(parents=True)
    monkeypatch.setattr(winerun, "wine_dir", lambda _p: tmp_path / "wine")
    seq = iter(states)
    monkeypatch.setattr(winerun.liveness, "scan",
                        lambda _p: types.SimpleNamespace(state=next(seq)))
    stopped, ran = [], []
    monkeypatch.setattr(winerun, "stop", lambda _c: stopped.append(True))
    monkeypatch.setattr(winerun, "run", lambda _c, argv, **kw: ran.append(argv) or True)
    return ctx, stopped, ran


def test_affinity_started_before_the_program_stops_the_step(tmp_path, monkeypatch):
    ctx, stopped, ran = setup(tmp_path, monkeypatch, [liveness.RUNNING])
    with pytest.raises(InstallError, match="Affinity was started"):
        winerun.wine_program(ctx, "setup.exe")
    assert stopped == [] and ran == []


def test_affinity_running_after_the_program_is_left_running(tmp_path, monkeypatch):
    ctx, stopped, ran = setup(tmp_path, monkeypatch, [liveness.QUIET, liveness.RUNNING])
    winerun.wine_program(ctx, "setup.exe", allow_failure=True)
    assert len(ran) == 1 and stopped == [True]          # only the stop before it


def test_a_quiet_prefix_is_stopped_before_and_after(tmp_path, monkeypatch):
    ctx, stopped, _ran = setup(tmp_path, monkeypatch, [liveness.QUIET, liveness.LEFTOVERS])
    winerun.wine_program(ctx, "setup.exe")
    assert stopped == [True, True]
