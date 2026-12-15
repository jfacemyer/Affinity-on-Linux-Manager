"""fix() on the way through an install: a component Affinity works without
(WebView2, decision 7) is logged and passed over when it fails; asked for by
name, its failure is reported (R1)."""
from dataclasses import dataclass

import pytest

from affinity_manager.setup import checks
from affinity_manager.setup.engine import Context, InstallError, State, Status


@dataclass
class Fake(checks.Check):
    fails: bool = False

    def status(self, ctx):
        done = ctx.options.setdefault("done", set())
        return Status(State.OK if self.key in done else State.MISSING, self.key)

    def install(self, ctx):
        if self.fails:
            raise InstallError(f"{self.key} setup failed")
        ctx.options["done"].add(self.key)


@pytest.fixture
def parts(monkeypatch):
    comps = [Fake("wine", "Wine", ""),
             Fake("webview2", "WebView2", "", fails=True, carries_on=True),
             Fake("loader", "Loader", "")]
    monkeypatch.setattr(checks, "components", lambda: comps)
    monkeypatch.setattr(checks, "fixable", lambda _c: True)
    return comps


def test_a_webview2_failure_does_not_stop_the_install(parts, tmp_path):
    lines = []
    ctx = Context(prefix=tmp_path, log=lines.append)
    done = checks.fix(ctx, None, include_updates=False)
    assert [c.key for c, _b, _a in done] == ["wine", "loader"]
    assert any("WebView2 was not set up" in line for line in lines)


def test_webview2_asked_for_by_name_reports_its_failure(parts, tmp_path):
    with pytest.raises(InstallError, match="webview2 setup failed"):
        checks.fix(Context(prefix=tmp_path), ["webview2"])


def test_a_required_piece_still_stops_the_install(parts, tmp_path):
    parts[2].fails = True
    with pytest.raises(InstallError, match="loader setup failed"):
        checks.fix(Context(prefix=tmp_path), None, include_updates=False)


def test_webview2_is_the_one_that_carries_on():
    assert [c.key for c in checks.components() if c.carries_on] == ["webview2"]
