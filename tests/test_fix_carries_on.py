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


@dataclass
class Undoes(Fake):
    """A later step that takes an earlier row's work away (wineboot putting
    the winmds back, a Wine start dropping font registrations)."""
    undoes: str = ""

    def install(self, ctx):
        super().install(ctx)
        ctx.options["done"].discard(self.undoes)


def test_an_install_ends_by_setting_up_again_what_a_later_step_undid(monkeypatch, tmp_path):
    """R4: the old installer re-ran the winmd clean-up, the OpenCL override
    and the font repair at the very end."""
    ran = []

    class Counted(Fake):
        def install(self, ctx):
            ran.append(self.key)
            super().install(ctx)

    comps = [Counted("wine", "Wine", ""), Counted("fonts", "Fonts", ""),
             Undoes("late", "Late", "", undoes="fonts"),
             Counted("affinity", "Affinity", "", needs_interaction=True)]
    monkeypatch.setattr(checks, "components", lambda: comps)
    monkeypatch.setattr(checks, "fixable", lambda _c: True)
    lines = []
    checks.install_new(Context(prefix=tmp_path / "p", log=lines.append))
    assert ran == ["wine", "fonts", "affinity", "fonts"]
    assert "Checking every part once more" in lines


def test_a_rows_repair_sets_up_again_what_depends_on_it(monkeypatch, tmp_path):
    """R18, decision 18: that step and its dependents. A dependent that is
    fine, one that is off, and one that asks the user are left alone."""
    ran = []

    @dataclass
    class Row(Fake):
        state: State | None = None

        def status(self, ctx):
            if self.state is not None and self.key not in ctx.options.setdefault("done", set()):
                return Status(self.state, self.key)
            return super().status(ctx)

        def install(self, ctx):
            ran.append(self.key)
            super().install(ctx)

    comps = [Row("wine", "Wine", ""),
             Row("dotnet48", "NET", "", requires=("wine",)),
             Row("fine", "Fine", "", requires=("wine",), state=State.OK),
             Row("title", "Title", "", requires=("wine",), state=State.OFF),
             Row("affinity", "Affinity", "", requires=("dotnet48",), needs_interaction=True),
             Row("loader", "Loader", "", requires=("affinity",)),
             Row("other", "Other", "")]
    monkeypatch.setattr(checks, "components", lambda: comps)
    monkeypatch.setattr(checks, "fixable", lambda _c: True)
    assert checks.dependents(["wine"]) == ["dotnet48", "fine", "title", "affinity", "loader"]
    ctx = Context(prefix=tmp_path, options={"done": {"affinity"}})
    checks.fix(ctx, ["wine"], with_dependents=True)
    assert ran == ["wine", "dotnet48", "loader"]
    ran.clear()
    checks.fix(Context(prefix=tmp_path), ["wine"])
    assert ran == ["wine"]
