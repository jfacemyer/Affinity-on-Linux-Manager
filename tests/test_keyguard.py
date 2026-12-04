"""A dialog that has just appeared ignores the keyboard, not the mouse."""
import os
import time

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
pytest.importorskip("PyQt6")

from PyQt6.QtCore import Qt  # noqa: E402
from PyQt6.QtTest import QTest  # noqa: E402
from PyQt6.QtWidgets import QApplication, QMessageBox  # noqa: E402

from affinity_manager import keyguard  # noqa: E402


@pytest.fixture
def app():
    app = QApplication.instance() or QApplication([])
    guard = keyguard.install(app)
    saved = guard.seconds
    yield guard
    guard.seconds = saved


def _question():
    box = QMessageBox(QMessageBox.Icon.Question, "Install Affinity now?", "Install it now?",
                      QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No)
    box.setDefaultButton(QMessageBox.StandardButton.Yes)
    answers = []
    box.finished.connect(answers.append)
    box.show()
    QApplication.processEvents()
    return box, answers


@pytest.mark.parametrize("key", [Qt.Key.Key_Return, Qt.Key.Key_Space, Qt.Key.Key_Escape, Qt.Key.Key_N])
def test_a_keystroke_right_after_it_appears_is_dropped(app, key):
    app.seconds = 30
    box, answers = _question()
    QTest.keyClick(box.focusWidget() or box, key)
    QApplication.processEvents()
    assert box.isVisible() and answers == []
    box.done(0)


def test_the_keyboard_works_once_the_guard_has_passed(app):
    app.seconds = 0.2
    box, answers = _question()
    time.sleep(0.3)
    QTest.keyClick(box.focusWidget() or box, Qt.Key.Key_Return)
    QApplication.processEvents()
    assert answers and not box.isVisible()


def test_a_click_is_never_held_back(app):
    app.seconds = 30
    box, answers = _question()
    QTest.mouseClick(box.button(QMessageBox.StandardButton.No), Qt.MouseButton.LeftButton)
    QApplication.processEvents()
    assert answers and not box.isVisible()


def test_installing_twice_keeps_one_guard(app):
    assert keyguard.install() is app
