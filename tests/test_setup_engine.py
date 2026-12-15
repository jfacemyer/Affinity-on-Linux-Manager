"""The install engine: order, the survey and cancelling a download."""
from dataclasses import dataclass, field
from pathlib import Path

import pytest

from affinity_manager.setup.engine import (
    Cancelled,
    Context,
    InstallError,
    State,
    Status,
    ordered,
    survey,
)


@dataclass
class Fake:
    key: str
    requires: tuple[str, ...] = ()
    state: State = State.MISSING
    fails: bool = False
    lies: bool = False             # says it installed, but did not
    installs: list[str] = field(default_factory=list)
    title: str = ""
    summary: str = ""
    details: str = ""
    needs_interaction: bool = False

    def status(self, ctx):
        return Status(self.state)

    def install(self, ctx):
        self.installs.append(self.key)
        if self.fails:
            raise InstallError(f"{self.key} broke")
        if not self.lies:
            self.state = State.OK


def ctx(**kw):
    return Context(prefix=Path("/nonexistent"), **kw)


def test_requirements_come_first_and_order_is_otherwise_kept():
    a, b, c = Fake("a", requires=("c",)), Fake("b"), Fake("c")
    assert [x.key for x in ordered([a, b, c])] == ["b", "c", "a"]


def test_unknown_and_circular_requirements_are_refused():
    with pytest.raises(ValueError, match="requires z"):
        ordered([Fake("a", requires=("z",))])
    with pytest.raises(ValueError, match="circular"):
        ordered([Fake("a", requires=("b",)), Fake("b", requires=("a",))])


def test_survey_reports_every_component_even_if_one_check_breaks():
    class Unreadable(Fake):
        def status(self, ctx):
            raise OSError("permission denied")
    result = survey([Fake("a", state=State.OK), Unreadable("b")], ctx())
    assert [(c.key, s.state) for c, s in result] == [("a", State.OK), ("b", State.UNKNOWN)]
    assert "permission denied" in result[1][1].detail


def test_a_download_stops_at_once_when_cancelled():
    from affinity_manager.setup.engine import Context, download_note
    flag = []
    seen = []
    ctx = Context(prefix=Path("/nonexistent"), cancelled=lambda: bool(flag),
                  activity=lambda word, pct: seen.append((word, pct)))
    progress = download_note(ctx, "Wine")
    progress(50, 100)
    assert seen == [("Downloading", 50)]
    flag.append(True)
    with pytest.raises(Cancelled):
        progress(60, 100)
