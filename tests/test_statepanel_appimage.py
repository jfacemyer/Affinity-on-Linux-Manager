"""The state panel's AppImage row, which replaced the AppImage… window."""
import os
import sys
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
sys.path.insert(0, str(Path(__file__).resolve().parent))

import pytest
from PyQt6.QtWidgets import QApplication, QPushButton
from test_appimage import _two, make_prefix

from affinity_manager import appimage, statepanel

QAPP = QApplication.instance() or QApplication(sys.argv)


@pytest.fixture
def env(tmp_path, monkeypatch):
    from affinity_manager import registry
    monkeypatch.setattr(registry, "manager_dir", lambda: tmp_path / "Manager")
    home = tmp_path / "home"
    home.mkdir()
    return tmp_path, home


def facts(**over):
    base = {"linked": True, "image": "/x/Affinity-3.3.3-6.AppImage", "image_was": None,
            "version": "3.3.3-6", "built": "2026-12-02T00:00:00+00:00", "affinity": "3.3.3.1",
            "previous_affinity": None, "previous_size": 0, "interrupted": None, "snapshots": 0}
    base.update(over)
    return statepanel.AppImageFacts(**base)


def shown(f, tmp_path):
    panel = statepanel.StatePanel()
    asked = []
    panel.appimage_requested.connect(asked.append)
    panel._prefix = tmp_path
    panel._checked(str(tmp_path), [], f)
    rows = [panel.tree.topLevelItem(i) for i in range(panel.tree.topLevelItemCount())]
    row = next(r for r in rows if r is not None and r.text(1) == "AppImage")
    holder = panel.tree.itemWidget(row, 3)
    button = holder.findChild(QPushButton) if holder is not None else None
    assert isinstance(button, QPushButton)
    return panel, row, button, asked


def actions(button):
    menu = button.menu()
    return {a.text(): a for a in menu.actions() if a.text()} if menu else {}


def test_an_ordinary_prefix_has_no_appimage_row(tmp_path):
    prefix = make_prefix(tmp_path / "plain")
    assert statepanel.appimage_facts(prefix) is None
    panel = statepanel.StatePanel()
    panel._prefix = prefix
    panel._checked(str(prefix), [], None)
    assert panel.tree.topLevelItemCount() == 0


def test_the_facts_of_an_upgraded_install(env, monkeypatch):
    tmp, home = env
    _old, new, prefix, _profile = _two(tmp, home)
    appimage.upgrade(appimage.plan_upgrade(new, prefix))
    f = statepanel.appimage_facts(prefix)
    assert f is not None and f.linked and f.missing   # the test's image is no AppImage file
    monkeypatch.setattr(statepanel.appimagerun, "image_for", lambda inst: Path("/x/A.AppImage"))
    f = statepanel.appimage_facts(prefix)
    assert f is not None and not f.missing
    assert f.version == "3.3.2-1" and f.previous_affinity == "3.3.1.50"
    assert f.previous_size > 0 and f.interrupted is None
    assert "Affinity 3.3.1.50 kept to go back to" in f.detail()


def test_manage_offers_upgrade_go_back_delete_and_locate(tmp_path):
    _panel, row, button, asked = shown(facts(previous_affinity="3.3.2.9", previous_size=3 << 30),
                                       tmp_path)
    assert row.text(0) == "● OK" and button.text() == "Manage"
    menu = actions(button)
    assert menu["Upgrade from a newer AppImage…"].isEnabled()
    back = menu["Go back to Affinity 3.3.2.9, kept from the last upgrade"]
    drop = next(a for t, a in menu.items() if t.startswith("Delete the kept install ("))
    assert back.isEnabled() and drop.isEnabled()
    for action in (menu["Download the newest AppImage…"], menu["Upgrade from a newer AppImage…"],
                   back, drop, menu["Locate the AppImage…"]):
        action.trigger()
    assert asked == ["download", "upgrade", "switch", "remove-previous", "locate"]


def test_nothing_kept_means_no_going_back(tmp_path):
    _panel, _row, button, _asked = shown(facts(), tmp_path)
    menu = actions(button)
    assert not menu["Go back to the previous install"].isEnabled()
    assert not menu["Delete the kept install"].isEnabled()


def test_an_interrupted_upgrade_offers_only_finish_or_undo(tmp_path):
    panel, row, button, asked = shown(facts(interrupted="An upgrade started 2026-12-05 did not finish."),
                                      tmp_path)
    assert row.text(0) == "✕ Interrupted" and button.text() == "Finish or undo"
    assert button.menu() is None
    button.click()
    assert asked == ["resume"]
    assert "1 to update or repair" in panel.summary.text()


def test_a_moved_appimage_says_so_and_offers_locate_first(tmp_path):
    _panel, row, button, _asked = shown(facts(image=None, image_was="/old/A.AppImage"), tmp_path)
    assert row.text(0) == "▲ Not found" and "/old/A.AppImage" in row.text(2)
    assert next(iter(actions(button))) == "Locate the AppImage…"


def test_its_button_waits_while_the_manager_is_busy(tmp_path):
    panel, _row, _button, _asked = shown(facts(), tmp_path)
    panel.set_busy(True)
    rows = [panel.tree.topLevelItem(i) for i in range(panel.tree.topLevelItemCount())]
    row = next(r for r in rows if r is not None and r.text(1) == "AppImage")
    widget = panel.tree.itemWidget(row, 3)
    assert widget is not None and not widget.isEnabled()


