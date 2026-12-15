"""The install and update log, the state panel's Time column, and the log window."""
import os
import sys
from pathlib import Path
from types import SimpleNamespace

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from PyQt6.QtWidgets import QApplication

from affinity_manager import installlog, installlogview, prefixlog, renaming, statepanel
from affinity_manager.setup import checks
from affinity_manager.setup.engine import State, Status

QAPP = QApplication.instance() or QApplication(sys.argv)


class Clock:
    def __init__(self):
        self.t = 100.0

    def __call__(self):
        return self.t


def comp(key, title):
    return SimpleNamespace(key=key, title=title)


def test_a_run_records_each_step_its_time_and_how_it_ended():
    clock = Clock()
    rec = installlog.Recorder("Work", "Install", clock=clock)
    wine, fonts = comp("wine", "Wine"), comp("fonts", "Core fonts")
    rec.step(wine, "start")
    clock.t += 42
    rec.step(wine, "check")
    clock.t += 3
    rec.step(wine, "done")
    rec.step(fonts, "start")
    clock.t += 7
    before, after = Status(State.MISSING, "none"), Status(State.OK, "Wine 11.22-r4")
    rec.outcome([(wine, before, after)])
    run = rec.finish(installlog.FAILED, "the download stopped")
    assert [(s["key"], s["seconds"], s["result"]) for s in run["steps"]] == [
        ("wine", 45.0, "done"), ("fonts", 7.0, "failed")]
    assert run["steps"][0]["before"] == "missing" and run["steps"][0]["after"] == "ok"
    assert run["seconds"] == 52.0 and run["error"] == "the download stopped"
    assert installlog.runs("Work")[-1]["operation"] == "Install"
    assert installlog.has_runs("Work") and not installlog.has_runs("Other")


def test_a_cancelled_run_marks_its_open_step_cancelled():
    rec = installlog.Recorder("Work", "Update all", clock=Clock())
    rec.step(comp("loader", "Loader"), "start")
    assert rec.finish(installlog.CANCELLED)["steps"][0]["result"] == "cancelled"


def test_durations_read_short():
    assert [installlog.duration(s) for s in (None, 4.4, 65, 3725)] == ["", "4s", "1m 05s", "1h 02m"]


def test_only_the_last_runs_are_kept():
    for i in range(installlog.MAX_RUNS + 5):
        installlog.Recorder("Work", f"Update {i}", clock=Clock()).finish(installlog.DONE)
    kept = installlog.runs("Work")
    assert len(kept) == installlog.MAX_RUNS and kept[-1]["operation"] == f"Update {installlog.MAX_RUNS + 4}"


def test_a_rename_carries_the_log():
    installlog.Recorder("Old", "Install", clock=Clock()).finish(installlog.DONE)
    installlog.rename("Old", "New")
    assert installlog.has_runs("New") and not installlog.has_runs("Old")
    assert installlog.path_for("New").parent == prefixlog.logs_dir()
    assert hasattr(renaming, "installlog")


def test_the_panel_times_each_step_and_keeps_the_times_afterwards(tmp_path):
    comps = {c.key: c for c in checks.components()}
    results = [(comps["wine"], Status(State.OK, "Wine 11.22-r4")),
               (comps["fonts"], Status(State.MISSING, "missing"))]
    panel = statepanel.StatePanel()
    panel._prefix = tmp_path
    panel._checked(str(tmp_path), results, None)
    assert panel.tree.isColumnHidden(4)                 # no run, no Time column
    panel.begin_run(tmp_path)
    panel.step_timing(tmp_path, "wine")
    panel._step_t0 -= 65                                 # as if it had run 65 s
    panel.step_timing(tmp_path, None)
    panel.end_run(tmp_path)
    rows = {panel.tree.topLevelItem(i).text(1): panel.tree.topLevelItem(i)
            for i in range(panel.tree.topLevelItemCount())}
    assert not panel.tree.isColumnHidden(4)
    assert rows["Wine"].text(4) == "1m 05s" and rows["Core fonts"].text(4) == ""


def test_the_log_window_lists_runs_newest_first_with_their_steps():
    clock = Clock()
    rec = installlog.Recorder("Work", "Install", clock=clock)
    rec.step(comp("wine", "Wine"), "start")
    clock.t += 30
    rec.step(comp("wine", "Wine"), "done")
    rec.finish(installlog.DONE)
    installlog.Recorder("Work", "Update all", clock=Clock()).finish(installlog.FAILED, "no network")
    dialog = installlogview.InstallLogDialog(None, "Work")
    assert dialog.list.count() == 2 and "Update all" in dialog.list.item(0).text()
    assert "Stopped: no network" in dialog.facts.text()
    dialog.list.setCurrentRow(1)
    step = dialog.steps.topLevelItem(0)
    assert step.text(1) == "Wine" and step.text(3) == "30s"


