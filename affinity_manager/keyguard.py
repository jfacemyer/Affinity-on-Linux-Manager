"""New dialogs ignore the keyboard for their first moment.

A question that appears by itself -- "Install Affinity now?" at the end of a
setup that ran for minutes -- takes the keyboard from whatever the user was
typing in, and the next keystroke answers it: Enter or Space presses the
default button, a letter its mnemonic, Escape cancels. It happened, and the
user saw only a flash.

So for GUARD_SECONDS after a dialog is shown, key presses and shortcuts aimed
at it are dropped. The mouse is not held back: a click is deliberate, and a
dialog opened by a click can be answered with the next one at once.
"""

from __future__ import annotations

import time

from PyQt6.QtCore import QEvent, QObject
from PyQt6.QtWidgets import QApplication, QDialog, QWidget

GUARD_SECONDS = 1.5
_UNTIL = "keyguardUntil"
_KEY_EVENTS = (
    QEvent.Type.KeyPress,
    QEvent.Type.KeyRelease,
    QEvent.Type.ShortcutOverride,
    QEvent.Type.Shortcut,
)


class KeyGuard(QObject):
    def __init__(self, seconds: float = GUARD_SECONDS, parent=None):
        super().__init__(parent)
        self.seconds = seconds

    def eventFilter(self, obj, event):  # noqa: N802 -- Qt's name
        kind = event.type()
        if kind == QEvent.Type.Show and isinstance(obj, QDialog):
            obj.setProperty(_UNTIL, time.monotonic() + self.seconds)
        elif kind in _KEY_EVENTS and isinstance(obj, QWidget):
            until = obj.window().property(_UNTIL)
            if until is not None and time.monotonic() < until:
                return True
        return False


def install(app: QApplication | None = None) -> KeyGuard:
    """Guard every dialog of the application. Once is enough; a second call
    returns the guard already there."""
    app = app or QApplication.instance()
    guard = getattr(app, "_affinity_key_guard", None)
    if guard is None:
        guard = KeyGuard(parent=app)
        app.installEventFilter(guard)
        app._affinity_key_guard = guard
    return guard
