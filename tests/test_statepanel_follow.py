"""During an install the list follows the step at work: centered when the
install moves on, left where the user scrolled while a step runs."""
import os
import sys
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from PyQt6.QtWidgets import QApplication

from affinity_manager import statepanel
from affinity_manager.setup import checks
from affinity_manager.setup.engine import State, Status

QAPP = QApplication.instance() or QApplication(sys.argv)


def installing_panel(tmp_path):
    comps = checks.components()
    panel = statepanel.StatePanel()
    panel.resize(700, 260)
    panel.show()
    panel._prefix = tmp_path
    panel._checked(str(tmp_path), [(c, Status(State.MISSING, "missing")) for c in comps], None)
    panel.begin_install(tmp_path)
    QAPP.processEvents()
    return panel, [c.key for c in comps]


def center_of(panel, key) -> tuple[int, int]:
    item = panel._row_for(key)
    rect = panel.tree.visualItemRect(item)
    return rect.center().y(), panel.tree.viewport().height() // 2


def test_a_new_step_is_centered(tmp_path):
    panel, keys = installing_panel(tmp_path)
    bar = panel.tree.verticalScrollBar()
    assert bar.maximum() > 0                       # the list is longer than the panel
    key = keys[len(keys) // 2]
    panel.install_step(key)
    QAPP.processEvents()
    row_y, middle = center_of(panel, key)
    assert abs(row_y - middle) < 40
    panel.end_install()


def test_scrolling_away_during_a_step_is_kept_until_the_next(tmp_path):
    panel, keys = installing_panel(tmp_path)
    bar = panel.tree.verticalScrollBar()
    panel.install_step(keys[len(keys) // 2])
    bar.setValue(0)                                # the user looks at the top
    panel.install_step(keys[len(keys) // 2], "Downloading", 40)   # same step, refilled
    panel.set_install_state(statepanel.RUNNING)
    assert bar.value() == 0
    last = keys[-1]
    panel.install_step(last)
    QAPP.processEvents()
    assert bar.value() > 0
    row_y, _middle = center_of(panel, last)
    assert panel.tree.viewport().rect().contains(0, row_y)
    panel.end_install()