def test_every_row_has_a_description_and_the_hover_tip_shows_it():
    from affinity_manager import helpwindow
    for c in checks.components():
        lead, _project, url = helpwindow.about(c.title)
        assert 60 < len(lead) < 450, c.title          # a paragraph, not a section
        assert not url or url.startswith("https://")
    assert helpwindow.about("vkd3d-proton")[2] == "https://github.com/HansKristian-Work/vkd3d-proton"
    tip = statepanel.row_tooltip("Wine", "The Wine build this prefix runs on.")
    assert "Wine runs Windows programs" in tip and "Affinity on Linux Wine Builder" in tip
    assert helpwindow.online("components.md", "Core fonts").endswith("components.md#core-fonts")


def test_the_install_size_is_the_option_else_the_desktop():
    assert checks.install_size({"interface_dpi": 120, "interface_chosen": True,
                                "desktop_scale": 1.5}) == (120, True)
    assert checks.install_size({"desktop_scale": 1.5}) == (144, False)
    assert checks.install_size({"interface_dpi": 9999}) is None
    assert checks.install_size({}) is None


def test_a_run_closed_at_a_pause_is_recorded_paused(tmp_path, monkeypatch):
    monkeypatch.setattr(installlog.prefixlog, "logs_dir", lambda: tmp_path)
    t = iter(range(0, 1000, 5))
    r = installlog.Recorder("P", "Install", clock=lambda: next(t))
    r.step(SimpleNamespace(key="wine", title="Wine"), "start")
    r.step(SimpleNamespace(key="wine", title="Wine"), "done")
    run = r.finish(installlog.PAUSED)
    assert run["result"] == "paused" and run["steps"][0]["result"] == "done"
    assert installlog.runs("P")[-1]["result"] == "paused"


def test_the_chosen_size_is_set_right_after_wine_with_wine_stopped_first(tmp_path, monkeypatch):
    # 2026-12-07: Wine's lingering wineserver made the size step refuse, and
    # .NET's window opened at 96 dpi.
    from affinity_manager.setup import winerun
    from affinity_manager.setup.engine import Context, State, Status
    order = []
    monkeypatch.setattr(winerun, "stop_unless_affinity", lambda ctx, what: order.append("stop"))
    monkeypatch.setattr(checks, "set_interface_size",
                        lambda ctx, dpi, chosen=False: order.append(("size", dpi, chosen)))
    affinity = SimpleNamespace(key="affinity", status=lambda ctx: Status(State.OK, ""),
                               needs_interaction=True, carries_on=False)
    monkeypatch.setattr(checks, "components", lambda: [affinity])

    def fix(ctx, keys, include_updates, include_optional=False, skip=(), on_step=None):
        if not include_optional:
            return []                       # the last look over every row (R4)
        (ctx.prefix / "user.reg").write_text("WINE REGISTRY Version 2\n")
        assert on_step is not None
        on_step(SimpleNamespace(key="wine", title="Wine"), "done")
        order.append("dotnet48")
        return []
    monkeypatch.setattr(checks, "fix", fix)
    ctx = Context(prefix=tmp_path / "p", log=lambda line: None,
                  options={"interface_dpi": 168, "interface_chosen": True, "desktop_scale": 2.0})
    checks.install_new(ctx)
    assert order == ["stop", ("size", 168, True), "dotnet48"]


def test_the_chosen_size_survives_a_restart_of_the_manager():
    from affinity_manager import registry
    reg = registry.Registry.__new__(registry.Registry)
    reg.entries = [{"name": "P", "path": "/p"}]
    reg.save = lambda: None
    reg.set_install_pending("P", {"interface_dpi": 168, "interface_chosen": True,
                                  "desktop_scale": 2.0}, {"webview2"})
    options, skip = registry.install_pending(reg.entries[0])
    assert options["interface_dpi"] == 168 and options["interface_chosen"] is True
    assert checks.install_size(options) == (168, True) and skip == {"webview2"}


def test_help_headings_have_room_above_them():
    from affinity_manager import helpwindow
    win = helpwindow.HelpWindow(None)
    win.show_page("components.md")
    doc = win.text.document()
    margins = {}
    block = doc.begin()
    while block.isValid():
        level = block.blockFormat().headingLevel()
        if level:
            margins.setdefault(level, []).append(block.blockFormat().topMargin())
        block = block.next()
    line = helpwindow.QFontMetricsF(win.text.font()).lineSpacing()
    assert min(margins[3]) >= line * 1.4 and min(margins[2]) >= line * 1.9


def test_an_optional_step_left_out_is_not_done():
    # R56: it showed a green Done.
    rec = installlog.Recorder("Work", "Install", clock=Clock())
    title = comp("document-title", "Document title")
    rec.step(title, "start")
    rec.step(title, "skipped")
    assert rec.steps[0]["result"] == installlog.SKIPPED
    assert installlogview.RESULTS[installlog.SKIPPED][2] == "warn"
