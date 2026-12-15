"""Small main-window fixes from the 12-11 review queue (batch B). Offscreen."""
import os
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PyQt6.QtWidgets import QApplication

import AffinityLinuxManager as app

QAPP = QApplication.instance() or QApplication([])


def test_failure_titles_read_as_words():
    # R66: "Upgraded".rstrip("ed") made "Upgra failed".
    assert app.failed_title("Upgraded") == "Upgrade failed"
    assert app.failed_title("Installed") == "Install failed"
    assert app.failed_title("") == "Failed"


def test_an_exception_without_a_message_is_still_an_error():
    # R50: callers test the error text, so "" read as success.
    assert app.error_text(AssertionError()) == "AssertionError"
    assert app.error_text(ValueError("bad")) == "bad"


def test_task_thread_reports_a_bare_assert_as_failed():
    got = []

    def fn(_progress):
        raise AssertionError

    thread = app.TaskThread(fn)
    thread.done.connect(lambda result, error: got.append((result, error)))
    thread.run()                     # in this thread: the slot runs directly
    assert got == [(None, "AssertionError")]