def test_the_window_has_no_appimage_button_and_copies_has_no_captions():
    source = (Path(__file__).resolve().parents[1] / "AffinityLinuxManager.py").read_text()
    assert "appimage_button" not in source.replace("install_appimage_button", "")
    assert "COPY_CAPTIONS" not in source


def owned_panel(tmp_path, f=None):
    """A prefix that runs from its AppImage, with a Wine row and an outdated loader."""
    from affinity_manager.setup import checks
    from affinity_manager.setup.engine import State, Status
    comps = {c.key: c for c in checks.components()}
    results = [(comps["wine"], Status(State.MISSING, "no Wine build linked to this prefix")),
               (comps["loader"], Status(State.OUTDATED, "loader 1.0.2", available="1.1.0"))]
    panel = statepanel.StatePanel()
    panel._prefix = tmp_path
    panel._checked(str(tmp_path), results, f or facts(wine="11.22-r3"))
    rows = {r.text(1): r for r in (panel.tree.topLevelItem(i)
                                   for i in range(panel.tree.topLevelItemCount())) if r is not None}
    return panel, rows


def test_an_appimage_install_shows_its_pieces_but_offers_nothing_to_change(tmp_path):
    panel, rows = owned_panel(tmp_path)
    wine = next(r for t, r in rows.items() if t.startswith("Wine"))
    assert wine.text(0) == "● In the AppImage" and "11.22-r3 inside the AppImage" in wine.text(2)
    loader = next(r for t, r in rows.items() if "loader" in t.lower())
    assert panel.tree.itemWidget(loader, 3) is None and panel.tree.itemWidget(wine, 3) is None
    assert not panel.update_all.isEnabled() and panel.planned() == []
    assert panel.summary.text().startswith("Runs from its AppImage")
    assert "to update or repair" not in panel.summary.text()


def test_the_appimage_supersedes_every_rows_own_verdict(tmp_path):
    # Not "Update" or "Missing": what the AppImage brought, and what would change it.
    from affinity_manager.setup import checks
    from affinity_manager.setup.engine import State, Status
    comps = {c.key: c for c in checks.components()}
    panel = statepanel.StatePanel()
    panel._prefix = tmp_path
    panel._checked(str(tmp_path), [
        (comps["loader"], Status(State.OUTDATED, "loader 1.0.2", available="1.2.0")),
        (comps["vcrun2022"], Status(State.MISSING, "the C++ runtime overrides are not set")),
        (comps["opencl"], Status(State.UNKNOWN, "no Wine build to start Affinity with")),
        (comps["dotnet48"], Status(State.OK, ".NET Framework 4.8", advice="Differs"))],
        facts(wine="11.22-r4"))
    rows = {r.text(1): r for r in (panel.tree.topLevelItem(i)
                                   for i in range(panel.tree.topLevelItemCount())) if r is not None}
    loader = next(r for t, r in rows.items() if "loader" in t.lower())
    assert loader.text(0) == "● In the AppImage" and "a newer AppImage brings 1.2.0" in loader.text(2)
    assert rows["Visual C++ runtime"].text(0) == "○ Not in the AppImage"
    assert rows["OpenCL"].text(0) == "– Not checked here"
    assert rows[".NET Framework 4.8"].text(0) == "● In the AppImage"      # no "Differs"
    assert "suggestion" not in panel.summary.text()


def test_manage_offers_managing_it_as_a_regular_prefix(tmp_path):
    _panel, _row, button, asked = shown(facts(), tmp_path)
    actions(button)["Manage as a regular prefix…"].trigger()
    assert asked == ["regular"]


def test_a_lost_appimage_offers_four_ways_out(tmp_path):
    _panel, row, button, _asked = shown(facts(image=None, image_was="/old/A.AppImage"), tmp_path)
    assert list(actions(button))[:4] == ["Locate the AppImage…", "Download the newest AppImage…",
                                         "Upgrade from another AppImage…", "Manage as a regular prefix…"]
    assert "manage it as a regular prefix" in row.text(2)


def test_a_self_contained_install_is_managed_like_any_prefix(tmp_path):
    panel, rows = owned_panel(tmp_path, facts(linked=False, image=None))
    loader = next(r for t, r in rows.items() if "loader" in t.lower())
    assert panel.tree.itemWidget(loader, 3) is not None
    assert panel.update_all.isEnabled() or panel.busy
    _panel, _row, button, _asked = shown(facts(linked=False, image=None), tmp_path)
    assert "Manage as a regular prefix…" not in actions(button)


def test_the_appimage_rows_come_first(tmp_path):
    panel, _rows = owned_panel(tmp_path)
    first = panel.tree.topLevelItem(0)
    assert first is not None and first.text(0) == statepanel.APPIMAGE


@pytest.mark.parametrize("owned", [False, True])
def test_opencl_that_is_off_says_off(tmp_path, owned):
    # Not a green OK beside "off: ...": Joshua, 2026-12-11.
    from affinity_manager.setup import checks
    from affinity_manager.setup.engine import State, Status
    comps = {c.key: c for c in checks.components()}
    panel = statepanel.StatePanel()
    panel._prefix = tmp_path
    panel._checked(str(tmp_path), [
        (comps["opencl"], Status(State.OK, "no OpenCL driver is installed on this system",
                                 advice=checks.OPENCL_OFF))], facts() if owned else None)
    rows = [panel.tree.topLevelItem(i) for i in range(panel.tree.topLevelItemCount())]
    assert next(r for r in rows if r.text(1) == "OpenCL").text(0) == "▲ OFF"
