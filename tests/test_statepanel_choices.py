"""A state panel row's own choices: the interface size first (decision 14)."""
import os
import sys
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from PyQt6.QtWidgets import QApplication, QPushButton

from affinity_manager import statepanel
from affinity_manager.setup import checks
from affinity_manager.setup.engine import State, Status

QAPP = QApplication.instance() or QApplication(sys.argv)
DPI = next(c for c in checks.components() if c.key == "dpi")


def panel_with(status, tmp_path):
    panel = statepanel.StatePanel()
    asked = []
    panel.choice_requested.connect(lambda *a: asked.append(a))
    panel._prefix = tmp_path
    panel._checked(str(tmp_path), [(DPI, status)], None)
    rows = [panel.tree.topLevelItem(i) for i in range(panel.tree.topLevelItemCount())]
    row = next(r for r in rows if r is not None and r.text(1) == "Interface size")
    holder = panel.tree.itemWidget(row, 3)
    buttons = holder.findChildren(QPushButton)
    return panel, row, buttons, asked


def test_a_differing_size_is_advice_with_one_click_to_match(tmp_path):
    st = Status(State.OK, "interface at 100%; the desktop is at 150%", advice="Differs",
                values={"dpi": 96, "desktop": 144, "chosen": False})
    panel, row, buttons, asked = panel_with(st, tmp_path)
    assert row.text(0) == "▲ Differs"
    assert [b.text() for b in buttons] == ["Match desktop (150%)", "More"]
    assert "to update or repair" not in panel.summary.text()   # advice is not a problem
    assert panel.summary.text() == "1 of 1 OK · a suggestion for Interface size"
    buttons[0].click()
    sizes = [a.text() for a in buttons[1].menu().actions() if a.text()]
    assert sizes[0] == "Match desktop (150%)" and "125%" in sizes and "300%" in sizes
    next(a for a in buttons[1].menu().actions() if a.text() == "125%").trigger()
    assert asked == [("dpi", "match", 144), ("dpi", "size", 120)]


def test_a_matching_size_offers_only_change_size(tmp_path):
    st = Status(State.OK, "interface at 150%, as the desktop",
                values={"dpi": 144, "desktop": 144, "chosen": False})
    _panel, row, buttons, _asked = panel_with(st, tmp_path)
    assert row.text(0) == "● OK"
    assert [b.text() for b in buttons] == ["Change size"]
    checked = [a.text() for a in buttons[0].menu().actions() if a.isChecked()]
    assert checked == ["150%"]


def test_choices_wait_while_the_manager_is_busy(tmp_path):
    st = Status(State.OK, "x", values={"dpi": 144, "desktop": 144, "chosen": False})
    panel, _row, _buttons, _asked = panel_with(st, tmp_path)
    panel.set_busy(True)
    rows = [panel.tree.topLevelItem(i) for i in range(panel.tree.topLevelItemCount())]
    row = next(r for r in rows if r is not None and r.text(1) == "Interface size")
    holder = panel.tree.itemWidget(row, 3)
    assert holder is not None and not holder.isEnabled()


def test_update_all_says_what_it_will_do(tmp_path):
    by_key = {c.key: c for c in checks.components()}
    panel = statepanel.StatePanel()
    panel._prefix = tmp_path
    panel._checked(str(tmp_path), [
        (by_key["winmetadata"], Status(State.BROKEN, "shadowed")),
        (by_key["dpi"], Status(State.OK, "x", advice="Differs", values={"dpi": 96, "desktop": 144})),
        (by_key["document-title"], Status(State.OFF, "optional")),
        (by_key["renderer"], Status(State.BROKEN, "gdi", action=False)),
        (by_key["loader"], Status(State.OUTDATED, "1.0.2", available="1.1.0")),
    ], None)
    assert panel.planned() == ["Repair WinRT metadata", "Update Affinity on Linux loader (to 1.1.0)"]
