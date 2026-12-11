"""Opening a web link or a folder in the user's own programs.

xdg-open first, Qt's QDesktopServices only when there is no xdg-open. With a
session bus, Qt hands links to the desktop portal, which registers the
application by its desktop file name and refuses one with no installed menu
entry; on Plasma (xdg-desktop-portal 1.22, 2026-12-05) the manager's link to
GitHub Sponsors then opened nothing at all. xdg-open is what the desktop's own
"open with the default program" runs, and it needs no menu entry.
"""

from __future__ import annotations

import shutil
from pathlib import Path

from PyQt6.QtCore import QProcess, QUrl
from PyQt6.QtGui import QDesktopServices


def open_url(url: str | QUrl) -> bool:
    """Open a link (or a file:// URL) with the desktop's default program.
    True when something was started; whether it shows is up to the desktop."""
    text = url.toString() if isinstance(url, QUrl) else str(url)
    tool = shutil.which("xdg-open")
    if tool:
        started, _pid = QProcess.startDetached(tool, [text])
        if started:
            return True
    return QDesktopServices.openUrl(url if isinstance(url, QUrl) else QUrl(text))


def open_folder(path: str | Path) -> bool:
    """Show a folder in the file manager."""
    return open_url(QUrl.fromLocalFile(str(Path(path).expanduser())))


def show_file(path: str | Path) -> bool:
    """Show a file selected in the file manager (the FileManager1 D-Bus
    service, which Dolphin, Nautilus, Nemo and Thunar offer); else its folder.
    For a file to be dragged somewhere: a report into a GitHub issue."""
    path = Path(path).expanduser()
    try:
        from PyQt6.QtCore import QMetaType
        from PyQt6.QtDBus import QDBusArgument, QDBusConnection, QDBusMessage
        bus = QDBusConnection.sessionBus()
        if bus.isConnected():
            msg = QDBusMessage.createMethodCall(
                "org.freedesktop.FileManager1", "/org/freedesktop/FileManager1",
                "org.freedesktop.FileManager1", "ShowItems")
            # ShowItems takes (as s). A plain Python list goes out as av,
            # which every file manager refuses with InvalidArgs (seen on a
            # private bus with dbus-monitor, 2026-12-11), so type it.
            uris = QDBusArgument([QUrl.fromLocalFile(str(path)).toString()],
                                 QMetaType.Type.QStringList.value)
            msg.setArguments([uris, ""])
            reply = bus.call(msg)
            if reply.type() != QDBusMessage.MessageType.ErrorMessage:
                return True
    except ImportError:
        pass
    return open_folder(path.parent)

