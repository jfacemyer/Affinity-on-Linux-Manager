#!/usr/bin/env python3
"""Affinity on Linux Manager -- several Affinity prefixes, tracked.

AffinityOnLinux installs one Affinity, into ~/.AffinityLinux, and remembers one
custom location. That is the right shape for most people and the wrong shape as
soon as you need two: a working install you cannot afford to break, and a new
release to try.

This manages the set. It does not install anything itself -- it runs the
AffinityOnLinux installer against a prefix you name, which is the only part
that was missing.

    ./AffinityLinuxManager.py
"""

from __future__ import annotations

import contextlib
import html
import os
import re
import shutil
import sys
import threading
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from PyQt6 import sip
from PyQt6.QtCore import (
    QEvent,
    QObject,
    QProcess,
    QProcessEnvironment,
    Qt,
    QThread,
    QTimer,
    QUrl,
    pyqtSignal,
)
from PyQt6.QtGui import QBrush, QColor, QIcon, QKeySequence, QShortcut
from PyQt6.QtWidgets import (
    QAbstractItemView,
    QStyle,
    QToolButton,
    QWhatsThis,
    QApplication,
    QComboBox,
    QFrame,
    QScrollArea,
    QSizePolicy,
    QCheckBox,
    QDialog,
    QDialogButtonBox,
    QFileDialog,
    QFormLayout,
    QHBoxLayout,
    QButtonGroup,
    QHeaderView,
    QInputDialog,
    QLabel,
    QLineEdit,
    QMainWindow,
    QMenu,
    QMessageBox,
    QSplitter,
    QProgressBar,
    QPushButton,
    QRadioButton,
    QTreeWidget,
    QTreeWidgetItem,
    QVBoxLayout,
    QWidget,
)

from affinity_manager import (
    __version__,
    affinityupdate,
    appimage,
    appimagefetch,
    appimagerun,
    backups,
    basemove,
    coldstart,
    commands as commands_mod,
    defaultentry,
    desktopentry,
    helpwindow,
    hostlibs,
    hosttools,
    discover,
    freshprofile,
    keyguard,
    liveness,
    prefsseed,
    removal,
    renaming,
    snapshots,
    startcheck,
    installlog,
    opener,
    oplock,
    prefixlog,
    prefixstate,
    probe,
    release,
    renderer,
    report as report_mod,
    selfentry,
    selfupdate,
    signin,
    signincopy,
    signinroute,
    singleinstance,
    registry,
    ui,
    uistate,
    maintenance,
    managerfiles,
    managerfilesview,
    winename,
)
from affinity_manager.setup import affinity_setup
from affinity_manager.setup import catalog as setup_catalog
from affinity_manager.setup import checks as setup_checks
from affinity_manager.setup import engine as setup_engine
from affinity_manager import statepanel as statepanel_mod
from affinity_manager.statepanel import StatePanel


class UpdateCheckThread(QThread):
    """Ask once, off the UI thread, whether a newer release exists. Any
    failure is silence: selfupdate.fetch_latest returns None for it."""

    found = pyqtSignal(object)

    def run(self):
        latest = selfupdate.fetch_latest()
        if selfupdate.worth_offering(latest):
            self.found.emit(latest)


class AffinityReleaseThread(QThread):
    """The daily Affinity release check (decision 16), off the UI thread.
    Offline is silence: affinityupdate.check returns None for it."""

    found = pyqtSignal(object)  # ty: ignore[missing-argument]

    def run(self):
        found = affinityupdate.check_if_due()
        if found:
            self.found.emit(found)


class ProbeThread(QThread):
    """Prefix inspection off the UI thread.

    disk_usage walks the tree, and a prefix is several gigabytes across tens of
    thousands of files on a disk that may be spun down. Doing that inline froze
    the window for seconds at a time."""

    done = pyqtSignal(list)

    def __init__(self, entries):
        super().__init__()
        self.entries = list(entries)

    def run(self):
        """One unreadable prefix must not cost the others, or the window.

        probe.describe walks the prefix, and iterdir raises for a directory
        that can be traversed but not listed: a prefix installed under sudo, a
        mode-0111 directory, an sshfs or NFS mount whose connection has
        dropped so is_dir() answers from cache and iterdir() returns ESTALE.
        Unguarded, that exception left QThread.run and Qt aborted the process
        -- the manager vanished, with no message, because one row in a list
        could not be measured."""
        rows = []
        for entry in self.entries:
            try:
                info = probe.describe(entry["path"])
                info["size"] = (probe.disk_usage(entry["path"])
                                if info["exists"] else 0)
                # A prefix that lost renderer=vulkan stays on OpenGL however
                # it is started; put it back while nothing runs in it. Not in
                # a linked AppImage install: its Wine and its settings are the
                # AppImage's, which may want something else.
                try:
                    info["renderer_restored"] = (
                        info.get("appimage") != appimage.LINKED
                        and renderer.restore_vulkan(entry["path"]))
                except OSError:
                    info["renderer_restored"] = False
            except Exception as exc:
                info = {"path": entry["path"], "exists": False,
                        "is_prefix": False, "has_affinity": False,
                        "affinity_version": None, "wine": None,
                        "wine_builds": [], "running": False, "pids": [],
                        "size": 0, "unreadable": str(exc)}
            rows.append((entry, info))
        self.done.emit(rows)


class SizesThread(QThread):
    """Prefix sizes, one at a time, each reported as soon as it is known.

    stop() is honored between prefixes: one walk cannot be interrupted, but a
    dialog that closes does not wait for the rest."""

    measured = pyqtSignal(str, object)

    def __init__(self, paths):
        super().__init__()
        self.paths = list(paths)
        self._stopped = False

    def stop(self, *_args):
        self._stopped = True

    def run(self):
        for path in self.paths:
            if self._stopped:
                return
            try:
                size = probe.disk_usage(path)
            except Exception:  # noqa: BLE001, S112 -- a thread's run: nothing may escape; the row keeps "…"
                continue
            self.measured.emit(path, size)


class CloneThread(QThread):
    """Copying a prefix off the UI thread.

    Several gigabytes across tens of thousands of files. Inline, the window
    stops answering the compositor and the desktop offers to kill it."""

    done = pyqtSignal(list, str)
    progress = pyqtSignal(int)

    def __init__(self, plan):
        super().__init__()
        self.plan = plan

    def run(self):
        try:
            problems = maintenance.clone(self.plan, progress=self.progress.emit)
        except Exception as exc:                      # surfaced, not swallowed
            self.done.emit([], error_text(exc))
            return
        self.done.emit(problems, "")


def error_text(exc: BaseException) -> str:
    """An exception as the error a thread reports. Callers treat "" as
    success, so an exception with no message (a bare assert, StopIteration)
    must still say something (R50)."""
    return str(exc) or type(exc).__name__


def fit_to_contents(dialog, *, min_width=420):
    """Size a dialog to what it holds, once, on first show.

    Every dialog here used to carry a hand-picked setMinimumWidth, which is a
    guess that is wrong as soon as the content changes -- a prefix with five
    Wine builds and long names needs a wider box than one with two, and the
    fixed width either clipped the text or left half the dialog empty.

    Qt will do it: adjustSize() asks the layout what it wants. The parts worth
    adding are a floor, so a nearly empty dialog is not a postage stamp, and a
    ceiling at the available screen, so a list of thirty items does not open
    taller than the display and put its buttons out of reach."""
    dialog.adjustSize()
    want = dialog.sizeHint()
    screen = dialog.screen() or QApplication.primaryScreen()
    avail = screen.availableGeometry() if screen else None

    width = max(want.width(), min_width)
    height = want.height()
    if avail:
        width = min(width, int(avail.width() * 0.9))
        height = min(height, int(avail.height() * 0.85))
    dialog.resize(width, height)


class SizedDialog(QDialog):
    """A dialog that sizes itself to its contents the first time it is shown.

    Done in showEvent rather than at the end of __init__ because a layout does
    not know what it wants until its widgets have been polished by the
    stylesheet -- font sizes and padding come from ui.apply(), and asking
    before that gives a box sized for the wrong font."""

    FIT_MIN_WIDTH = 420

    def showEvent(self, event):
        super().showEvent(event)
        if not getattr(self, "_fitted", False):
            self._fitted = True
            fit_to_contents(self, min_width=self.FIT_MIN_WIDTH)
            # A size the user dragged it to last time wins over the fitted
            # one, made to fit the screen it opens on now.
            saved = uistate.dialog_size(type(self).__name__)
            screen = self.screen() or QApplication.primaryScreen()
            if saved and screen:
                avail = screen.availableGeometry()
                self.resize(*uistate.clamp(*saved, avail.width(), avail.height()))
            self._placed_size = self.size()

    def resizeEvent(self, event):
        super().resizeEvent(event)
        # Spontaneous means the window system did it: the user dragging an
        # edge. The first configure after showing is spontaneous too, but
        # arrives at the size already set, so it is not mistaken for a choice.
        placed = getattr(self, "_placed_size", None)
        if event.spontaneous() and placed is not None and event.size() != placed:
            self._user_sized = True

    def hideEvent(self, event):
        if getattr(self, "_user_sized", False):
            uistate.put_dialog_size(type(self).__name__, self.width(), self.height())
        super().hideEvent(event)


SPONSOR_TEXT = """
<h3>Affinity on Linux Manager</h3>
<p>This app: several Affinity installs side by
side, the Default your desktop opens, settings snapshots, backups and safe
upgrades, and installs from an AppImage.</p>

<h3>Affinity Wine builds</h3>
<p><b>About 130 of the 160 patches</b> in the Wine that runs Affinity: a
faster, hardware-accelerated interface, pen-tablet pressure, native file
dialogs, window and focus fixes, and fixes for
crashes and hangs. Each new Wine release is ported and tested.</p>

<h3>Affinity on Linux loader</h3>
<p>Fixes to Affinity's own behavior under Wine, applied in memory as it
starts. Grown by jfacemyer from Noah Curoe's AffinityPluginLoader and
WineFix.</p>

<h3>Affinity on Linux installer</h3>
<p><b>Maintained by jfacemyer</b>, building on the installer ryzendew started:
the launcher that opens documents from your file manager and completes the
Canva sign-in, font repairs, the loader and these Wine builds, and keeping it
current with each Affinity and Wine release.</p>

<h3>Huge shout-out</h3>
<p>To <a href="https://github.com/ryzendew">ryzendew</a>, whose
<a href="https://github.com/ryzendew/Linux-Affinity-Installer">Affinity on Linux
installer</a> and Wine builds are the spiritual precursor to this Manager: they
showed that Affinity can run well on Linux, and got a great many people
started. Please consider supporting him for his work too, on
<a href="https://ko-fi.com/tlv">Ko-fi</a> or
<a href="https://paypal.me/gamedev1909">PayPal</a>.</p>
<p>To <a href="https://github.com/ElementalWarrior">ElementalWarrior</a>, whose
Wine fork first got Affinity running on Linux, and is still the base of the
Affinity Wine builds.</p>
<p>And to Noah Curoe, whose
<a href="https://github.com/noahc3/AffinityPluginLoader">AffinityPluginLoader</a>
and WineFix the loader grew from.</p>
"""


class SignInDialog(SizedDialog):
    """Sign-in help (decision 18): hand a pasted Canva sign-in link to this
    prefix's running Affinity, for when the browser's handoff does not
    arrive. The link is a credential: shown masked, never logged."""

    FIT_MIN_WIDTH = 580

    def __init__(self, parent, entry):
        super().__init__(parent)
        self.entry = entry
        name = entry["name"]
        self.setWindowTitle(f"Sign-in help: {name}")
        layout = QVBoxLayout(self)
        layout.setContentsMargins(20, 18, 20, 16)
        layout.setSpacing(12)
        text = QLabel(
            "Signing in to Canva opens your browser. When you finish there, the browser "
            "hands a link back to the Affinity that asked for it. If Affinity does "
            "not sign in:<ol>"
            f"<li>Keep Affinity open in <b>{name}</b>.</li>"
            "<li>Copy the address of the browser's last page, or the affinity:// link it "
            "offers to open.</li>"
            "<li>Paste it here and press <b>Hand to Affinity</b>.</li></ol>"
            "The link works for a few minutes only. If nothing happens, sign in again in "
            "the browser and paste the new one.")
        text.setWordWrap(True)
        text.setTextFormat(Qt.TextFormat.RichText)
        layout.addWidget(text)
        self.link = QLineEdit()
        self.link.setEchoMode(QLineEdit.EchoMode.Password)
        self.link.setPlaceholderText("affinity://… or the browser page's address")
        self.link.setToolTip("The sign-in link, hidden because it signs in as you")
        self.link.textChanged.connect(self._changed)
        layout.addWidget(self.link)
        self.outcome = QLabel("")
        self.outcome.setWordWrap(True)
        layout.addWidget(self.outcome)
        row = QHBoxLayout()
        row.addStretch(1)
        close = QPushButton("Close")
        close.setToolTip("Close this window")
        close.clicked.connect(self.reject)
        self.hand = QPushButton("Hand to Affinity")
        self.hand.setObjectName("actionButton")
        self.hand.setProperty("class", "primary")
        self.hand.setToolTip(f"Give the link to Affinity running in {name}")
        self.hand.setEnabled(False)
        self.hand.clicked.connect(self.hand_over)
        row.addWidget(close)
        row.addWidget(self.hand)
        layout.addLayout(row)
        ui.apply(self)

    def _changed(self, text):
        url = signin.extract(text)
        self.hand.setEnabled(url is not None)
        self.outcome.setText("" if url or not text.strip() else
                            "That is not an affinity:// sign-in link, or a page address "
                            "carrying one.")

    def hand_over(self):
        url = signin.extract(self.link.text())
        if url is None:
            return
        path = Path(self.entry["path"]).expanduser()
        if liveness.scan(path).state != liveness.RUNNING:
            self.outcome.setText(f"Affinity is not running in {self.entry['name']}. Start it, "
                                "then press Hand to Affinity again.")
            return
        # The router and take_sign_in both require this: on a Wine that cannot
        # take the callback (11.0 to 11.18 without our patches), the second
        # launch kills the running Affinity and its unsaved work (R43).
        if not defaultentry.sign_in_supported(path):
            self.outcome.setText(f"Affinity is running in {self.entry['name']}, whose Wine cannot "
                                 "take the Canva sign-in. Change Wine there, or sign in from "
                                 "another prefix.")
            return
        if not signinroute.has_facades(str(path)):
            self.outcome.setText(f".NET's WinRT facades are missing in {self.entry['name']}, so "
                                "Affinity there cannot take the sign-in. Close Affinity, check "
                                "this prefix and install the .NET WinRT facades row, then sign "
                                "in again.")
            return
        recorded = signinroute.waiting_for(str(path))
        if recorded and signinroute.exchange_id(url) not in recorded:
            self.outcome.setText("This link is from an earlier sign-in, or from another prefix, "
                                "so Affinity here would ignore it. In Affinity, choose Log in "
                                "again, finish in the new browser tab, and paste that link.")
            return
        try:
            command, _ = defaultentry.launch_command(path)
        except FileNotFoundError as exc:
            self.outcome.setText(str(exc))
            return
        env = QProcessEnvironment.systemEnvironment()
        for key, value in command.env.items():
            env.insert(key, str(value))
        process = QProcess(self)
        process.setProgram(str(command.argv[0]))
        process.setArguments([str(a) for a in command.argv[1:]] + [url])
        process.setProcessEnvironment(env)
        process.setWorkingDirectory(str(path))
        ok, _pid = process.startDetached()
        prefixlog.write(self.entry["name"], f"Sign-in help: handed a {len(url)}-character link "
                        "to Affinity" if ok else "Sign-in help: the handoff did not start")
        if ok:
            self.link.clear()
            self.outcome.setText("Handed to Affinity. If it does not sign in within a few seconds, "
                                "the link had expired: sign in again in the browser and paste "
                                "the new one.")
        else:
            self.outcome.setText("The handoff could not be started; see the prefix log.")


class SponsorDialog(SizedDialog):
    """What a sponsorship pays for: the projects, and jfacemyer's part in each,
    then a shout-out to ryzendew's projects, the Manager's precursor, with his
    own support links, and to Noah Curoe's AffinityPluginLoader. Links open
    with xdg-open, like the button (Qt's own route went to the portal and
    opened nothing on Plasma)."""

    FIT_MIN_WIDTH = 560

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setWindowTitle("Support the Affinity on Linux Manager project")
        layout = QVBoxLayout(self)
        layout.setContentsMargins(20, 18, 20, 16)
        layout.setSpacing(12)

        text = QLabel(SPONSOR_TEXT)
        text.setWordWrap(True)
        text.setTextFormat(Qt.TextFormat.RichText)
        text.setMaximumWidth(560)
        text.setOpenExternalLinks(False)
        text.linkActivated.connect(self.open_link)
        layout.addWidget(text)

        row = QHBoxLayout()
        row.addStretch(1)
        close = QPushButton("Close")
        close.clicked.connect(self.reject)
        self.sponsor = QPushButton("Support jfacemyer on GitHub Sponsors")
        self.sponsor.setObjectName("actionButton")
        self.sponsor.setProperty("class", "primary")
        self.sponsor.setToolTip(SPONSOR_URL)
        self.sponsor.setDefault(True)
        self.sponsor.clicked.connect(self.open_page)
        row.addWidget(close)
        row.addWidget(self.sponsor)
        layout.addLayout(row)

    def open_link(self, url):
        if not opener.open_url(url):
            QMessageBox.information(self, "Open link",
                                    f"Couldn't open a browser. The address is:\n{url}")

    def open_page(self):
        if not opener.open_url(SPONSOR_URL):
            QMessageBox.information(
                self, "Sponsor",
                f"Couldn't open a browser. The sponsor page is:\n{SPONSOR_URL}")
            return
        self.accept()


class ConfirmDialog(SizedDialog):
    """A destructive action, behind a deliberate tick and a button.

    This replaces typing the prefix name to confirm. Retyping a name proves
    dexterity, not intent -- and the name was printed on the same screen, so it
    was a copying exercise. A tick that arms the button is two deliberate acts
    against the same question, which is the thing actually worth requiring, and
    it does not punish anyone whose prefix is called
    AffinityLinux_26-09-16_-_Working_3.3_Test."""

    def __init__(self, parent, title, message, *, tick="Yes, I really want to do this",
                 confirm="Delete"):
        super().__init__(parent)
        self.setWindowTitle(title)
        self.setModal(True)
        ui.apply(self)

        layout = QVBoxLayout(self)
        layout.setSpacing(14)

        body = QLabel(message)
        body.setWordWrap(True)
        body.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        layout.addWidget(body)

        self.tick = ArmBox(tick, f"Required — {confirm} stays off until this is ticked.")
        layout.addWidget(self.tick)

        buttons = QDialogButtonBox(
            QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel
        )
        self.ok = buttons.button(QDialogButtonBox.StandardButton.Ok)
        self.ok.setText(confirm)
        self.ok.setEnabled(False)
        self.ok.setProperty("class", "danger")
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        layout.addWidget(buttons)

        # The tick arms the button; unticking disarms it again.
        self.tick.toggled.connect(self.ok.setEnabled)
        buttons.button(QDialogButtonBox.StandardButton.Cancel).setDefault(True)
        fit_to_contents(self, min_width=520)

    @staticmethod
    def ask(parent, title, message, **kwargs) -> bool:
        dialog = ConfirmDialog(parent, title, message, **kwargs)
        return dialog.exec() == QDialog.DialogCode.Accepted and dialog.tick.isChecked()


class ArmBox(QFrame):
    """The tick that arms a destructive button -- made impossible to miss.

    It was a plain checkbox among the other rows, and the button it arms was
    greyed out with nothing to say why; the dialog looked broken. Now it sits
    in its own bordered box with a REQUIRED line under it, turns green when
    ticked, and the line says what is still missing when something else (a
    running prefix, nothing chosen) is what keeps the button off."""

    toggled = pyqtSignal(bool)

    def __init__(self, text, required="Required — the button stays off until "
                                      "this is ticked.", parent=None):
        super().__init__(parent)
        self.setObjectName("armBox")
        self.required = required
        layout = QVBoxLayout(self)
        layout.setContentsMargins(14, 10, 14, 10)
        layout.setSpacing(4)
        self.box = QCheckBox(text)
        font = self.box.font()
        font.setBold(True)
        font.setPointSizeF(font.pointSizeF() * 1.15)
        self.box.setFont(font)
        layout.addWidget(self.box)
        self.line = QLabel(required)
        self.line.setWordWrap(True)
        layout.addWidget(self.line)
        self.box.toggled.connect(self._paint)
        self.box.toggled.connect(self.toggled.emit)
        self._note = None
        self._paint()

    def isChecked(self) -> bool:
        return self.box.isChecked()

    def setChecked(self, value: bool):
        self.box.setChecked(value)

    def set_note(self, note):
        self._note = note
        self._paint()

    def _paint(self, *_):
        on = self.box.isChecked()
        edge, fill = ("#3FBF6F", "rgba(63, 191, 111, 0.12)") if on \
            else ("#F5A623", "rgba(245, 166, 35, 0.12)")
        self.setStyleSheet(
            f"QFrame#armBox {{ border: 2px solid {edge}; border-radius: 8px; "
            f"background: {fill}; }}"
            "QFrame#armBox QLabel, QFrame#armBox QCheckBox "
            "{ background: transparent; border: none; }")
        if self._note:
            self.line.setText(f"<b>{html.escape(self._note)}</b>")
        else:
            self.line.setText("Ticked." if on else
                              f"<b>{html.escape(self.required)}</b>")


class ActivityBanner(QFrame):
    """What is running in a prefix, in a coloured band, checked every second
    and a half.

    This replaces a line of small amber text that was worked out once, when a
    dialog opened, and never again. Two things were wrong with it. It was easy
    to read past -- and it was what was stopping the button from working. And
    it went on saying Affinity was running after Affinity had been closed, so
    the only way out was to close the dialog and open it again, which did not
    help either, because what it had counted were processes left behind by
    sessions weeks old (see liveness).

    Three states, each its own colour, so the state reads before the words do:

      running    red. Affinity is open; what this dialog does must wait.
                 Offers to end it, behind a tick -- for one that has hung.
      leftovers  amber. Affinity is closed, but Wine processes from earlier
                 sessions are still there. Offers to end them.
      quiet      nothing shown -- except, straight after one of the others, a
                 green "closed" for a few seconds, so that what was blocking
                 visibly goes away rather than just vanishing.

    `blocking` says what the owner does about leftovers: a backup can be
    taken with them there, a restore over the prefix cannot. The owner listens
    to `changed` and re-checks its own buttons; the banner says why."""

    changed = pyqtSignal(str)

    INTERVAL_MS = 1500
    CLOSED_MS = 6000
    STYLE = {
        liveness.RUNNING: ("#5C1A1E", "#E5484D"),
        liveness.LEFTOVERS: ("#4A3410", "#F5A623"),
        "closed": ("#143D28", "#3FBF6F"),
    }

    def __init__(self, parent, prefix, *, name=None, waiting_for="",
                 leftovers_block=False):
        super().__init__(parent)
        self.setObjectName("activityBanner")
        self.prefix = Path(prefix) if prefix else None
        self.name = name or (self.prefix.name if self.prefix else "")
        self.waiting_for = waiting_for
        self.leftovers_block = leftovers_block
        self.activity = liveness.Activity(str(prefix or ""))
        self._shown = None
        self._gone = None

        layout = QHBoxLayout(self)
        layout.setContentsMargins(14, 10, 14, 10)
        layout.setSpacing(14)
        text = QVBoxLayout()
        text.setSpacing(2)
        self.heading = QLabel("")
        self.heading.setWordWrap(True)
        self.detail = QLabel("")
        self.detail.setWordWrap(True)
        text.addWidget(self.heading)
        text.addWidget(self.detail)
        layout.addLayout(text, 1)
        self.end_button = QPushButton("End them…")
        self.end_button.setToolTip("End the leftover Wine processes in this prefix")
        self.end_button.clicked.connect(self._end)
        layout.addWidget(self.end_button, 0, Qt.AlignmentFlag.AlignVCenter)
        self.hide()

        self._closed_timer = QTimer(self)
        self._closed_timer.setSingleShot(True)
        self._closed_timer.timeout.connect(
            lambda: None if self._gone_away() else self._paint())
        self._timer = QTimer(self)
        self._timer.setInterval(self.INTERVAL_MS)
        self._timer.timeout.connect(self.check)
        self._timer.start()
        # Polling only while its window is open (R49). The dialogs holding a
        # banner are hidden, not deleted, when they close, and each banner
        # went on reading /proc every 1.5 s for the rest of the session.
        top = self.window()
        if top is not self:
            top.installEventFilter(self)
        self.check()

    def eventFilter(self, obj, event):
        if obj is self.window():
            if event.type() == QEvent.Type.Hide:
                self._timer.stop()
                self._closed_timer.stop()
            elif event.type() == QEvent.Type.Show and not self._timer.isActive():
                self._timer.start()
                self.check()
        return False

    # -- what the owner asks -------------------------------------------------

    @property
    def state(self) -> str:
        return self.activity.state

    def blocks(self) -> bool:
        if self.state == liveness.RUNNING:
            return True
        return self.leftovers_block and self.state == liveness.LEFTOVERS

    def set_leftovers_block(self, block: bool):
        if block != self.leftovers_block:
            self.leftovers_block = block
            self._paint()

    def set_prefix(self, prefix, name=None):
        self.prefix = Path(prefix) if prefix else None
        self.name = name or (self.prefix.name if self.prefix else "")
        self._shown = None
        self._closed_timer.stop()
        self.check()

    # -- polling -------------------------------------------------------------

    def check(self):
        # A slot: an exception escaping it makes PyQt abort the whole manager.
        # That happened (2026-10-14, after a settings copy): this ran with its
        # _closed_timer already deleted. Whatever the cause, a banner whose
        # parts are gone stops checking instead of taking the manager with it.
        if self._gone_away():
            return
        try:
            self._check()
        except RuntimeError:
            if not self._gone_away():
                raise

    def _gone_away(self) -> bool:
        if not any(sip.isdeleted(o) for o in (self, self._timer, self._closed_timer)):
            return False
        if not sip.isdeleted(self._timer):
            self._timer.stop()
        return True

    def _check(self):
        try:
            now = (liveness.scan(self.prefix) if self.prefix
                   else liveness.Activity(""))
        except Exception:                       # never kill the event loop
            return
        before, self.activity = self.activity.state, now
        first = self._shown is None
        self._shown = now.state
        if not first and now.state == liveness.QUIET and before != liveness.QUIET:
            self._gone = before
            self._closed_timer.start(self.CLOSED_MS)
        elif now.state != liveness.QUIET:
            self._closed_timer.stop()
        self._paint()
        if first or now.state != before:
            self.changed.emit(now.state)

    def _paint(self):
        state = self.state
        closing = state == liveness.QUIET and self._closed_timer.isActive()
        if state == liveness.QUIET and not closing:
            self.hide()
            return
        if closing:
            heading = (f"Affinity has closed in {self.name}"
                       if self._gone == liveness.RUNNING
                       else f"The leftover processes in {self.name} have gone")
            detail = "Nothing is running there now."
            if self.waiting_for:
                detail += f" You can {self.waiting_for}."
            key = "closed"
        elif state == liveness.RUNNING:
            first = min(self.activity.of(liveness.AFFINITY), key=lambda p: p.started)
            heading = f"Affinity is running in {self.name}"
            detail = (f"pid {first.pid}, started {first.when()}. "
                      + (f"Close it to {self.waiting_for}. " if self.waiting_for else "")
                      + "This notice updates by itself.")
            key = state
        else:
            heading = (f"Leftover Wine processes in {self.name}"
                       + (" — end them to continue" if self.leftovers_block else ""))
            detail = self.activity.summary()
            if not self.leftovers_block:
                detail += " They do not stop this."
            key = state
        background, edge = self.STYLE[key]
        self.setStyleSheet(
            f"QFrame#activityBanner {{ background: {background}; "
            f"border: 2px solid {edge}; border-radius: 8px; }}"
            f"QFrame#activityBanner QLabel {{ background: transparent; "
            f"border: none; color: #FFFFFF; }}")
        self.heading.setText(f"<b style='font-size:14pt'>{heading}</b>")
        self.detail.setText(detail)
        self.end_button.setText("End Affinity…" if state == liveness.RUNNING
                                else "End them…")
        self.end_button.setToolTip(
            "Force Affinity and everything else in this prefix to close -- "
            "for when it has hung. Anything unsaved is lost."
            if state == liveness.RUNNING else
            "End the leftover Wine processes in this prefix")
        self.end_button.setVisible(state in (liveness.RUNNING, liveness.LEFTOVERS))
        self.show()

    # -- ending leftovers ----------------------------------------------------

    def _end(self):
        try:
            self._end_unguarded()
        except Exception as exc:                # a slot must never raise
            QMessageBox.warning(self, "Could not end them", str(exc))

    def _end_unguarded(self):
        activity = liveness.scan(self.prefix)
        if activity.state == liveness.RUNNING:
            self._end_affinity(activity)
            return
        if activity.state != liveness.LEFTOVERS:
            self.check()
            return
        lines = [f"  {p.name}  (pid {p.pid}, since {p.when()})"
                 for p in activity.leftovers]
        message = (
            f"{activity.summary()}\n\n" + "\n".join(lines) + "\n\n"
            "These are ended -- asked first, forced if they do not go. Only "
            f"processes whose Wine prefix is {self.prefix} are touched. "
            "Affinity is checked for again at the moment of ending, and if it "
            "has been started meanwhile nothing is ended.")
        box = QMessageBox(QMessageBox.Icon.Question, "End leftover processes",
                          message, QMessageBox.StandardButton.Cancel, self)
        go = box.addButton("End them", QMessageBox.ButtonRole.AcceptRole)
        box.setDefaultButton(QMessageBox.StandardButton.Cancel)
        box.exec()
        if box.clickedButton() is not go:
            return
        QApplication.setOverrideCursor(Qt.CursorShape.WaitCursor)
        try:
            notes = liveness.end_leftovers(self.prefix)
        except liveness.StillRunning as exc:
            notes = [f"Nothing was ended: {exc}"]
        finally:
            QApplication.restoreOverrideCursor()
        self.check()
        problems = [n for n in notes if not n.startswith("ended ")]
        if problems:
            QMessageBox.warning(self, "Leftover processes", "\n".join(notes))

    def _end_affinity(self, activity):
        """For an Affinity that has hung, or will not close.

        Behind a tick, like every other destructive action here: this loses
        whatever is open and unsaved. And bound to what was confirmed -- if by
        the time of ending a different Affinity is running (closed and started
        again while the dialog was up), nothing is touched, since that one is
        not the one the user agreed to end."""
        confirmed = activity.running_pids
        first = min(activity.of(liveness.AFFINITY), key=lambda p: p.started)
        lines = [f"  {p.name}  (pid {p.pid}, since {p.when()})"
                 for p in activity.procs]
        message = (
            f"Affinity is running in {self.name} (pid {first.pid}, started "
            f"{first.when()}).\n\n"
            "Ending it closes it at once, without asking to save. Anything "
            "unsaved in it is lost. Use this when it has hung or will not "
            "close -- otherwise close it from its own window.\n\n"
            "Everything in this prefix is ended:\n" + "\n".join(lines) + "\n\n"
            "Asked first, forced after a few seconds if it does not go. "
            f"Only processes whose Wine prefix is {self.prefix} are touched.")
        if not ConfirmDialog.ask(
                self, "End Affinity", message,
                tick="Yes, end Affinity — anything unsaved is lost",
                confirm="End Affinity"):
            return
        now = liveness.scan(self.prefix)
        if now.running_pids != confirmed:
            self.check()
            QMessageBox.information(
                self, "Nothing was ended",
                "What is running in this prefix changed while you were "
                "deciding, so nothing was ended.\n\n" + now.summary())
            return
        QApplication.setOverrideCursor(Qt.CursorShape.WaitCursor)
        try:
            notes = liveness.end_leftovers(self.prefix, include_affinity=True,
                                           grace=5.0)
        finally:
            QApplication.restoreOverrideCursor()
        self.check()
        problems = [n for n in notes if not n.startswith("ended ")]
        if problems:
            QMessageBox.warning(self, "End Affinity", "\n".join(notes))


class BuildChoiceDialog(SizedDialog):
    FIT_MIN_WIDTH = 720

    """Which Wine builds to carry into the clone.

    This used to be a yes/no -- "copy only the one it uses?" -- and it was
    wrong twice over. A stopped prefix cannot say which Wine it uses; the
    question was answered from the ElementalWarriorWine symlink, which has been
    observed naming 11.12 while the prefix ran 11.16, so the clone kept the
    wrong Wine. And the user could not see which one the answer meant.

    So: every build, its size, and why it might matter, ticked or not according
    to the same evidence but visible and overridable."""

    def __init__(self, parent, name, builds):
        super().__init__(parent)
        self.setWindowTitle(f"Wine builds to copy from {name}")
        self.setModal(True)
        ui.apply(self)
        self.builds = builds
        self.boxes = []

        layout = QVBoxLayout(self)
        blurb = QLabel(
            "Which Wine builds should the copy get? A prefix only needs the one "
            "it runs, and each is roughly 800 MB.\n\n"
            "If nothing is running, the only evidence is the ElementalWarriorWine "
            "symlink, and that symlink can be stale -- so check this against what "
            "you know you launch."
        )
        blurb.setWordWrap(True)
        blurb.setObjectName("descriptionLabel")
        layout.addWidget(blurb)

        listing = QWidget()
        inner = QVBoxLayout(listing)
        inner.setContentsMargins(0, 0, 0, 0)
        for b in builds:
            box = QCheckBox(f"{b['name']}   {probe.human_size(b['size'])}   --  {b['note']}")
            box.setChecked(b["suggested"])
            inner.addWidget(box)
            self.boxes.append(box)
        inner.addStretch(1)
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QFrame.Shape.NoFrame)
        scroll.setWidget(listing)
        scroll.setMinimumHeight(180)
        layout.addWidget(scroll)

        row = QHBoxLayout()
        all_button = QPushButton("Select all")
        none_button = QPushButton("Select none")
        all_button.clicked.connect(lambda: [b.setChecked(True) for b in self.boxes])
        none_button.clicked.connect(lambda: [b.setChecked(False) for b in self.boxes])
        row.addWidget(all_button)
        row.addWidget(none_button)
        row.addStretch(1)
        layout.addLayout(row)

        self.total = QLabel()
        self.total.setObjectName("descriptionLabel")
        layout.addWidget(self.total)
        for box in self.boxes:
            box.toggled.connect(self._retotal)
        self._retotal()

        buttons = QDialogButtonBox(
            QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel
        )
        buttons.button(QDialogButtonBox.StandardButton.Ok).setText("Copy with these")
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        layout.addWidget(buttons)

    def _retotal(self):
        keep = sum(b["size"] for b, box in zip(self.builds, self.boxes) if box.isChecked())
        n = sum(1 for box in self.boxes if box.isChecked())
        warn = "" if n else "   -- a prefix with no Wine cannot be launched from here"
        self.total.setText(
            f"{n} of {len(self.builds)} builds, {probe.human_size(keep)} of Wine{warn}")

    def chosen(self):
        return [b["name"] for b, box in zip(self.builds, self.boxes) if box.isChecked()]


class FirstRunDialog(SizedDialog):
    """The first time this is opened, when something is already installed.

    The whole dialog exists to not do anything by itself. Somebody has a prefix
    they have been using for a year; the manager has just noticed it. Taking it
    over, or moving it, without being told to would be exactly the behaviour
    this application is meant to be the opposite of.

    So the two things it can do are offered separately, each with the
    explanation built by coldstart from the same facts the action uses, and
    neither is preselected."""

    FIT_MIN_WIDTH = 640

    IN_PLACE = "in-place"
    MOVE = "move"
    SKIP = "skip"

    def __init__(self, parent, situation):
        super().__init__(parent)
        self.setWindowTitle("Affinity is already installed here")
        self.setModal(True)
        ui.apply(self)
        self.situation = situation
        self.install = situation.installs[0]
        self.choice = self.SKIP
        self._sizes = {}

        layout = QVBoxLayout(self)
        several = len(situation.installs) > 1
        blurb = QLabel(
            ("These are Affinity installs this manager did not create."
             if several else
             f"<b>{Path(self.install['path'])}</b> is an Affinity install this "
             "manager did not create.")
            + "<br><br>Nothing has been changed. Choose what should happen"
              + (" to the one you pick" if several else " to it")
              + "; you can also do nothing now and decide later."
              + ("<br>The rest stay where they are and are offered again under "
                 "<i>Find prefixes</i>." if several else ""))
        blurb.setWordWrap(True)
        layout.addWidget(blurb)

        form = QFormLayout()
        # One dialog, one decision -- but say so by letting the user choose
        # WHICH, rather than silently acting on whichever was modified most
        # recently. Saying "3 installations found" and then only ever being
        # able to act on installs[0] was the previous behaviour.
        self.picker = None
        if several:
            self.picker = QComboBox()
            for item in situation.installs:
                self.picker.addItem(item["path"], item)
            self.picker.currentIndexChanged.connect(self._install_changed)
            form.addRow("Which one", self.picker)

        self.name_edit = QLineEdit(
            self.install.get("suggested_name") or "Affinity")
        form.addRow("Call it", self.name_edit)
        layout.addLayout(form)

        self.in_place_text = self._section("Manage it where it is")
        self.move_text = self._section(f"Move it into {situation.base}")
        # Debounced. _retell measures the prefix, and connecting it straight to
        # textChanged ran a several-gigabyte du on every keystroke.
        self._retell_timer = QTimer(self)
        self._retell_timer.setSingleShot(True)
        self._retell_timer.setInterval(350)
        self._retell_timer.timeout.connect(self._retell)
        self.name_edit.textChanged.connect(self._retell_timer.start)
        self._retell()

        row = QHBoxLayout()
        later = QPushButton("Decide later")
        later.setToolTip("Leave the install as it is and ask again next time.")
        later.clicked.connect(self.reject)
        row.addWidget(later)
        row.addStretch(1)
        in_place = QPushButton("Manage in place")
        in_place.setToolTip("Manage the install where it is now. Nothing is moved.")
        in_place.clicked.connect(lambda: self._choose(self.IN_PLACE))
        row.addWidget(in_place)
        move = QPushButton("Move, then manage")
        move.setToolTip("Move the install into the base directory, then manage it there.")
        move.clicked.connect(lambda: self._choose(self.MOVE))
        row.addWidget(move)
        layout.addLayout(row)
        self.move_button = move
        self._move_allowed()

    def _move_allowed(self):
        """An AppImage's install runs only where the AppImage looks for it:
        it is managed in place (R35)."""
        from affinity_manager import appimage
        stays = appimage.is_install(Path(self.install["path"]))
        self.move_button.setEnabled(not stays)
        if stays:
            self.move_button.setToolTip("An AppImage's install runs only where the AppImage "
                                        "looks for it, so it is managed in place.")

    def _section(self, title):
        self.layout().addSpacing(10)
        heading = QLabel(f"<b>{title}</b>")
        self.layout().addWidget(heading)
        body = QLabel("")
        body.setWordWrap(True)
        body.setObjectName("descriptionLabel")
        self.layout().addWidget(body)
        return body

    def _install_changed(self):
        chosen = self.picker.currentData()
        if chosen is None:
            return
        self.install = chosen
        self.name_edit.setText(chosen.get("suggested_name") or "Affinity")
        self._retell()
        if hasattr(self, "move_button"):
            self._move_allowed()

    def _size_of(self, install):
        """Measured once per install, not once per keystroke."""
        path = install["path"]
        if path not in self._sizes:
            self._sizes[path] = probe.disk_usage(Path(path))
        return self._sizes[path]

    def _retell(self):
        name = self.name_edit.text().strip() or "Affinity"
        self.in_place_text.setText(
            " ".join(coldstart.explain_in_place(self.install)))
        self.move_text.setText(
            " ".join(coldstart.explain_move(self.install, name,
                                            base=self.situation.base,
                                            size=self._size_of(self.install))))

    def _choose(self, choice):
        try:
            registry.validate_name(self.name_edit.text().strip())
        except registry.InvalidName as exc:
            QMessageBox.warning(self, "That name will not do", str(exc))
            return
        self.choice = choice
        self.accept()

    def chosen_name(self):
        return self.name_edit.text().strip()


def _settings_source_dirs(reg):
    """Where settings can be copied from: every managed prefix, and the
    default ~/.AffinityLinux when the manager does not list it -- the prefix an
    AppImage or a plain AffinityOnLinux install leaves, which is exactly what
    somebody moving to the manager wants their settings from."""
    dirs = [e["path"] for e in reg.entries]
    default = Path.home() / ".AffinityLinux"
    if default.is_dir() and reg.by_path(default) is None:
        dirs.append(str(default))
    return dirs


def default_settings_source(reg, offered) -> tuple[int, str]:
    """Which of the offered settings (prefsseed.sources, never empty) a new
    prefix copies unless told otherwise, and why: the Default prefix's, or
    with no Default, those of the prefix Affinity ran in most recently."""
    def same(a, b) -> bool:
        try:
            return Path(a).expanduser().resolve() == Path(b).expanduser().resolve()
        except OSError:
            return False

    entry = reg.by_name(defaultentry.current() or "")
    if entry is not None:
        for i, found in enumerate(offered):
            if same(found.prefix, entry["path"]):
                return i, "the Default"
    used = [(probe.last_used(found.prefix) or 0, found.modified, -i)
            for i, found in enumerate(offered)]
    return -max(used)[2], "used most recently"


class CarrySettingsDialog(SizedDialog):
    """Bring preferences, recent files and drive letters across from another prefix.

    Run after an install, before Affinity's first launch in the destination. After,
    because drive letters cannot exist until Wine has initialised the prefix --
    see prefsseed.is_initialised. Before first launch, because that is when the
    destination still holds only stock settings.

    Three things are shown, because each has been got wrong before:
      - what is copied, and what is deliberately left behind by name -- the
        source folder holds 200 MB of crash-recovery autosaves and a WebView2
        profile that are not settings;
      - the drive letters, each with how many recent files depend on it, since
        a recent file on W: is a dead link in a prefix without a W:;
      - whether the source is running, because Affinity rewrites
        preferences.dat and RecentFiles.xml as it goes."""

    FIT_MIN_WIDTH = 700

    def __init__(self, parent, dest_prefix, destination, sources, preselect=None):
        super().__init__(parent)
        self.setWindowTitle("Copy settings from another prefix")
        self.setModal(True)
        ui.apply(self)
        self.dest_prefix = Path(dest_prefix)
        self.destination = Path(destination)
        self.sources = list(sources)
        self.manual = None
        self.letter_boxes = []

        layout = QVBoxLayout(self)
        populated = bool(prefsseed.settings_in(self.dest_prefix))
        opening = ("This prefix already has Affinity settings in it; they will "
                   "be renamed aside, not deleted."
                   if populated else
                   "This prefix has no Affinity settings yet.")
        blurb = QLabel(
            opening + (
                " Your preferences, workspaces, shortcuts, recent files and "
                "drive letters can be brought across from another prefix."
                if self.sources else
                " No other managed prefix has any to copy, but a backup or a "
                "prefix on another disk works just as well."))
        blurb.setWordWrap(True)
        layout.addWidget(blurb)

        self.picker = QComboBox()
        for found in self.sources:
            self.picker.addItem(
                "%s — %s, %d files, %s" % (
                    found.prefix.name, found.version, found.files,
                    time.strftime("%Y-%m-%d", time.localtime(found.modified))),
                found)
        self.picker.addItem("Somewhere else…", None)
        for i, found in enumerate(self.sources):
            if preselect is not None and found.prefix == Path(preselect):
                self.picker.setCurrentIndex(i)
                break
        self.picker.currentIndexChanged.connect(self._picked)
        form = QFormLayout()
        form.addRow("Copy from", self.picker)
        layout.addLayout(form)

        self.chosen_label = QLabel("")
        self.chosen_label.setWordWrap(True)
        self.chosen_label.setObjectName("descriptionLabel")
        layout.addWidget(self.chosen_label)

        # Two banners, both live. Affinity running in the SOURCE is only a
        # caution: reading it is harmless, it just may not be the last word.
        # Running in the DESTINATION stops the copy, since it would write its
        # own settings over these when it exits.
        self.source_banner = ActivityBanner(
            self, None, waiting_for="copy exactly what it saves on exit -- "
            "copying now takes its settings as they are this second")
        layout.addWidget(self.source_banner)
        self.dest_banner = ActivityBanner(
            self, self.dest_prefix, waiting_for="copy settings into it")
        layout.addWidget(self.dest_banner)

        layout.addSpacing(6)
        layout.addWidget(QLabel("<b>Drive letters</b>"))
        self.letters_note = QLabel("")
        self.letters_note.setWordWrap(True)
        self.letters_note.setObjectName("descriptionLabel")
        layout.addWidget(self.letters_note)
        self.letters_holder = QWidget()
        self.letters_layout = QVBoxLayout(self.letters_holder)
        self.letters_layout.setContentsMargins(12, 0, 0, 0)
        layout.addWidget(self.letters_holder)

        layout.addSpacing(6)
        layout.addWidget(QLabel("<b>Canva sign-in</b>"))
        self.sign_in = QCheckBox("Copy the Canva sign-in, so Affinity starts signed in")
        self.sign_in.setToolTip(
            "Affinity keeps the sign-in outside its settings: in Wine's credential "
            "store, its account record and its Machine ID, which the record is tied "
            "to. All three are copied for this prefix; what it had is set aside, "
            "not deleted.")
        layout.addWidget(self.sign_in)
        self.sign_in_note = QLabel("")
        self.sign_in_note.setWordWrap(True)
        self.sign_in_note.setObjectName("descriptionLabel")
        layout.addWidget(self.sign_in_note)

        self.replace = QCheckBox(
            "Replace what is in this prefix (what is there is renamed aside "
            "first, not deleted)")
        self.replace.setChecked(True)
        layout.addWidget(self.replace)

        buttons = QDialogButtonBox(
            QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel)
        buttons.button(QDialogButtonBox.StandardButton.Ok).setText("Copy")
        buttons.accepted.connect(self._confirm)
        buttons.rejected.connect(self.reject)
        self.ok_button = buttons.button(QDialogButtonBox.StandardButton.Ok)
        layout.addWidget(buttons)
        self.dest_banner.changed.connect(
            lambda *_: self.ok_button.setEnabled(not self.dest_banner.blocks()))
        self.ok_button.setEnabled(not self.dest_banner.blocks())
        self._picked()

    # -- the source ----------------------------------------------------------

    def _picked(self):
        source = self.picker.currentData()
        self.manual = None
        if source is None:
            self.chosen_label.setText(
                "Choose a prefix, or the Settings folder inside one. A backup "
                "or a copy on another disk works just as well.")
            self.source_banner.set_prefix(None)
            self._letters_for(None)
            self._sign_in_for(None)
            return
        self._describe(source)

    def _describe(self, source):
        plan = prefsseed.plan(source, self.destination)
        left = []
        for entry, kind, label in (
                [(e, k, e.name) for e, k in source.left_behind]
                + [(e, k, "Common/" + e.name) for e, k in source.common_left_behind]):
            if kind == prefsseed.VOLATILE:
                files, size, _ = prefsseed._measure(entry) if entry.is_dir() \
                    else (1, entry.stat().st_size, 0)
                left.append("%s (%s)" % (label, probe.human_size(size))
                            if size > 1024 * 1024 else label)
            else:
                left.append(label + "?")
        self.chosen_label.setText(
            "%s\n%d setting file(s): %d new, %d replacing what is there.\n"
            "Also copied: %s.\nNot copied: %s.%s"
            % (source.path, len(plan.added) + len(plan.replaced),
               len(plan.added), len(plan.replaced),
               ", ".join(plan.extras) or "nothing else",
               ", ".join(left) or "nothing",
               "\n(Names ending in ? are not recognised as settings, so they "
               "are left where they are rather than guessed at.)"
               if any(n.endswith("?") for n in left) else ""))

        home = prefsseed.prefix_of(source.path)
        self.source_banner.set_prefix(home, name=f"{home.name} (the source)"
                                      if home else None)
        self._letters_for(source)
        self._sign_in_for(home)

    # -- the Canva sign-in -----------------------------------------------------

    def _sign_in_for(self, home):
        """Offered when the source prefix is signed in. A Settings folder
        outside a prefix (a backup, say) has no credential store to copy."""
        self.sign_in_source = None
        entries = signincopy.signed_in(home) if home else 0
        ready = prefsseed.is_initialised(self.dest_prefix)
        if home is None:
            note = "This source is not inside a prefix, so it has no sign-in to copy."
        elif not entries:
            note = f"{home.name} is not signed in to Canva."
        elif not ready:
            note = ("This prefix has not been set up by Wine yet. Install into it "
                    "first, then copy again.")
        else:
            note = ""
            self.sign_in_source = home
        self.sign_in.setEnabled(self.sign_in_source is not None)
        self.sign_in.setChecked(self.sign_in_source is not None)
        self.sign_in_note.setText(note)
        self.sign_in_note.setVisible(bool(note))

    def chosen_sign_in(self):
        """The prefix to copy the sign-in from, or None."""
        return self.sign_in_source if self.sign_in.isChecked() else None

    # -- drive letters -------------------------------------------------------

    def _letters_for(self, source):
        for box in self.letter_boxes:
            box.setParent(None)
            box.deleteLater()
        self.letter_boxes = []

        home = prefsseed.prefix_of(source.path) if source else None
        letters = prefsseed.drive_letters(home) if home else []
        ready = prefsseed.is_initialised(self.dest_prefix)

        if source is None:
            self.letters_note.setText("")
            return
        if not letters:
            self.letters_note.setText(
                "The source has no drive letters beyond C: and Z:."
                if home else
                "This source is not inside a prefix, so it has no drive "
                "letters to bring.")
            return
        if not ready:
            self.letters_note.setText(
                "This prefix has not been set up by Wine yet, so drive letters "
                "cannot be added: Wine only creates C: when it creates the "
                "drive list itself. Install into it first, then copy again.")
        else:
            self.letters_note.setText(
                "Recent files and paths inside documents are Windows paths, so "
                "these decide whether they still resolve. Existing letters in "
                "this prefix are never changed.")

        used = source.recents_by_drive()
        existing = {d.letter: d.target for d in prefsseed.drive_letters(self.dest_prefix)} \
            if ready else {}
        for d in letters:
            notes = []
            if used.get(d.label[0]):
                notes.append("%d recent file(s)" % used[d.label[0]])
            if not d.available:
                notes.append("not mounted now")
            clash = existing.get(d.letter)
            if clash == d.target:
                notes.append("already set here")
            elif clash:
                notes.append("already %s here; left alone" % clash)
            box = QCheckBox("%s → %s%s" % (d.label, d.target,
                            (" (" + ", ".join(notes) + ")") if notes else ""))
            box.setChecked(ready and clash is None)
            box.setEnabled(ready and clash is None)
            box.setProperty("letter", d)
            self.letters_layout.addWidget(box)
            self.letter_boxes.append(box)

    def chosen_letters(self):
        return [b.property("letter") for b in self.letter_boxes
                if b.isEnabled() and b.isChecked()]

    # -- the answer ------------------------------------------------------------

    def _confirm(self):
        if self.dest_banner.blocks():
            return
        # chosen_source, not the picker: after "Somewhere else…" the picker
        # still says that, and asking it again re-opened the folder chooser
        # on every press of Copy.
        source = self.chosen_source()
        if source is None:
            chosen = QFileDialog.getExistingDirectory(
                self, "Prefix or Settings folder to copy from",
                uistate.start_dir("copy-settings-from", Path.home()))
            if not chosen:
                return
            uistate.remember_dir("copy-settings-from", chosen)
            source = prefsseed.resolve_source(chosen)
            if source is None:
                QMessageBox.warning(
                    self, "Nothing to copy",
                    f"No Affinity settings were found in {chosen}.\n\n"
                    "Choose a prefix, or the Settings folder inside one.")
                return
            if prefsseed.is_within(source.path, self.dest_prefix):
                # The prefix being copied into: Replace would set its Settings
                # aside and then copy from the folder it had just moved (R47).
                QMessageBox.warning(
                    self, "That is this prefix",
                    f"{chosen} is in {self.dest_prefix}, the prefix the settings are "
                    "being copied into. Choose another prefix, a backup, or the "
                    "Settings folder inside one.")
                return
            self.manual = source
            self._describe(source)
            return              # show what it found before copying it
        self.accept()

    def chosen_source(self):
        return self.manual or self.picker.currentData()

    def mode(self):
        return prefsseed.REPLACE if self.replace.isChecked() else prefsseed.FILL

class RemovalDialog(SizedDialog):
    """Everything removing one or more prefixes would take with them, as a list.

    The confirmation is the list. A yes/no on a summary is where "and 4 other
    items" hides the one you would have objected to -- and the things most
    easily forgotten here are the ones that bite later: a menu entry that
    launches nothing, and a document association that silently stops working
    because the prefix holding it has gone.

    Several prefixes at once, each its own group: ticking or unticking the
    group's row takes all of its items with it, and each item can still be
    chosen on its own. A file two prefixes both claim is listed once, under
    the first, so it is not removed twice and reported failed the second time.

    Two rows are not like the others. Settings snapshots are listed unticked,
    because losing the backups of a thing along with the thing is the wrong
    default. And anything without our marker is not offered at all -- it is
    named at the bottom as left alone, so the dialog can say what it will not
    do as well as what it will.
    """

    FIT_MIN_WIDTH = 900
    COLUMNS = ["What", "Where", "Size"]

    # Removing these actually frees the space. The rest are moved aside by
    # hoststate.delete, which keeps a copy, so counting them in a figure
    # labelled "freed" would be a promise the button does not keep.
    FREES_SPACE = ("prefix", "log", "settings-backup")

    def __init__(self, parent, plans):
        super().__init__(parent)
        self.plans = list(plans) if isinstance(plans, (list, tuple)) else [plans]
        names = [p.name for p in self.plans]
        self.setWindowTitle(f"Remove {names[0]}" if len(names) == 1
                            else f"Remove {len(names)} prefixes")
        self.setModal(True)
        ui.apply(self)
        self.groups = []            # (plan, group row, [item rows])

        layout = QVBoxLayout(self)
        who = (f"<b>{names[0]}</b> put" if len(names) == 1
               else f"These <b>{len(names)} prefixes</b> put")
        blurb = QLabel(
            f"{who} all of this on this machine. Choose what goes.<br><br>"
            "Prefixes, their logs and any snapshots are deleted outright. The "
            "small host-side files — menu entries, document type definitions, "
            "icons — are moved aside rather than deleted, so those are "
            "recoverable; the rest is not.")
        blurb.setWordWrap(True)
        layout.addWidget(blurb)

        self.tree = QTreeWidget()
        self.tree.setColumnCount(len(self.COLUMNS))
        self.tree.setHeaderLabels(self.COLUMNS)
        self.tree.setRootIsDecorated(len(self.plans) > 1)
        self.tree.setMinimumHeight(300)
        # What and Size sized to what they hold, Where takes the rest -- with
        # fixed widths the Size column, the one people check, ran off the edge.
        header = self.tree.header()
        header.setStretchLastSection(False)
        header.setSectionResizeMode(0, QHeaderView.ResizeMode.ResizeToContents)
        header.setSectionResizeMode(1, QHeaderView.ResizeMode.Stretch)
        header.setSectionResizeMode(2, QHeaderView.ResizeMode.ResizeToContents)
        seen = set()
        for plan in self.plans:
            if len(self.plans) > 1:
                group = QTreeWidgetItem([plan.name, str(plan.path), ""])
                font = group.font(0)
                font.setBold(True)
                group.setFont(0, font)
                group.setFlags(group.flags() | Qt.ItemFlag.ItemIsUserCheckable
                               | Qt.ItemFlag.ItemIsAutoTristate)
                self.tree.addTopLevelItem(group)
            else:
                group = None
            rows = []
            for item in plan.items:
                # Only a file or a handler can be claimed twice. An item with
                # neither -- the row in prefixes.json -- is this prefix's own:
                # keyed by its label it matched the first prefix's, and the
                # second prefix stayed listed after its folder was deleted.
                if item.path is None and not item.value:
                    key = (item.kind, plan.name, item.label)
                else:
                    key = (item.kind, str(item.path) if item.path else "", item.value)
                if key in seen:
                    continue
                seen.add(key)
                row = QTreeWidgetItem([
                    item.label, item.detail,
                    probe.human_size(item.size) if item.size else ""])
                row.setFlags(row.flags() | Qt.ItemFlag.ItemIsUserCheckable)
                row.setCheckState(0, Qt.CheckState.Checked if item.default
                                  else Qt.CheckState.Unchecked)
                row.setData(0, Qt.ItemDataRole.UserRole, item)
                if group is not None:
                    group.addChild(row)
                else:
                    self.tree.addTopLevelItem(row)
                rows.append(row)
            if group is not None:
                total = sum(i.size for i in plan.items)
                group.setText(2, probe.human_size(total) if total else "")
                group.setExpanded(len(self.plans) <= 3)
            self.groups.append((plan, group, rows))
        layout.addWidget(self.tree, 1)

        left_alone = [a for p in self.plans for a in p.left_alone]
        if left_alone:
            left = QLabel(
                "<b>Left alone, not ours:</b> "
                + ", ".join(str(a.path.name if a.path else a.detail)
                            for a in left_alone[:8]))
            left.setWordWrap(True)
            left.setObjectName("descriptionLabel")
            layout.addWidget(left)

        # Checked live, one per prefix: the plans were made when the dialog
        # opened, and closing Affinity with it open has to be noticed without
        # reopening it. A quiet prefix's banner takes no room.
        self.banners = {}
        for plan in self.plans:
            banner = ActivityBanner(self, plan.path if plan.path.exists() else None,
                                    name=plan.name, waiting_for="remove it")
            banner.changed.connect(lambda *_: self._retotal())
            layout.addWidget(banner)
            self.banners[plan.name] = banner

        self.arm = ArmBox("Yes, permanently remove the ticked items",
                          "Required — Remove stays off until this is ticked.")
        layout.addWidget(self.arm)

        self.buttons = QDialogButtonBox(
            QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel)
        self.ok = self.buttons.button(QDialogButtonBox.StandardButton.Ok)
        self.ok.setText("Remove")
        self.ok.setProperty("class", "danger")
        self.buttons.accepted.connect(self.accept)
        self.buttons.rejected.connect(self.reject)
        self.buttons.button(QDialogButtonBox.StandardButton.Cancel).setDefault(True)
        layout.addWidget(self.buttons)

        self.arm.toggled.connect(lambda *_: self._retotal())
        self.tree.itemChanged.connect(lambda *_: self._retotal())
        self._retotal()

    # kept for the single-prefix callers and tests that read it
    @property
    def plan(self):
        return self.plans[0]

    def _retotal(self):
        chosen = self.chosen_by_plan()
        items = [i for _, its in chosen for i in its]
        blocked = []
        for plan, its in chosen:
            banner = self.banners.get(plan.name)
            if banner is None:
                continue
            # Leftovers stop only the deletion of the prefix itself -- they
            # have files in it open. The menu entry and the rest can go.
            banner.set_leftovers_block(any(i.kind == "prefix" for i in its))
            if its and banner.blocks():
                blocked.append(plan.name)
        freed = sum(i.size for i in items if i.kind in self.FREES_SPACE)
        label = f"Remove {len(items)} item(s)"
        if len(chosen) > 1:
            label += f" from {len(chosen)} prefixes"
        if freed:
            label += f"  (frees {probe.human_size(freed)})"
        self.ok.setText(label if items else "Remove")
        self.ok.setEnabled(bool(items) and self.arm.isChecked() and not blocked)
        if blocked:
            self.arm.set_note(f"Not while something runs in {', '.join(blocked)} "
                              "— see above.")
        elif not items:
            self.arm.set_note("Nothing is ticked in the list.")
        else:
            self.arm.set_note(None)

    def chosen_by_plan(self):
        """[(plan, [items])] for every prefix with anything ticked."""
        out = []
        for plan, _, rows in self.groups:
            its = [r.data(0, Qt.ItemDataRole.UserRole) for r in rows
                   if r.checkState(0) == Qt.CheckState.Checked]
            if its:
                out.append((plan, its))
        return out

    def chosen(self):
        return [i for _, its in self.chosen_by_plan() for i in its]


class SnapshotsDialog(SizedDialog):
    """Settings snapshots for one prefix: take, restore, delete.

    A snapshot is the prefix's configuration and not the prefix -- tens of
    kilobytes against several gigabytes -- which is what makes it something to
    take before every risky change rather than once a year.

    Restoring across prefixes is allowed and is the point: it is how the live
    prefix's settings get into a test one. So the confirmation names both sides
    and says when they differ, because restoring into the wrong prefix is the
    expensive mistake."""

    FIT_MIN_WIDTH = 760
    COLUMNS = ["Taken", "Label", "From", "Files", "Size"]

    def __init__(self, parent, entry):
        super().__init__(parent)
        self.entry = entry
        self.name = entry["name"]
        self.path = Path(entry["path"])
        self.setWindowTitle(f"Settings snapshots — {self.name}")
        self.setModal(True)
        ui.apply(self)

        layout = QVBoxLayout(self)
        layout.addWidget(kinds_legend("snapshot", KEEPING_KINDS))
        layout.addSpacing(6)
        blurb = QLabel(
            "Kept under a dated name, as a directory, so you can read one "
            "without restoring it. A snapshot cannot undo an install -- it "
            "holds no Wine, no Affinity and no desktop files. That is what a "
            "backup is for.")
        blurb.setWordWrap(True)
        blurb.setObjectName("descriptionLabel")
        layout.addWidget(blurb)

        self.tree = QTreeWidget()
        self.tree.setColumnCount(len(self.COLUMNS))
        self.tree.setHeaderLabels(self.COLUMNS)
        self.tree.setRootIsDecorated(False)
        self.tree.itemSelectionChanged.connect(self._selection_changed)
        layout.addWidget(self.tree, 1)

        self.detail = QLabel("")
        self.detail.setWordWrap(True)
        self.detail.setObjectName("descriptionLabel")
        layout.addWidget(self.detail)

        row = QHBoxLayout()
        take = QPushButton("Take a snapshot…")
        take.setToolTip(
            "Save this prefix's preferences, shortcuts and recent files as they are now.")
        take.clicked.connect(self._take)
        row.addWidget(take)
        row.addStretch(1)
        self.restore_button = QPushButton("Restore…")
        self.restore_button.setToolTip(
            "Put the selected snapshot's settings back, into this prefix or another.")
        self.restore_button.clicked.connect(self._restore)
        self.delete_button = QPushButton("Delete")
        self.delete_button.setToolTip("Delete the selected snapshot. The prefix is not touched.")
        self.delete_button.clicked.connect(self._delete)
        close = QPushButton("Close")
        close.clicked.connect(self.reject)
        for b in (self.restore_button, self.delete_button, close):
            row.addWidget(b)
        layout.addLayout(row)

        self._reload()

    # -- the list ------------------------------------------------------------

    def _reload(self):
        self.tree.clear()
        for snap in snapshots.listing(self.name, self.path):
            item = QTreeWidgetItem([
                snap.when,
                snap.label or "—",
                snap.prefix,
                str(snap.files),
                probe.human_size(snap.bytes),
            ])
            item.setData(0, Qt.ItemDataRole.UserRole, snap)
            self.tree.addTopLevelItem(item)
        for i in range(len(self.COLUMNS)):
            self.tree.resizeColumnToContents(i)
        self._selection_changed()

    def selected(self):
        rows = self.tree.selectedItems()
        return rows[0].data(0, Qt.ItemDataRole.UserRole) if rows else None

    def _selection_changed(self):
        snap = self.selected()
        self.restore_button.setEnabled(snap is not None)
        self.delete_button.setEnabled(snap is not None)
        if snap is None:
            self.detail.setText(
                "Nothing here yet." if not self.tree.topLevelItemCount()
                else "Choose one to restore or delete it.")
            return
        self.detail.setText(f"{snap.path}\n" + " ".join(snap.notes))

    # -- taking --------------------------------------------------------------

    def _take(self):
        label, ok = QInputDialog.getText(
            self, "Label this snapshot",
            "An optional name, so you can tell it apart later\n"
            "(\"before 3.3\", \"known good\"):")
        if not ok:
            return
        try:
            snap = snapshots.take(self.name, self.path, label)
        except (snapshots.NoSettings, snapshots.NotASnapshot, OSError) as exc:
            QMessageBox.warning(self, "Could not take a snapshot", str(exc))
            return
        self._reload()
        self.detail.setText(f"Took {snap.name} — {snap.files} file(s), "
                            f"{probe.human_size(snap.bytes)}.")

    # -- restoring -----------------------------------------------------------

    def _restore(self):
        snap = self.selected()
        if snap is None:
            return
        try:
            plan = snapshots.plan_restore(snap, self.name, self.path)
        except OSError as exc:
            QMessageBox.warning(self, "Cannot restore", str(exc))
            return

        box = QMessageBox(self)
        box.setWindowTitle("Restore these settings")
        box.setText("\n\n".join(plan.describe()))
        box.setInformativeText(
            "The settings currently in this prefix are snapshotted first, and "
            "the ones they replace are kept beside them with the date in the "
            "name. Nothing is deleted.")
        box.setStandardButtons(QMessageBox.StandardButton.Ok
                               | QMessageBox.StandardButton.Cancel)
        box.setDefaultButton(QMessageBox.StandardButton.Cancel)
        if box.exec() != QMessageBox.StandardButton.Ok:
            return
        try:
            notes = snapshots.restore(plan)
        except (maintenance.Busy, OSError) as exc:
            QMessageBox.warning(self, "Could not restore", str(exc))
            return
        prefixlog.write(self.name, "Restored settings from " + str(snap))
        self._reload()
        QMessageBox.information(self, "Restored", "\n".join(notes))

    # -- deleting ------------------------------------------------------------

    def _delete(self):
        snap = self.selected()
        if snap is None:
            return
        if QMessageBox.question(
            self, "Delete this snapshot",
            f"Permanently delete {snap.name}?\n\n{snap.path}\n\n"
            "There is no undo, and a snapshot is the only copy of the "
            "preferences it holds.",
            QMessageBox.StandardButton.Ok | QMessageBox.StandardButton.Cancel,
            QMessageBox.StandardButton.Cancel,
        ) != QMessageBox.StandardButton.Ok:
            return
        try:
            snapshots.remove(snap)
        except (snapshots.NotASnapshot, OSError) as exc:
            QMessageBox.warning(self, "Could not delete it", str(exc))
            return
        self._reload()


class SizeSortItem(QTreeWidgetItem):
    """A row whose Size column sorts by bytes, not by the string.

    "9.9M" sorts after "787.2M" alphabetically, which makes a size column that
    cannot do the one thing it is for."""

    SIZE_COLUMN = 1

    def __lt__(self, other):
        column = self.treeWidget().sortColumn() if self.treeWidget() else 0
        if column == self.SIZE_COLUMN:
            return (self.data(column, Qt.ItemDataRole.UserRole) or 0) < \
                   (other.data(column, Qt.ItemDataRole.UserRole) or 0)
        return super().__lt__(other)


class CleanDialog(SizedDialog):
    FIT_MIN_WIDTH = 760

    """What can go, with what it costs, chosen item by item.

    Presented rather than decided. A Wine build this prefix is not running is
    still a build someone kept on purpose -- the sep04 build in the project's
    own prefix was there precisely as a fallback -- so nothing is ticked by
    default except what is unambiguously spoil: archives already unpacked,
    saved-aside copies, and temporary files."""

    SAFE_BY_DEFAULT = {"archive", "temp", "backup", "store-piece", "store-temp", "download"}
    COLUMNS = ["Item", "Size", "What it is"]

    def __init__(self, parent, name, items):
        super().__init__(parent)
        self.setWindowTitle(f"Clean {name}")
        self.setModal(True)
        ui.apply(self)
        self.items = items

        layout = QVBoxLayout(self)
        blurb = QLabel(
            "Nothing here is needed to run Affinity. Wine builds are offered "
            "only when this prefix is neither running them nor pointing a "
            "launcher or its Wine link at them.\n\n"
            "Items marked Shared belong to every prefix: Wine builds in the shared "
            "store that no prefix links to, downloads already unpacked, and kept "
            "Affinity installers. They are offered here because no one prefix "
            "owns them.\n\n"
            "Click a column heading to sort."
        )
        blurb.setWordWrap(True)
        blurb.setObjectName("descriptionLabel")
        layout.addWidget(blurb)

        self.tree = QTreeWidget()
        self.tree.setColumnCount(len(self.COLUMNS))
        self.tree.setHeaderLabels(self.COLUMNS)
        self.tree.setRootIsDecorated(False)
        self.tree.setUniformRowHeights(True)
        self.tree.setSortingEnabled(True)
        self.tree.setMinimumHeight(300)

        for item in items:
            row = SizeSortItem([item.path.name, probe.human_size(item.size), item.reason])
            row.setData(1, Qt.ItemDataRole.UserRole, item.size)
            row.setData(0, Qt.ItemDataRole.UserRole, item)
            row.setToolTip(0, str(item.path))
            row.setTextAlignment(1, Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
            row.setCheckState(
                0,
                Qt.CheckState.Checked if item.kind in self.SAFE_BY_DEFAULT
                else Qt.CheckState.Unchecked,
            )
            self.tree.addTopLevelItem(row)

        # Largest first: what is worth reclaiming is the reason the dialog is open.
        self.tree.sortItems(1, Qt.SortOrder.DescendingOrder)
        self.tree.header().setSectionResizeMode(0, QHeaderView.ResizeMode.ResizeToContents)
        self.tree.header().setSectionResizeMode(2, QHeaderView.ResizeMode.Stretch)
        self.tree.itemChanged.connect(lambda *_: self._retotal())
        layout.addWidget(self.tree, 1)

        row = QHBoxLayout()
        all_button = QPushButton("Select all")
        none_button = QPushButton("Select none")
        safe_button = QPushButton("Select the safe ones")
        safe_button.setToolTip(
            "Archives, downloads, saved-aside copies and temporary files: "
            "everything except Wine builds and kept Affinity installers.")
        all_button.clicked.connect(lambda: self._set_all(Qt.CheckState.Checked))
        none_button.clicked.connect(lambda: self._set_all(Qt.CheckState.Unchecked))
        safe_button.clicked.connect(self._select_safe)
        row.addWidget(all_button)
        row.addWidget(none_button)
        row.addWidget(safe_button)
        row.addStretch(1)
        layout.addLayout(row)

        self.total = QLabel()
        self.total.setObjectName("descriptionLabel")
        layout.addWidget(self.total)
        self._retotal()

        buttons = QDialogButtonBox(
            QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel
        )
        buttons.button(QDialogButtonBox.StandardButton.Ok).setText("Remove selected")
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        layout.addWidget(buttons)

    def _rows(self):
        return [self.tree.topLevelItem(i) for i in range(self.tree.topLevelItemCount())]

    def _set_all(self, state):
        self.tree.blockSignals(True)
        for row in self._rows():
            row.setCheckState(0, state)
        self.tree.blockSignals(False)
        self._retotal()

    def _select_safe(self):
        self.tree.blockSignals(True)
        for row in self._rows():
            item = row.data(0, Qt.ItemDataRole.UserRole)
            row.setCheckState(
                0,
                Qt.CheckState.Checked if item.kind in self.SAFE_BY_DEFAULT
                else Qt.CheckState.Unchecked,
            )
        self.tree.blockSignals(False)
        self._retotal()

    def _retotal(self):
        chosen = self.selected()
        total = sum(i.size for i in chosen)
        builds = sum(1 for i in chosen if i.kind == "wine-build")
        warn = f"   -- including {builds} Wine build(s)" if builds else ""
        self.total.setText(
            f"{len(chosen)} of {len(self.items)} selected, "
            f"{probe.human_size(total)}{warn}")

    def selected(self):
        return [
            row.data(0, Qt.ItemDataRole.UserRole)
            for row in self._rows()
            if row.checkState(0) == Qt.CheckState.Checked
        ]


class CollisionDialog(SizedDialog):
    FIT_MIN_WIDTH = 620

    """What to do about a directory that is already there.

    Offered rather than decided: only the user knows whether what is sitting at
    that path matters. Nothing here deletes anything -- "use it" installs
    alongside what is present and "rename the existing one" moves it aside,
    because what is usually in the way is a Wine prefix of several gigabytes
    that took an hour to build."""

    USE = "use"
    RENAME_OLD = "rename_old"
    RENAME_NEW = "rename_new"

    def __init__(self, parent, path, info):
        super().__init__(parent)
        self.choice = None
        self.setWindowTitle("That directory already exists")
        self.setModal(True)
        ui.apply(self)

        if info.get("empty"):
            what = "It is empty."
        elif info.get("has_affinity"):
            version = info.get("affinity_version") or "an unknown version"
            what = f"It is a Wine prefix with Affinity {version} installed."
        elif info.get("is_prefix"):
            what = "It is a Wine prefix with no Affinity in it."
        else:
            what = f"It holds {info.get('entry_count', 0)} item(s) and is not a Wine prefix."

        heading = QLabel(str(path))
        heading.setObjectName("sectionTitle")
        heading.setWordWrap(True)

        detail = QLabel(what + "\n\nNothing here deletes anything.")
        detail.setObjectName("descriptionLabel")
        detail.setWordWrap(True)

        use = QPushButton("Use it anyway")
        use.setToolTip("Install into this directory. Existing contents are left in place.")
        use.clicked.connect(lambda: self._pick(self.USE))

        rename_old = QPushButton("Rename the existing one")
        rename_old.setToolTip(f"Move it to {registry.aside_path(path).name}, then install fresh.")
        rename_old.clicked.connect(lambda: self._pick(self.RENAME_OLD))

        rename_new = QPushButton("Choose a different name")
        rename_new.setToolTip("Go back and give the new prefix another name.")
        rename_new.setObjectName("okButton")
        rename_new.clicked.connect(lambda: self._pick(self.RENAME_NEW))

        cancel = QPushButton("Cancel")
        cancel.clicked.connect(self.reject)

        row = QHBoxLayout()
        for b in (use, rename_old, rename_new):
            row.addWidget(b)
        row.addStretch(1)
        row.addWidget(cancel)

        layout = QVBoxLayout(self)
        layout.addWidget(heading)
        layout.addWidget(detail)
        layout.addLayout(row)

    def _pick(self, choice):
        self.choice = choice
        self.accept()


def explained(widget: QWidget, text: str) -> QWidget:
    """The widget with a "What does this mean?" button after it, which shows
    `text` in a balloon over the window. A balloon rather than the Help window:
    the dialogs these sit in are modal, and a modal dialog leaves no other
    window able to take a click."""
    row = QWidget()
    layout = QHBoxLayout(row)
    layout.setContentsMargins(0, 0, 0, 0)
    layout.addWidget(widget)
    button = QToolButton()
    button.setIcon(row.style().standardIcon(QStyle.StandardPixmap.SP_MessageBoxQuestion))
    button.setAutoRaise(True)
    button.setToolTip("What does this mean?")
    button.setAccessibleName("What does this mean?")
    button.clicked.connect(lambda: QWhatsThis.showText(
        button.mapToGlobal(button.rect().bottomLeft()), text, button))
    layout.addWidget(button)
    layout.addStretch(1)
    row.explain_button = button          # for the tests
    return row


def combined_command(tools, libs, fam):
    """One command for the missing tools and libraries together."""
    if fam not in hosttools.COMMANDS:
        return None
    pkgs = [t.packages[fam] for t in tools] + [x.packages[fam] for x in libs if fam in x.packages]
    return hosttools.COMMANDS[fam].format(" ".join(dict.fromkeys(pkgs))) if pkgs else None


class NewPrefixDialog(SizedDialog):
    FIT_MIN_WIDTH = 620
    DEFAULT_MEANS = (
        "<p><b>The Default</b> is the prefix that the menu's <b>Affinity</b> entry "
        "starts, and that a double-clicked Affinity document opens in. One prefix "
        "is the Default at a time.</p>"
        "<p>Checked, this prefix becomes the Default when its install finishes, "
        "in place of the one that is the Default now; <b>Make Default</b> gives it "
        "back. Unchecked, the Default stays as it is, and this prefix starts from "
        "the manager's <b>Launch</b>, or from a menu entry of its own (<b>Add to "
        "menu</b>).</p>"
        "<p>The Canva sign-in works either way: it comes back to whichever "
        "Affinity asked for it.</p>")

    def __init__(self, parent, reg: registry.Registry):
        super().__init__(parent)
        self.reg = reg
        self.setWindowTitle("New managed prefix")
        self.setModal(True)
        ui.apply(self)

        form = QFormLayout()
        self.name = QLineEdit(reg.suggest_name())
        self.name.textChanged.connect(self._name_changed)
        self.name.setMaxLength(64)
        form.addRow("Name", self.name)
        # Always shown, not only once a name is refused: knowing the rule
        # before typing beats finding it out from a button that will not press.
        self.name_rule = QLabel(self.NAME_RULE)
        self.name_rule.setWordWrap(True)
        self.name_rule.setObjectName("descriptionLabel")
        form.addRow("", self.name_rule)

        # Read-only: a managed prefix lives directly under the base directory,
        # named after itself. Somewhere else would be an adopted prefix, which
        # is a different action.
        #
        # A read-only field, not a label. The label was word-wrapped, and a
        # path has no spaces to wrap at: Qt laid it out narrower than the
        # text and clipped it, and widening the window did not bring it back.
        # A field always shows what fits, scrolls for the rest, and can be
        # selected and copied.
        self.path_field = QLineEdit()
        self.path_field.setReadOnly(True)
        self.path_field.setFocusPolicy(Qt.FocusPolicy.ClickFocus)
        form.addRow("Directory", self.path_field)
        self.path_note = QLabel("")
        self.path_note.setWordWrap(True)
        self.path_note.setObjectName("cautionText")
        self.path_note.hide()
        form.addRow("", self.path_note)

        # Which Affinity this will actually be. "The current release" alone
        # does not say which one, and the download URL never changes.
        self.will_install = QLabel("Affinity: checking the current release…")
        self.will_install.setWordWrap(True)
        self.will_install.setTextFormat(Qt.TextFormat.RichText)
        form.addRow("Will install", self.will_install)

        # Options holds what is costly to change afterwards; the rest is in
        # the state panel. Always shown: it hides nothing worth hiding, and it
        # says what an install will do before Install is pressed.
        options_heading = QLabel("Options")
        options_heading.setObjectName("sectionTitle")
        form.addRow(options_heading)

        self.options_box = QWidget()
        opts = QFormLayout(self.options_box)
        opts.setContentsMargins(0, 0, 0, 0)
        self.wine = QComboBox()
        self.wine.setToolTip("The Wine build this prefix runs on. The recommended one is the "
                             "one tested most; the previous one is there to go back to.")
        try:
            cat = setup_catalog.load()
            # Recommended first, then the newest version and revision first
            # (by version: "11.9" is older than "11.22").
            builds = sorted(cat.wine, reverse=True,
                            key=lambda w: (setup_checks.wine_version_key(w.version), w.revision))
            builds.sort(key=lambda w: (not w.recommended, w.testing))
        except (OSError, ValueError):
            builds = []
        for w in builds:
            mark = " (recommended)" if w.recommended else " (for testing)" if w.testing else ""
            self.wine.addItem(f"{winename.shown(w.id)}{mark}", w.id)
            if w.note:
                self.wine.setItemData(self.wine.count() - 1, w.note, Qt.ItemDataRole.ToolTipRole)
        opts.addRow("Wine", self.wine)
        # What the chosen build brings: the catalog's note for it (R19).
        self.wine_note = QLabel()
        self.wine_note.setObjectName("descriptionLabel")
        self.wine_note.setWordWrap(True)
        notes = {w.id: w.note for w in builds}
        self.wine.currentIndexChanged.connect(
            lambda _i: self.wine_note.setText(notes.get(self.wine.currentData(), "")))
        self.wine_note.setText(notes.get(self.wine.currentData(), ""))
        opts.addRow("", self.wine_note)

        self.installer = QComboBox()
        self.installer.setToolTip("Affinity's download site only offers the current release; "
                                  "an older Affinity needs an installer you kept.")
        self.installer.addItem("The current release, downloaded", None)
        for version, file in affinity_setup.kept():
            self.installer.addItem(f"Affinity {version}, from the kept installer", str(file))
        self.installer.addItem("An installer file of your own…", "pick")
        self.installer.activated.connect(self._installer_chosen)
        opts.addRow("Affinity", self.installer)

        self.help_window = QCheckBox("Set up Affinity's Help window (WebView2, about 190 MB)")
        self.help_window.setChecked(True)
        self.help_window.setToolTip("Without it Affinity works, but its Help window stays empty. "
                                    "It can be added later from the state panel.")
        opts.addRow("Help", self.help_window)
        self.document_title = QCheckBox("Show the document's name in the menu bar")
        self.document_title.setChecked(True)
        self.document_title.setToolTip("The Affinity Document Title plugin. Affinity names its window "
                                       "only \"Affinity\"; this shows the active document's name in "
                                       "the menu bar as well. It can be added later from the panel.")
        opts.addRow("Menu bar", self.document_title)
        self.make_default = QCheckBox("Make this new prefix the Default")
        self.make_default.setChecked(True)
        self.make_default.setToolTip("Done when the install finishes. Make Default changes it later.")
        opts.addRow("Default", explained(self.make_default, self.DEFAULT_MEANS))

        # Asked here, done later: settings can only go in once Wine has made
        # the prefix (drive letters need its dosdevices), and before Affinity
        # first runs there. So this is remembered, and the copy dialog opens
        # with it chosen when the install has finished.
        self.carry = QComboBox()
        self.carry.setToolTip("Preferences, workspaces, shortcuts, recent files and drive "
                              "letters from another prefix. You see what will be copied first.")
        self.carry.addItem("Start with Affinity's stock settings", None)
        offered = prefsseed.sources(_settings_source_dirs(reg))
        for found in offered:
            self.carry.addItem(
                "Copy from %s — %s, last changed %s" % (
                    found.prefix.name, found.version,
                    time.strftime("%Y-%m-%d", time.localtime(found.modified))),
                found.prefix)
        if self.carry.count() == 1:
            self.carry.setEnabled(False)
            self.carry.setToolTip("No other managed prefix has settings to copy yet.")
        else:
            index, why = default_settings_source(reg, offered)
            self.carry.setItemText(index + 1, f"{self.carry.itemText(index + 1)} ({why})")
            self.carry.setCurrentIndex(index + 1)
        opts.addRow("Settings", self.carry)

        # Set as soon as Wine has made the prefix, so .NET's and Serif's
        # setup windows open at the size Affinity will have.
        self.size_choice = QComboBox()
        self.size_choice.setToolTip("How large Affinity draws its interface (and the setup windows "
                             "during the install). It can be changed later in the state panel.")
        self._size_touched = False
        self.size_choice.activated.connect(lambda _i: setattr(self, "_size_touched", True))
        self.carry.currentIndexChanged.connect(lambda _i: self._offer_sizes())
        opts.addRow("Interface size", self.size_choice)
        self._offer_sizes()
        form.addRow(self.options_box)

        self.current_release = None
        self.release_problem = ""
        self.own_installer: str | None = None

        self.note = QLabel(
            "Takes about ten minutes, most of it .NET. Affinity's own setup window "
            "opens once along the way: click Install in it, then Close when it says "
            "it is done.")
        self.note.setObjectName("descriptionLabel")
        self.note.setWordWrap(True)

        buttons = QDialogButtonBox(
            QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel
        )
        buttons.accepted.connect(self._accept)
        buttons.rejected.connect(self.reject)
        self.ok = buttons.button(QDialogButtonBox.StandardButton.Ok)
        self.ok.setText("Install")
        self.ok.setToolTip("Make the prefix and install everything into it.")
        self.ok.setObjectName("okButton")

        # Programs the install needs from the computer itself (hosttools):
        # said here, with the command that installs them, rather than after
        # ten minutes of .NET, when winetricks stops without them.
        self.tools_box = QWidget()
        tools_layout = QVBoxLayout(self.tools_box)
        tools_layout.setContentsMargins(0, 0, 0, 0)
        self.tools_text = QLabel("")
        self.tools_text.setObjectName("cautionText")
        self.tools_text.setWordWrap(True)
        tools_layout.addWidget(self.tools_text)
        tools_row = QHBoxLayout()
        self.tools_command = QLineEdit()
        self.tools_command.setReadOnly(True)
        self.tools_command.setToolTip("Select it and copy it into a terminal.")
        tools_row.addWidget(self.tools_command, 1)
        copy = QPushButton("Copy")
        copy.setToolTip("Copy the command, to paste into a terminal.")
        copy.clicked.connect(self._copy_tools_command)
        tools_row.addWidget(copy)
        again = QPushButton("Check again")
        again.setToolTip("Look again, after installing them.")
        again.clicked.connect(self._check_tools)
        tools_row.addWidget(again)
        tools_layout.addLayout(tools_row)
        self.tools_copy = copy

        layout = QVBoxLayout(self)
        layout.addLayout(form)
        layout.addWidget(self.tools_box)
        layout.addWidget(self.note)
        layout.addWidget(buttons)

        self.result_entry = None
        self.tools_missing: list = []
        self._check_tools()

        thread = TaskThread(lambda progress: release.current())
        thread.done.connect(self._release_known)
        keep_until_finished(thread)
        thread.start()

    def carry_from(self):
        """The prefix whose settings to offer once the install has finished."""
        return self.carry.currentData()

    @staticmethod
    def desktop_scale() -> float:
        screen = QApplication.primaryScreen()
        return (screen.devicePixelRatio() or 1.0) if screen is not None else 1.0

    def _offer_sizes(self) -> None:
        """Match the desktop; the settings source's size, when settings are
        copied from a prefix; or a size by hand. The default is the source's
        when it differs from the desktop's (it is what that Affinity was used
        at), else the desktop's. A size picked by hand is kept."""
        keep = self.size_choice.currentData() if self._size_touched else None
        desktop = setup_checks.desktop_dpi(self.desktop_scale())
        self.size_choice.clear()
        self.size_choice.addItem(f"Match the desktop ({setup_checks._pct(desktop)}%)", (desktop, False))
        default = 0
        source = self.carry.currentData()
        if source is not None:
            with contextlib.suppress(OSError, ValueError):
                dpi, chosen = setup_checks.interface_size(Path(source))
                self.size_choice.addItem(f"Same as {Path(source).name} ({setup_checks._pct(dpi)}%)", (dpi, chosen))
                if dpi != desktop:
                    default = 1
        for size in setup_checks.DpiCheck.SIZES:
            self.size_choice.addItem(f"{size}%", (setup_checks.desktop_dpi(size / 100), True))
        if keep is not None:
            default = next((i for i in range(self.size_choice.count()) if self.size_choice.itemData(i) == keep), default)
        self.size_choice.setCurrentIndex(default)

    def install_options(self) -> tuple[dict, set[str]]:
        """(Context options, components to leave out) for checks.install_new."""
        options: dict = {}
        if self.wine.count() and self.wine.currentIndex() > 0:
            options["wine_build"] = self.wine.currentData()
        chosen = self.chosen_installer()
        if chosen:
            options["affinity_installer"] = Path(chosen).expanduser()
        # The primary screen's scale is what "Match the desktop" means
        # (decision 14); the size itself is the one chosen under Options.
        options["desktop_scale"] = self.desktop_scale()
        size = self.size_choice.currentData()
        if size:
            options["interface_dpi"], options["interface_chosen"] = int(size[0]), bool(size[1])
        # Not for the install's steps: read when it finishes (_default_after_install),
        # and kept with the other choices so a resumed install still does it.
        options["make_default"] = self.make_default.isChecked()
        skip = set() if self.help_window.isChecked() else {"webview2"}
        if not self.document_title.isChecked():
            skip.add("document-title")
        return options, skip

    def chosen_installer(self) -> str | None:
        data = self.installer.currentData()
        return self.own_installer if data == "pick" else data

    def _installer_chosen(self, _index):
        if self.installer.currentData() == "pick":
            chosen, _ = QFileDialog.getOpenFileName(
                self, "Affinity installer",
                uistate.start_dir("affinity-installer", Path.home()),
                "Installers (*.exe);;All files (*)")
            if chosen:
                uistate.remember_dir("installer", chosen)
                self.own_installer = chosen
                self.installer.setItemText(self.installer.currentIndex(), chosen)
            elif not self.own_installer:
                self.installer.setCurrentIndex(0)
        self._show_version()

    def _release_known(self, result, error):
        self.current_release = result
        self.release_problem = error
        self._show_version()

    def _show_version(self):
        chosen = self.chosen_installer()
        if chosen:
            try:
                kept = release.of_file(chosen)
            except release.Unknown as exc:
                self.will_install.setText(f"<b>Unknown version</b> — {html.escape(str(exc))}.")
                return
            self.will_install.setText(f"<b>{html.escape(str(kept))}</b>, from the installer chosen.")
            return
        r = self.current_release
        if r is not None:
            when = f", published {r.published}" if r.published else ""
            self.will_install.setText(f"<b>{html.escape(str(r))}</b> — the current release{when}.")
        elif self.release_problem:
            self.will_install.setText(
                "The current release. Which version that is could not be checked: "
                f"{html.escape(self.release_problem)}.")
        else:
            self.will_install.setText("Affinity: checking the current release…")

    def _copy_tools_command(self):
        clipboard = QApplication.clipboard()
        if clipboard is not None:
            clipboard.setText(self.tools_command.text())

    def _check_tools(self):
        """Show what the computer lacks for an install, and hold Install
        until it is there: a glibc too old for our Wine, the tools, the
        libraries (decision 3). A missing Vulkan driver or OpenCL is said,
        but does not hold it."""
        fam = hosttools.family()
        problem = hostlibs.glibc_problem()
        tools = hosttools.missing()
        libs = hostlibs.missing(True)
        self.tools_missing = [problem] if problem else tools + libs
        warn = hostlibs.vulkan_missing() + hostlibs.missing(False)
        run = None
        if problem:
            text = problem + " The install cannot go ahead on this system."
        elif self.tools_missing:
            parts = ([hosttools.names(tools)] if tools else []) + \
                ([hostlibs.names(libs)] if libs else [])
            run = combined_command(tools, libs + warn, fam)
            text = (f"Install {' and '.join(parts)} first: the install cannot finish without "
                    + ("them" if len(self.tools_missing) > 1 else "it") + ". "
                    + ("Run this in a terminal, then press Check again:" if run else
                       "This system is read-only: add them the way it adds programs "
                       "(a toolbox or distrobox the manager runs in, for example), "
                       "then press Check again." if hosttools.read_only() else
                       "Install with your distribution's package manager, then press "
                       "Check again."))
        elif warn:
            run = hostlibs.command(warn, fam)
            text = (hostlibs.describe(warn)
                    + " The install can go ahead without, but "
                    + ("Affinity will draw slowly or not at all until it is there."
                       if any(isinstance(w, hostlibs.VulkanDriver) for w in warn) else
                       "it is worth adding.")
                    + (" To add it:" if run else ""))
        else:
            text = ""
        self.tools_text.setText(text)
        self.tools_command.setText(run or "")
        self.tools_command.setVisible(bool(run))
        self.tools_copy.setVisible(bool(run))
        self.tools_box.setVisible(bool(text))
        self._name_changed(self.name.text())

    def _name_changed(self, text):
        try:
            registry.validate_name(text)
            valid = True
        except registry.InvalidName:
            valid = False
        tools = not getattr(self, "tools_missing", [])
        self.ok.setEnabled(valid and tools)
        self.ok.setToolTip("Install what is named above first." if valid and not tools else
                           "" if valid else "The name is not usable — see the "
                           "line under Directory.")
        if valid:
            path = registry.path_for(text)
            self.path_field.setText(str(path))
            self.path_field.setCursorPosition(0)
            note = "A folder with this name already exists." if path.exists() else ""
        else:
            self.path_field.setText("")
            note = self._why_not(text)
        self.path_note.setText(note)
        if bool(note) != self.path_note.isVisible():
            self.path_note.setVisible(bool(note))
            # Grow to fit the line rather than squeeze the rows under it.
            if self.isVisible():
                self.layout().activate()
                want = self.sizeHint().height()
                if want > self.height():
                    self.resize(self.width(), want)

    NAME_RULE = ("Allowed: letters A–Z a–z, digits 0–9, space, dot ( . ), "
                 "underscore ( _ ) and hyphen ( - ). Up to 64 characters, "
                 "starting with a letter or digit. Spaces become underscores "
                 "in the folder name.")

    @staticmethod
    def _why_not(text):
        """What exactly is wrong with a name. The rule is on show already, so
        this names the offending character rather than repeating it."""
        text = text.strip()
        if not text:
            return "Give the prefix a name."
        bad = sorted({c for c in text if not re.match(r"[A-Za-z0-9 ._-]", c)})
        if bad:
            shown = "  ".join(f"“{c}”" for c in bad)
            return f"Not allowed in a name: {shown}"
        if not re.match(r"[A-Za-z0-9]", text):
            return f"A name has to start with a letter or digit, not “{text[0]}”."
        if len(text) > 64:
            return f"That is {len(text)} characters; the limit is 64."
        return "This name is not usable."

    def _accept(self):
        name = self.name.text().strip()
        path = registry.path_for(name)
        pinned = self.chosen_installer()

        if pinned and not Path(pinned).expanduser().is_file():
            QMessageBox.warning(self, "Installer not found", f"{pinned} does not exist.")
            return

        if path.exists():
            info = registry.describe_collision(path)
            managed = self.reg.by_path(path)
            if managed:
                QMessageBox.warning(
                    self,
                    "Already managed",
                    f"{path} is already managed as {managed['name']!r}.\n\n"
                    "Pick a different name.",
                )
                return
            dialog = CollisionDialog(self, path, info)
            if dialog.exec() != QDialog.DialogCode.Accepted or not dialog.choice:
                return
            if dialog.choice == CollisionDialog.RENAME_NEW:
                self.name.setFocus()
                self.name.selectAll()
                return
            if dialog.choice == CollisionDialog.RENAME_OLD:
                try:
                    moved = registry.rename_aside(path)
                except OSError as e:
                    QMessageBox.critical(self, "Could not rename", str(e))
                    return
                QMessageBox.information(
                    self, "Renamed", f"The existing directory is now:\n{moved}"
                )

        try:
            self.result_entry = self.reg.add(name, path)
        except (registry.InvalidName, registry.DuplicateName, registry.PathInUse) as e:
            QMessageBox.warning(self, "Cannot add this prefix", str(e))
            return
        self.accept()


class CommandsDialog(SizedDialog):
    FIT_MIN_WIDTH = 900

    """Every way this prefix can be run -- copy it, run it, or put it in the menu.

    A prefix usually holds several Wine builds and three ways to start Affinity,
    and the difference between them is the difference between a meaningful test
    and a misleading one. Listing them beats remembering them."""

    def __init__(self, parent, entry, on_tool_started=None):
        super().__init__(parent)
        self.entry = entry
        # on_tool_started(entry, process, label), for a tool that can change
        # the prefix: the window checks the prefix again when it closes.
        self.on_tool_started = on_tool_started
        self.setWindowTitle(f"Commands — {entry['name']}")
        self.setModal(False)
        ui.apply(self)

        self.tree = QTreeWidget()
        self.tree.setColumnCount(2)
        self.tree.setHeaderLabels(["Configuration", "In menu"])
        self.tree.setColumnWidth(0, 620)
        self.tree.itemSelectionChanged.connect(self._selection_changed)
        self.tree.itemDoubleClicked.connect(self._double_clicked)

        self.detail = QLabel("")
        self.detail.setObjectName("descriptionLabel")
        self.detail.setWordWrap(True)
        self.detail.setMinimumHeight(52)

        self.command_line = QLineEdit()
        self.command_line.setReadOnly(True)

        self.copy_button = QPushButton("Copy")
        self.copy_button.setToolTip("Copy the command line, to run it in a terminal.")
        self.copy_button.clicked.connect(self.copy_selected)
        self.run_button = QPushButton("Run")
        self.run_button.setToolTip("Run the selected command now.")
        self.run_button.setObjectName("okButton")
        self.run_button.clicked.connect(self.run_selected)
        self.menu_button = QPushButton("Add to menu")
        self.menu_button.setToolTip("Add the selected command to the application menu.")
        self.menu_button.clicked.connect(self.menu_selected)
        self.unmenu_button = QPushButton("Remove from menu")
        self.unmenu_button.setToolTip("Take the selected command out of the application menu.")
        self.unmenu_button.clicked.connect(self.remove_menu_entry)

        close = QPushButton("Close")
        close.clicked.connect(self.accept)

        row = QHBoxLayout()
        for b in (self.copy_button, self.run_button, self.menu_button, self.unmenu_button):
            row.addWidget(b)
        row.addStretch(1)
        row.addWidget(close)

        untracked = QLabel(
            "The manager does not track changes made with these tools. When one that can "
            "change the prefix closes (Wine configuration, the registry editor, winetricks), "
            "the state panel checks the prefix again; Check now does the same at any time.")
        untracked.setObjectName("descriptionLabel")
        untracked.setWordWrap(True)

        layout = QVBoxLayout(self)
        layout.addWidget(untracked)
        layout.addWidget(self.tree, 1)
        layout.addWidget(self.detail)
        layout.addWidget(self.command_line)
        layout.addLayout(row)

        self.reload()

    def reload(self):
        self.tree.clear()
        self.commands = commands_mod.grouped(self.entry["path"])
        for group, items in self.commands.items():
            parent = QTreeWidgetItem([group, ""])
            parent.setFirstColumnSpanned(True)
            self.tree.addTopLevelItem(parent)
            for command in items:
                label = command.label + ("   (careful)" if command.risky else "")
                in_menu = "yes" if desktopentry.exists(self.entry["name"], command) else ""
                child = QTreeWidgetItem([label, in_menu])
                child.setData(0, Qt.ItemDataRole.UserRole, command)
                parent.addChild(child)
            parent.setExpanded(True)
        self._selection_changed()

    def selected_command(self):
        items = self.tree.selectedItems()
        if not items:
            return None
        return items[0].data(0, Qt.ItemDataRole.UserRole)

    def _selection_changed(self):
        command = self.selected_command()
        enabled = command is not None
        for b in (self.copy_button, self.run_button, self.menu_button):
            b.setEnabled(enabled)
        if not command:
            self.detail.setText("")
            self.command_line.clear()
            self.unmenu_button.setEnabled(False)
            return
        self.detail.setText(command.detail)
        self.command_line.setText(command.shell)
        in_menu = desktopentry.exists(self.entry["name"], command)
        self.menu_button.setText("Edit menu entry" if in_menu else "Add to menu")
        self.unmenu_button.setEnabled(in_menu)

    def _double_clicked(self, item, _column):
        command = item.data(0, Qt.ItemDataRole.UserRole)
        # Double-click runs, except for the ones that end a session -- those
        # deserve a deliberate click on Run.
        if command and not command.risky:
            self.run_selected()

    def copy_selected(self):
        command = self.selected_command()
        if not command:
            return
        QApplication.clipboard().setText(command.shell)
        self.detail.setText("Copied to the clipboard.")

    def run_selected(self):
        command = self.selected_command()
        if not command:
            return
        # The dialog is modeless, so it can be open when an operation starts:
        # checked here too, not only when it opened (R46). "Shut the prefix
        # down" mid-install kills the install's Wine half-way.
        lock = getattr(self.parent(), "lock", None)
        held = lock.held if lock is not None else None
        if held is not None:
            QMessageBox.information(
                self, "Something is running",
                f"{held.label} is running on {held.prefix}.\n\n"
                "The commands here start Wine processes and end Wine sessions, "
                "which is not safe against a prefix being worked on. Wait for "
                "it to finish.")
            return
        if command.risky:
            reply = QMessageBox.question(
                self,
                command.label,
                f"{command.detail}\n\nRun it?",
                QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
                QMessageBox.StandardButton.No,
            )
            if reply != QMessageBox.StandardButton.Yes:
                return
        # Every way of starting Affinity, careful ones included -- a second
        # instance kills the first. (Matching "Affinity" anywhere also caught
        # Wine tools listed under a link named Affinity-on-Linux-Wine.)
        if command.group.startswith("Affinity ("):
            pids = probe.running_pids(self.entry["path"])
            if pids:
                QMessageBox.information(
                    self,
                    "Already running",
                    f"Affinity is already running in this prefix (pid {pids[0]}).\n\n"
                    "A second instance kills the first, so this was not started.",
                )
                return
        try:
            process = command.run()
        except OSError as e:
            QMessageBox.critical(self, "Could not run", str(e))
            return
        if command.changes and self.on_tool_started is not None:
            self.on_tool_started(self.entry, process, command.label)
        self.detail.setText(f"Started: {command.label}"
                            + ("; the prefix is checked again when it closes." if command.changes else ""))

    def menu_selected(self):
        command = self.selected_command()
        if not command:
            return
        existing = desktopentry.read_name(self.entry["name"], command)
        suggested = existing or f"{command.label} ({self.entry['name']})"
        name, ok = _ask_name(self, suggested, title="Menu entry name", label="Shows in the menu as")
        if not ok or not name.strip():
            return
        try:
            path = desktopentry.write(self.entry["name"], command, name=name.strip())
        except (OSError, FileExistsError) as e:
            QMessageBox.critical(self, "Could not write the menu entry", str(e))
            return
        self.detail.setText(f"Menu entry written: {path}")
        self.reload()

    def remove_menu_entry(self):
        command = self.selected_command()
        if not command:
            return
        try:
            removed = desktopentry.remove(self.entry["name"], command)
        except (OSError, PermissionError) as e:
            QMessageBox.critical(self, "Could not remove the menu entry", str(e))
            return
        self.detail.setText("Menu entry removed." if removed else "There was no menu entry.")
        self.reload()


class FindDialog(SizedDialog):
    FIT_MIN_WIDTH = 1100
    COLUMNS = ("", "Name to use", "Affinity", "Wine", "Size", "Last used", "Path")
    SIZE, LAST_USED = 4, 5

    """Wine prefixes on this machine, and what to do with them.

    Unfiltered on purpose. An earlier version listed only prefixes with
    Affinity.exe in them, which meant the one prefix somebody most needed help
    with -- the one whose install was interrupted -- was the one the manager
    said it could not find. Everything found is listed, with what it is in the
    Affinity column, and only the complete ones are ticked to begin with.

    "Open folder" is here for the same reason. Deciding whether a path from a
    search is the prefix you think it is means looking inside it, and that
    should not require closing the dialog.
    """

    def __init__(self, parent, reg: registry.Registry):
        super().__init__(parent)
        self.reg = reg
        self.manager = parent
        self.setWindowTitle("Find prefixes")
        self.setModal(True)
        ui.apply(self)

        self.tree = QTreeWidget()
        self.tree.setColumnCount(len(self.COLUMNS))
        self.tree.setHeaderLabels(list(self.COLUMNS))
        self.tree.setRootIsDecorated(False)
        self.tree.setColumnWidth(0, 34)
        self.tree.setColumnWidth(1, 220)
        self.tree.itemSelectionChanged.connect(self._selection_changed)

        self.open_button = QPushButton("Open folder")
        self.open_button.setToolTip(
            "Show the selected prefix in the file manager, before deciding "
            "anything about it")
        self.open_button.setEnabled(False)
        self.open_button.clicked.connect(self._open_selected)

        self.move_box = QCheckBox("Move them into the base directory")
        self.move_box.setToolTip(
            "A prefix is relocatable -- dosdevices/c: is relative and the "
            "registries hold no absolute prefix paths. Absolute symlinks "
            "inside it are repointed, and any launcher or desktop entry naming "
            "the old path is rewritten, with a copy of each kept beside it."
        )

        self.status = QLabel("Searching…")
        self.status.setObjectName("statusText")
        self.status.setWordWrap(True)

        self.adopt_button = QPushButton("Manage the ticked ones")
        self.adopt_button.setToolTip(
            "Add the ticked installs to the list. They stay where they are unless 'Move them into the base directory' is ticked.")
        self.adopt_button.setObjectName("okButton")
        self.adopt_button.clicked.connect(self._adopt)
        self.adopt_button.setEnabled(False)
        close = QPushButton("Close")
        close.clicked.connect(self.reject)
        self.folder_button = QPushButton("Adopt a folder…")
        self.folder_button.setToolTip(
            "Manage a prefix the search did not find: choose its folder")
        self.folder_button.clicked.connect(self._adopt_folder)

        row = QHBoxLayout()
        row.addWidget(self.move_box)
        row.addStretch(1)
        row.addWidget(self.folder_button)
        row.addWidget(self.open_button)
        row.addWidget(self.adopt_button)
        row.addWidget(close)

        layout = QVBoxLayout(self)
        layout.addWidget(self.tree, 1)
        layout.addWidget(self.status)
        layout.addLayout(row)

        self.found = []
        # Searched after the dialog is on screen, not before it exists. The
        # scan walks the home directory, /mnt, /opt and the removable-media
        # roots, and running it here meant several seconds in which the
        # application had simply stopped, with the window that explains what
        # is happening still unbuilt.
        self.status.setText("Searching…")

    @staticmethod
    def _when(stamp) -> str:
        return time.strftime("%Y-%m-%d", time.localtime(stamp)) if stamp else "never"

    def _adopt_folder(self):
        """For a prefix the search cannot see: a folder deeper than it looks,
        a disk mounted somewhere unusual."""
        if self.manager.adopt(parent=self):
            self._search()

    def _measure(self):
        """Sizes after the list is on screen: a prefix is gigabytes across
        tens of thousands of files, and measuring before showing anything
        kept the dialog blank for as long as the slowest disk took."""
        paths = [item["path"] for item in self.found]
        if not paths:
            return
        previous = getattr(self, "_sizer", None)
        if previous is not None:
            previous.stop()
        thread = self._sizer = SizesThread(paths)
        thread.measured.connect(self._measured)
        # Kept by the window, not the dialog: closing the dialog stops the
        # thread at the next prefix, and Qt must not destroy it while it runs.
        keep = self.manager.__dict__.setdefault("_size_threads", [])
        keep[:] = [t for t in keep if t.isRunning()] + [thread]
        self.finished.connect(thread.stop)
        thread.start()

    def _measured(self, path, size):
        for i in range(self.tree.topLevelItemCount()):
            row = self.tree.topLevelItem(i)
            if row is not None and row.data(0, Qt.ItemDataRole.UserRole)["path"] == path:
                row.setText(self.SIZE, probe.human_size(size))

    @staticmethod
    def _what_it_is(item) -> str:
        """The Affinity column, for a row that may have no Affinity in it."""
        if item.get("has_affinity"):
            version = item["affinity_version"] or "installed"
            return f"{version} (AppImage)" if item.get("appimage") else version
        if item.get("wine"):
            return "not installed yet"
        return "empty prefix"

    def showEvent(self, event):
        super().showEvent(event)
        if getattr(self, "_searched", False):
            return
        self._searched = True
        QTimer.singleShot(0, self._search)

    def _search(self):
        QApplication.setOverrideCursor(Qt.CursorShape.WaitCursor)
        try:
            self._do_search()
        finally:
            QApplication.restoreOverrideCursor()

    def _do_search(self):
        self.found = discover.find_installations()
        self.tree.clear()
        new = incomplete = 0
        for item in self.found:
            managed = item["managed_as"]
            row = QTreeWidgetItem(
                [
                    "",
                    managed or item["suggested_name"],
                    self._what_it_is(item),
                    winename.shown(item["wine"]) or "—",
                    "…",
                    self._when(item.get("last_used")),
                    item["path"],
                ]
            )
            if managed:
                # Not tickable, but still selectable. setDisabled() was the
                # obvious way to say "nothing to do here" and took the row out
                # of selection with it -- so "Open folder" went dead on exactly
                # the prefixes somebody is most likely to want to look inside.
                row.setFlags(row.flags() & ~Qt.ItemFlag.ItemIsUserCheckable)
                row.setText(1, f"{managed} (already managed)")
                dim = QBrush(QColor("#8a8496"))
                for column in range(self.tree.columnCount()):
                    row.setForeground(column, dim)
            else:
                row.setFlags(row.flags() | Qt.ItemFlag.ItemIsUserCheckable
                             | Qt.ItemFlag.ItemIsEditable)
                # Complete installs start ticked. An incomplete one is listed
                # and tickable but not chosen for the user: adding a half-built
                # prefix to the list is a decision, not a default.
                row.setCheckState(0, Qt.CheckState.Checked if item.get("has_affinity")
                                  else Qt.CheckState.Unchecked)
                new += 1
                if not item.get("has_affinity"):
                    incomplete += 1
            row.setData(0, Qt.ItemDataRole.UserRole, item)
            self.tree.addTopLevelItem(row)
        self.adopt_button.setEnabled(new > 0)
        self._measure()
        note = ""
        if incomplete:
            note = (f" {incomplete} of them has no Affinity installed yet — an "
                    "interrupted install looks like that, and managing it lets "
                    "its state panel finish the job." if incomplete == 1 else
                    f" {incomplete} of them have no Affinity installed yet — an "
                    "interrupted install looks like that, and managing one lets "
                    "its state panel finish the job.")
        self.status.setText(
            f"{len(self.found)} prefix(es) found, {new} not yet managed.{note} "
            "Names are editable — double-click one. Ticked entries are added to "
            "the list; nothing is moved unless you ask."
        )
        self._selection_changed()

    def _selection_changed(self):
        self.open_button.setEnabled(bool(self.tree.selectedItems()))

    def _open_selected(self):
        """Show the prefix in the file manager.

        Through opener: xdg-open, the desktop's own file manager."""
        rows = self.tree.selectedItems()
        if not rows:
            return
        data = rows[0].data(0, Qt.ItemDataRole.UserRole)
        path = Path(data["path"])
        if not path.is_dir():
            QMessageBox.warning(self, "Not there any more",
                                f"{path} no longer exists.")
            self._search()
            return
        if not opener.open_folder(path):
            QMessageBox.warning(
                self, "Could not open it",
                f"The desktop refused to open {path}. It is still there; open "
                "it by hand if you need to look.")

    def _set_busy(self, busy: bool) -> None:
        for button in (self.adopt_button, self.folder_button, self.open_button):
            button.setEnabled(not busy)
        self.tree.setEnabled(not busy)
        if not busy:
            self._selection_changed()           # Open folder follows the selection

    def _adopt(self):
        move = self.move_box.isChecked()
        added, problems, moved = 0, [], []
        for i in range(self.tree.topLevelItemCount()):
            row = self.tree.topLevelItem(i)
            data = row.data(0, Qt.ItemDataRole.UserRole)
            if data["managed_as"] or row.checkState(0) != Qt.CheckState.Checked:
                continue
            name = row.text(1).strip()
            path = Path(data["path"])
            if move:
                # Through coldstart, which is the one place that knows how to
                # move a prefix: a rename where it can be one, no
                # copy-then-delete across filesystems unless it is asked for,
                # absolute symlinks inside repointed, and the launchers that
                # name the old path rewritten with a copy kept beside each.
                # This used to call discover.move_into_base, which did none of
                # that -- it did the copy-then-delete that maintenance.relocate
                # exists to refuse, and left every desktop entry pointing at a
                # directory that had gone.
                try:
                    self.manager.lock.claim(name, f"Move {path.name}")
                except oplock.InUse as exc:
                    problems.append(f"{name}: {exc}")
                    continue
                # Kept answering while it copies: a move across disks is a copy
                # of gigabytes, and it froze the window (R48). The dialog is
                # modal and its buttons are off, so nothing can be started
                # from it meanwhile.
                self._set_busy(True)

                def step(pct, name=name):
                    self.status.setText(f"Moving {name}: {pct}%")
                    QApplication.processEvents()

                try:
                    _, notes = coldstart.adopt_by_moving(
                        self.reg, data, name, base=registry.base_dir(), progress=step)
                    added += 1
                    moved += notes
                except (maintenance.NotAPrefix, maintenance.DestinationInUse,
                        maintenance.NotEnoughSpace, maintenance.Busy,
                        maintenance.CloneFailed, registry.InvalidName,
                        registry.DuplicateName, registry.PathInUse, OSError) as e:
                    problems.append(f"{name}: {e}")
                finally:
                    self.manager.lock.release(name)
                    self._set_busy(False)
                continue
            try:
                self.reg.add(name, path)
                added += 1
            except (registry.InvalidName, registry.DuplicateName, registry.PathInUse) as e:
                problems.append(f"{name}: {e}")
        if problems:
            QMessageBox.warning(
                self,
                "Some were skipped" if added else "Nothing was added",
                "\n".join(problems[:12]),
            )
        if moved:
            QMessageBox.information(self, "Moved", "\n".join(moved[:14]))
        if added:
            self.accept()
        else:
            self._search()


# ── three kinds of copy ──────────────────────────────────────────────────────
#
# Snapshot, clone and backup all "copy a prefix", and picking the wrong one is
# how somebody finds out after an upgrade that what they kept cannot bring back
# what they lost. So every one of the three dialogs opens with the same table,
# with its own row marked, and the buttons that open them sit together under
# Copies / Backups, each with a tooltip saying what it is for.

# The Sponsor button in the top bar. The manager is jfacemyer's work; the
# installer it hosts keeps its own Donate button for ryzendew.
SPONSOR_URL = "https://github.com/sponsors/jfacemyer"

# Report a problem: one entry per project, each its own issue tracker.
# (label, repository, what belongs there)
REPORT_PROJECTS = (
    ("Affinity on Linux Manager", "jfacemyer/Affinity-on-Linux-Manager",
     "This app: installing, prefixes, backups, settings copies, the state panel."),
    ("Affinity on Linux Wine Builder", "jfacemyer/Affinity-on-Linux-Wine-Builder",
     "Affinity misbehaving under Wine: drawing, windows, dialogs, crashes, hangs."),
    ("Affinity on Linux loader", "jfacemyer/AffinityOnLinuxLoader",
     "The fixes applied to Affinity as it starts, and the launcher."),
    ("Document title plugin", "jfacemyer/AffinityDocumentTitle",
     "The document's name in Affinity's menu bar."),
    ("Affinity AppImage", "jfacemyer/Affinity-on-Linux-AppImage",
     "The one-file AppImage: its first start, upgrades and going back."),
    ("A build you are testing", "jfacemyer/Affinity-on-Linux-Manager-Testing",
     "A Wine build, loader or manager marked \"for testing\" that you were asked to try."),
)


def report_url(repo: str, facts: dict, *, title: str = "", what: str = "",
               attached: str = "") -> str:
    """A new issue on repo, its body started with what helps to know; the
    user reads it and sends it himself. attached names the report file he
    is to drag in (a link cannot attach it)."""
    import urllib.parse
    lines = ["**What happened**", "", what, "", "**What you expected**", "", "", "**Steps**", "",
             "", "**System**"] + [f"- {k}: {v}" for k, v in facts.items() if v]
    if attached:
        lines += ["", f"**Logs**: drag `{attached}` from the file manager into this box."]
    query = {"body": "\n".join(lines)}
    if title:
        query = {"title": title, **query}
    return f"https://github.com/{repo}/issues/new?" + urllib.parse.urlencode(query)


def system_facts() -> dict:
    """Manager version, distribution and desktop: nothing that names the user."""
    distro = ""
    with contextlib.suppress(OSError):
        for line in Path("/etc/os-release").read_text().splitlines():
            if line.startswith("PRETTY_NAME="):
                distro = line.split("=", 1)[1].strip().strip('"')
    desktop = " ".join(p for p in (os.environ.get("XDG_CURRENT_DESKTOP", ""),
                                   os.environ.get("XDG_SESSION_TYPE", "")) if p)
    # Which build: a branch run says "manager @ dac2d6a0fe5c".
    source = os.environ.get("AFFINITY_MANAGER_SOURCE", "").strip()
    return {"Manager": __version__ + (f" ({source})" if source else ""),
            "Distribution": distro, "Desktop": desktop}


SELECTED = object()     # report_problem: the prefix selected in the list


class ReportDialog(SizedDialog):
    """Report a problem, before anything is gathered: where it goes, and
    whether the selected prefix's logs go with it."""
    FIT_MIN_WIDTH = 560

    def __init__(self, parent, project: str, prefix_name: str | None):
        super().__init__(parent)
        self.setWindowTitle("Report a problem")
        self.setModal(True)
        ui.apply(self)
        lay = QVBoxLayout(self)
        intro = QLabel(f"A new issue for <b>{project}</b> opens in your browser, with your "
                       "system filled in. You describe the problem there and send it yourself.")
        intro.setWordWrap(True)
        lay.addWidget(intro)
        self.include = QCheckBox(f"Attach the logs of {prefix_name}" if prefix_name
                                 else "Attach the manager's logs")
        self.include.setChecked(True)
        lay.addWidget(self.include)
        how = QLabel(
            "The logs go into one text file in your Downloads folder. Your home folder, "
            "user name, computer name, email addresses and anything like a sign-in code "
            "are taken out. The file manager then opens with the file selected: drag it "
            "into the issue's text box. You can read it first.")
        how.setObjectName("descriptionLabel")
        how.setWordWrap(True)
        lay.addWidget(how)
        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Ok
                                   | QDialogButtonBox.StandardButton.Cancel)
        ok = buttons.button(QDialogButtonBox.StandardButton.Ok)
        if ok is not None:
            ok.setText("Open the issue page")
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        lay.addWidget(buttons)


COPY_KINDS = (
    ("backup", "Backup",
     "A copy kept wherever you choose, never launched: the whole prefix plus "
     "the desktop files around it (the menu entry, what opens "
     ".afphoto/.afdesign/.afpub, launchers) -- or only Affinity and your "
     "settings, or only your settings.",
     "Before an install or an upgrade. Restoring puts all of it back.",
     "The prefix's full size"),
    ("clone", "Clone",
     "A second prefix, added to the list, that you launch and change.",
     "To try something without touching the original. It is live: using it "
     "changes it, so it is not something to fall back to.",
     "The prefix's full size, in the base directory"),
    ("snapshot", "Snapshot",
     ("Just the settings: preferences, workspaces, shortcuts, recent files, and the "
      "Canva sign-in."),
     "Before changing settings. Restores into the same or another prefix.",
     "A few MB, kept by the manager"),
)

# The windows about keeping a prefix's state: a clone is not among them. It is
# a new prefix of its own, which never needs the original again.
KEEPING_KINDS = ("backup", "snapshot")


def kinds_legend(current: str, kinds=None) -> QLabel:
    """The table of copy kinds with the current one marked; `kinds` limits
    which rows it shows."""
    rows = []
    for key, name, what, when, size in COPY_KINDS:
        if kinds is not None and key not in kinds:
            continue
        mark = "▶ " if key == current else ""
        weight = "font-weight:600;" if key == current else "opacity:0.8;"
        rows.append(
            f"<tr style='{weight}'><td style='padding:4px 10px 4px 0;"
            f"white-space:nowrap;vertical-align:top'>{mark}<b>{name}</b></td>"
            f"<td style='padding:4px 0'>{what}<br><i>{when}</i> · {size}</td></tr>")
    label = QLabel("<table>" + "".join(rows) + "</table>")
    label.setWordWrap(True)
    label.setTextFormat(Qt.TextFormat.RichText)
    label.setObjectName("descriptionLabel")
    return label


_RUNNING_THREADS = set()


def keep_until_finished(thread):
    """Hold a reference to a QThread until it ends.

    A dialog can be closed while its background check is still waiting on the
    network. If the dialog's reference was the only one, Python collects the
    QThread while it runs, and Qt aborts the whole process for that."""
    _RUNNING_THREADS.add(thread)
    thread.finished.connect(lambda: _RUNNING_THREADS.discard(thread))


def failed_title(done: str) -> str:
    """The title of a failure box from the success title: "Upgraded" ->
    "Upgrade failed". str.rstrip("ed") strips characters, not a suffix, and
    made "Upgra failed" (R66)."""
    verbs = {"Upgraded": "Upgrade", "Installed": "Install"}
    if not done:
        return "Failed"
    return f"{verbs.get(done, done.removesuffix('d') if done.endswith('ed') else done)} failed"


class TaskThread(QThread):
    """One long job off the UI thread: fn(progress) -> result, or
    fn(progress, note) -> result when noted, note(text) showing the step."""

    done = pyqtSignal(object, str)
    progress = pyqtSignal(int)
    note = pyqtSignal(str)  # ty: ignore[missing-argument]

    def __init__(self, fn, noted=False):
        super().__init__()
        self.fn = fn
        self.noted = noted

    def run(self):
        try:
            result = (self.fn(self.progress.emit, self.note.emit) if self.noted
                      else self.fn(self.progress.emit))
        except Exception as exc:                  # surfaced, not swallowed
            self.done.emit(None, error_text(exc))
            return
        self.done.emit(result, "")


def message_box(parent, icon, title, text) -> QMessageBox:
    """A message box to add buttons to before exec()."""
    box = QMessageBox(parent)
    box.setIcon(icon)
    box.setWindowTitle(title)
    box.setText(text)
    return box


class StepSignal(QObject):
    """Install steps reported from the worker thread: (key, title, "start" |
    "check" | "done" | "skipped"), delivered on the UI thread; with the note line, each
    log line, what the step is doing, and the pause being reached."""

    step = pyqtSignal(str, str, str)  # ty: ignore[missing-argument] -- the stubs mark arguments required
    note = pyqtSignal(str)  # ty: ignore[missing-argument] -- the stubs mark arguments required
    log = pyqtSignal(str)  # ty: ignore[missing-argument]
    activity = pyqtSignal(str, int)  # ty: ignore[missing-argument]
    paused = pyqtSignal(bool)  # ty: ignore[missing-argument]
    background = pyqtSignal(str)  # ty: ignore[missing-argument]


# A cancelled install's result: not a failure, so no "not finished" box.
INSTALL_CANCELLED = "cancelled"


def install_activity(line: str) -> str | None:
    """The word a step's row shows for one of its log lines, or None."""
    for start, word in (("Getting ", "Downloading"), ("Downloading ", "Downloading"),
                        ("Running winetricks", "Installing"), ("Running the WebView2", "Installing"),
                        ("Updating the prefix", "Setting up"), ("Taking the MSI", "Unpacking"),
                        ("Installing ", "Installing"), ("Affinity's setup window is open",
                                                         "Waiting for you"),
                        ("Backing up", "Backing up")):
        if line.startswith(start):
            return word
    return None


class InstallControl:
    """Pause and Cancel for an install on a worker thread.

    Both act between steps (checks.fix calls checkpoint() before each one),
    because a Wine setup stopped halfway can leave the prefix broken. A
    download is the exception: it checks cancelled() as it goes and stops
    at once. A pause waits inside checkpoint(); Resume or Cancel wakes it."""

    def __init__(self, on_paused=None):
        self._go = threading.Event()
        self._go.set()
        self.cancel_asked = False
        self.on_paused = on_paused or (lambda _paused: None)

    @property
    def pause_asked(self) -> bool:
        return not self._go.is_set()

    def pause(self) -> None:
        self._go.clear()

    def resume(self) -> None:
        self._go.set()

    def cancel(self) -> None:
        self.cancel_asked = True
        self._go.set()

    def cancelled(self) -> bool:
        return self.cancel_asked

    def checkpoint(self) -> None:
        if self.cancel_asked:
            raise setup_engine.Cancelled("The install was cancelled.")
        if self._go.is_set():
            return
        self.on_paused(True)
        self._go.wait()
        self.on_paused(False)
        if self.cancel_asked:
            raise setup_engine.Cancelled("The install was cancelled.")


class Asker(QObject):
    """A yes/no asked from a TaskThread and answered on the UI thread: the
    worker blocks until the user answers. Made on the UI thread; never call
    ask() from it (it would wait on itself)."""

    asked = pyqtSignal(str, str, object)

    def __init__(self, parent=None):
        super().__init__(parent)
        self.asked.connect(self._show, Qt.ConnectionType.BlockingQueuedConnection)

    def _show(self, title, text, answer):
        reply = QMessageBox.question(self.parent(), title, text,
                                     QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
                                     QMessageBox.StandardButton.No)
        answer.append(reply == QMessageBox.StandardButton.Yes)

    def ask(self, title, text):
        answer = []
        self.asked.emit(title, text, answer)
        return bool(answer and answer[0])


class KindConfirmDialog(SizedDialog):
    """A yes/no that says which of the three kinds of copy is being made."""

    FIT_MIN_WIDTH = 700

    def __init__(self, parent, title, kind, body, confirm):
        super().__init__(parent)
        self.setWindowTitle(title)
        self.setModal(True)
        ui.apply(self)
        layout = QVBoxLayout(self)
        layout.addWidget(kinds_legend(kind))
        layout.addSpacing(8)
        text = QLabel(body)
        text.setWordWrap(True)
        layout.addWidget(text)
        buttons = QDialogButtonBox(
            QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel)
        buttons.button(QDialogButtonBox.StandardButton.Ok).setText(confirm)
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        layout.addWidget(buttons)


class BackupDialog(SizedDialog):
    """Choose where, then back up.

    Every location is shown with its free space and with whether it is on the
    same physical disk as the prefix. That second fact is the one people get
    wrong: /home and /mnt/work can be two partitions of one drive, and a backup
    that is "somewhere else" by filesystem is not somewhere else when that
    drive fails."""

    FIT_MIN_WIDTH = 760

    def __init__(self, parent, entry):
        super().__init__(parent)
        self.entry = entry
        self.prefix = Path(entry["path"])
        self.setWindowTitle(f"Back up {entry['name']}")
        self.setModal(True)
        ui.apply(self)
        self.plan = None

        QApplication.setOverrideCursor(Qt.CursorShape.WaitCursor)
        try:
            self.sizes = {}
            for level in backups.LEVELS:
                try:
                    self.sizes[level] = backups.level_size(self.prefix, level)
                except OSError:
                    self.sizes[level] = 0
        finally:
            QApplication.restoreOverrideCursor()
        self.backup_size = self.sizes[backups.LEVEL_FULL]

        layout = QVBoxLayout(self)
        layout.addWidget(kinds_legend("backup", KEEPING_KINDS))
        layout.addSpacing(8)

        self.banner = ActivityBanner(self, self.prefix, name=entry["name"],
                                     waiting_for="back it up")
        layout.addWidget(self.banner)

        # What to keep. Most of a prefix can be had again -- from the
        # installer, or from the AppImage it came from -- and the user's own
        # part is small, so the smaller levels are real choices, not lesser ones.
        layout.addWidget(QLabel("<b>What</b>"))
        self.levels = QButtonGroup(self)
        captions = {
            backups.LEVEL_FULL: "Everything: restores exactly this prefix, Wine and "
                                "all, and the desktop files around it.",
            backups.LEVEL_PROGRAM: "Affinity's folder and your settings, presets, fonts "
                                   "and sign-in. Restores into an existing prefix -- one "
                                   "rebuilt from the installer or an AppImage.",
            backups.LEVEL_SETTINGS: "Just your settings, presets, fonts and sign-in.",
        }
        for level in backups.LEVELS:
            radio = QRadioButton(f"{backups.LEVEL_NAMES[level]} — about "
                                 f"{probe.human_size(self.sizes[level])}")
            radio.setProperty("level", level)
            self.levels.addButton(radio)
            layout.addWidget(radio)
            note = QLabel(captions[level])
            note.setWordWrap(True)
            note.setObjectName("cardCaption")
            note.setContentsMargins(26, 0, 0, 4)
            layout.addWidget(note)
            if level == backups.LEVEL_PROGRAM and not probe.has_affinity(self.prefix):
                radio.setEnabled(False)
        # The level last used, if this prefix allows it; else the first.
        # Harmless to remember: every level is a real backup, and the dialog
        # shows the size of each before anything is written.
        remembered = [b for b in self.levels.buttons()
                      if b.property("level") == uistate.get("backup-level") and b.isEnabled()]
        (remembered or self.levels.buttons())[0].setChecked(True)
        layout.addSpacing(6)

        self.where_label = QLabel("")
        layout.addWidget(self.where_label)
        self.group = QButtonGroup(self)
        self.locations_box = QVBoxLayout()
        layout.addLayout(self.locations_box)
        for loc in backups.candidate_locations(self.prefix):
            self._add_location(loc)
        row = QHBoxLayout()
        other = QPushButton("Another folder…")
        other.setToolTip("Keep the backup in a folder of your choice.")
        other.clicked.connect(self._choose)
        row.addWidget(other)
        row.addStretch(1)
        layout.addLayout(row)
        self.make_default = QCheckBox("Make this the default backup location")
        layout.addWidget(self.make_default)

        layout.addSpacing(6)
        form = QFormLayout()
        self.label = QLineEdit()
        self.label.setPlaceholderText("optional, e.g. before 3.3")
        form.addRow("Label", self.label)
        layout.addLayout(form)

        self.host = QCheckBox(
            "Include the desktop files — the menu entry, document "
            "associations, Wine's file-type definitions and the launchers "
            "naming this prefix. Restoring them is what undoes an install.")
        self.host.setChecked(True)
        layout.addWidget(self.host)

        self.status = QLabel("")
        self.status.setWordWrap(True)
        self.status.setObjectName("descriptionLabel")
        layout.addWidget(self.status)

        buttons = QDialogButtonBox(
            QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel)
        self.ok = buttons.button(QDialogButtonBox.StandardButton.Ok)
        self.ok.setText("Back up")
        buttons.accepted.connect(self._confirm)
        buttons.rejected.connect(self.reject)
        layout.addWidget(buttons)

        self.group.buttonToggled.connect(lambda *_: self._check())
        self.levels.buttonToggled.connect(lambda *_: self._level_changed())
        if self.group.buttons():
            self.group.buttons()[0].setChecked(True)
        self.banner.changed.connect(lambda *_: self._check())
        self._level_changed()

    def level(self):
        button = self.levels.checkedButton()
        return button.property("level") if button else backups.LEVEL_FULL

    def _level_changed(self):
        uistate.put("backup-level", self.level())
        self.backup_size = self.sizes[self.level()]
        full = self.level() == backups.LEVEL_FULL
        self.host.setEnabled(full)
        self.host.setChecked(full)
        self.where_label.setText(f"<b>Where</b> — about {probe.human_size(self.backup_size)}")
        self._check()

    def _add_location(self, loc):
        radio = QRadioButton(f"{loc.path}" + (f"   ({loc.why})" if loc.why else ""))
        radio.setProperty("location", loc)
        self.group.addButton(radio)
        self.locations_box.addWidget(radio)
        note = QLabel(loc.describe(self.backup_size))
        note.setWordWrap(True)
        note.setObjectName("cautionText" if (loc.same_disk or not loc.usable
                                             or loc.free < self.backup_size * 1.05)
                           else "descriptionLabel")
        note.setContentsMargins(26, 0, 0, 4)
        self.locations_box.addWidget(note)
        return radio

    def _choose(self):
        chosen = QFileDialog.getExistingDirectory(
            self, "Where should the backup go?",
            uistate.start_dir("backup-to", Path.home()))
        if not chosen:
            return
        uistate.remember_dir("backup-to", chosen)
        radio = self._add_location(
            backups.describe_location(chosen, self.prefix, "chosen now"))
        radio.setChecked(True)

    def chosen_location(self):
        button = self.group.checkedButton()
        return button.property("location") if button else None

    def _check(self):
        # Only Affinity itself stops a backup. Leftovers from old sessions
        # with no wineserver write nothing, so they cannot tear the copy.
        loc = self.chosen_location()
        ok = bool(loc) and not self.banner.blocks() and loc.usable and loc.free >= self.backup_size * 1.05
        self.ok.setEnabled(ok)
        if loc and loc.same_disk:
            self.status.setText(
                "This location is on the same physical disk as the prefix. "
                "Fine for undoing an install; it will not survive the disk "
                "failing.")
        elif loc and loc.same_disk is False:
            self.status.setText(f"On a different disk ({loc.disk}): this also "
                                "survives the prefix's disk failing.")
        else:
            self.status.setText("")

    def _confirm(self):
        loc = self.chosen_location()
        if loc is None:
            return
        try:
            self.plan = backups.plan_backup(
                self.entry["name"], self.prefix, loc.path,
                label=self.label.text(), include_host=self.host.isChecked(),
                size=self.backup_size, level=self.level())
        except (backups.BackupError, maintenance.NotEnoughSpace, OSError) as exc:
            QMessageBox.warning(self, "Cannot back up there", str(exc))
            return
        if self.make_default.isChecked():
            backups.set_default_location(loc.path)
        self.accept()


class RestoreBackupDialog(SizedDialog):
    """What a restore will do, spelled out, before anything happens."""

    FIT_MIN_WIDTH = 720

    def __init__(self, parent, backup):
        super().__init__(parent)
        self.backup = backup
        self.plan = None
        self.setWindowTitle(f"Restore {backup}")
        self.setModal(True)
        ui.apply(self)
        layout = QVBoxLayout(self)

        intro = QLabel(
            f"<b>{backup}</b><br>{backup.path}<br>"
            f"Back to <b>{backup.prefix_path}</b>. Nothing is deleted: "
            "whatever is replaced is kept aside, so a restore can itself be "
            "undone.")
        intro.setWordWrap(True)
        layout.addWidget(intro)

        # Leftovers block here, unlike a backup: the prefix is about to be
        # moved aside, and they have files in it open.
        self.banner = ActivityBanner(self, backup.prefix_path,
                                     waiting_for="restore over it",
                                     leftovers_block=True)
        layout.addWidget(self.banner)

        self.do_prefix = QCheckBox("The prefix")
        self.do_prefix.setChecked(True)
        self.do_host = QCheckBox(
            "The desktop files — menu entry, document associations, Wine's "
            "file-type definitions, launchers")
        self.do_host.setChecked(bool(backup.host_files or backup.mimeapps))
        self.do_host.setEnabled(bool(backup.host_files or backup.mimeapps))
        for box in (self.do_prefix, self.do_host):
            box.toggled.connect(self._replan)
            layout.addWidget(box)
            # A partial backup restores its parts into the prefix as it is;
            # there is no whole prefix or desktop files to choose between.
            box.setVisible(backup.level == backups.LEVEL_FULL)

        self.detail = QLabel("")
        self.detail.setWordWrap(True)
        self.detail.setObjectName("descriptionLabel")
        layout.addWidget(self.detail)
        self.caution = QLabel("")
        self.caution.setWordWrap(True)
        self.caution.setObjectName("cautionText")
        layout.addWidget(self.caution)

        self.arm = ArmBox("Yes, restore this backup",
                          "Required — Restore stays off until this is ticked.")
        self.arm.toggled.connect(self._arm)
        layout.addWidget(self.arm)

        buttons = QDialogButtonBox(
            QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel)
        self.ok = buttons.button(QDialogButtonBox.StandardButton.Ok)
        self.ok.setText("Restore")
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        layout.addWidget(buttons)
        self.banner.changed.connect(lambda *_: self._replan())
        self._replan()

    def _replan(self):
        self.plan, problem = None, ""
        if not (self.do_prefix.isChecked() or self.do_host.isChecked()):
            problem = "Choose at least one of the two."
        else:
            try:
                self.plan = backups.plan_restore(
                    self.backup, restore_prefix=self.do_prefix.isChecked(),
                    restore_host=self.do_host.isChecked())
            except (backups.BackupError, maintenance.NotEnoughSpace, OSError) as exc:
                problem = str(exc)
        self.detail.setText("\n".join(self.plan.describe()) if self.plan else "")
        if self.do_prefix.isChecked() and self.banner.blocks():
            problem = ("Not while anything is running in the prefix -- see "
                       "above.")
            self.plan = None
        self.caution.setText(problem)
        self._arm()

    def _arm(self):
        self.ok.setEnabled(self.plan is not None and self.arm.isChecked())


class BackupsDialog(SizedDialog):
    """Every backup the manager knows of -- including ones whose prefix is gone
    and ones on a disk that is not plugged in right now."""

    FIT_MIN_WIDTH = 900
    COLUMNS = ["Taken", "Prefix", "Label", "Size", "Where", "Status"]

    def __init__(self, parent, manager, prefix_name=None):
        super().__init__(parent)
        self.manager = manager
        self.setWindowTitle("Backup / Snapshot")
        self.setModal(True)
        ui.apply(self)
        layout = QVBoxLayout(self)
        layout.addWidget(kinds_legend("backup", KEEPING_KINDS))
        layout.addSpacing(6)

        row = QHBoxLayout()
        row.addWidget(QLabel("Prefix"))
        self.filter = QComboBox()
        self.filter.addItem("All prefixes", None)
        for e in manager.reg.entries:
            self.filter.addItem(e["name"], e["name"])
        if prefix_name:
            index = self.filter.findData(prefix_name)
            if index >= 0:
                self.filter.setCurrentIndex(index)
        self.filter.currentIndexChanged.connect(self._reload)
        row.addWidget(self.filter)
        # The copies the table above describes that keep a prefix's state, for
        # the prefix chosen beside them. Clone makes a new prefix, so it is
        # with New prefix in the main window.
        self.backup_button = QPushButton("Back up this prefix…")
        self.backup_button.setToolTip("Back up the prefix chosen beside it.")
        self.backup_button.setProperty("class", "primary")
        self.backup_button.clicked.connect(self._back_up)
        self.snapshots_button = QPushButton("Snapshots…")
        self.snapshots_button.setToolTip(
            "Dated copies of this prefix's preferences, shortcuts and recent files -- "
            "take one before anything risky")
        self.snapshots_button.clicked.connect(self._snapshots)
        for b in (self.backup_button, self.snapshots_button):
            row.addWidget(b)
        row.addStretch(1)
        layout.addLayout(row)

        self.tree = QTreeWidget()
        self.tree.setColumnCount(len(self.COLUMNS))
        self.tree.setHeaderLabels(self.COLUMNS)
        self.tree.setRootIsDecorated(False)
        self.tree.itemSelectionChanged.connect(self._selection_changed)
        layout.addWidget(self.tree, 1)

        self.detail = QLabel("")
        self.detail.setWordWrap(True)
        self.detail.setObjectName("descriptionLabel")
        self.detail.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        self.detail.setTextFormat(Qt.TextFormat.RichText)
        layout.addWidget(self.detail)

        buttons = QHBoxLayout()
        self.restore_button = QPushButton("Restore…")
        self.restore_button.setToolTip(
            "Restore the selected backup over its prefix. What it replaces is kept aside.")
        self.verify_button = QPushButton("Verify")
        self.verify_button.setToolTip("Check the selected backup against its record.")
        self.open_button = QPushButton("Show folder")
        self.open_button.setToolTip("Open the folder holding the selected backup.")
        self.delete_button = QPushButton("Delete")
        self.delete_button.setToolTip("Delete the selected backup. No prefix is touched.")
        close = QPushButton("Close")
        self.restore_button.clicked.connect(self._restore)
        self.verify_button.clicked.connect(self._verify)
        self.open_button.clicked.connect(self._open)
        self.delete_button.clicked.connect(self._delete)
        close.clicked.connect(self.reject)
        for b in (self.restore_button, self.verify_button, self.open_button,
                  self.delete_button):
            buttons.addWidget(b)
        buttons.addStretch(1)
        buttons.addWidget(close)
        layout.addLayout(buttons)
        self._reload()

    def _back_up(self):
        """Back up the chosen prefix. The copy runs from the main window
        under its lock, so this window closes first, as Restore does."""
        entry = self._chosen_entry()
        if entry is None:
            return
        plan = self.manager.plan_backup(entry, parent=self)
        if plan is None:
            return
        self.accept()
        self.manager.run_backup(entry, plan)

    def _chosen_entry(self):
        return self.manager.reg.by_name(self.filter.currentData() or "")

    def _snapshots(self):
        entry = self._chosen_entry()
        if entry is not None:
            self.manager.show_snapshots(entry, parent=self)

    def _reload(self):
        chosen = self.filter.currentData()
        for b in (self.backup_button, self.snapshots_button):
            b.setEnabled(chosen is not None)
        self.backup_button.setToolTip(
            f"A copy of {chosen} kept wherever you choose and never launched: the whole "
            "prefix and its desktop files, Affinity and your settings, or only your settings"
            if chosen else "Choose a prefix to back it up.")
        self.tree.clear()
        for b in backups.listing(chosen):
            status = {"ok": "ok", "partial": "did not finish",
                      "unreachable": "not reachable", "damaged": "damaged"}[b.status]
            row = QTreeWidgetItem([
                b.when, b.prefix_name, b.label or "—",
                probe.human_size(b.bytes) if b.bytes else "—",
                str(b.location), status])
            row.setData(0, Qt.ItemDataRole.UserRole, b)
            self.tree.addTopLevelItem(row)
        for i in range(len(self.COLUMNS)):
            self.tree.resizeColumnToContents(i)
        self._selection_changed()

    WHY_NOT = {
        "partial": "this backup did not finish, so there is no record of what "
                   "it should contain to check it against, and it may be "
                   "missing files. Delete it and back up again.",
        "unreachable": "its folder cannot be reached -- a disk that is not "
                       "plugged in or mounted. Connect it and reopen this list.",
        "damaged": "its record cannot be read, so what it holds is unknown.",
    }

    def selected(self):
        rows = self.tree.selectedItems()
        return rows[0].data(0, Qt.ItemDataRole.UserRole) if rows else None

    def _selection_changed(self):
        b = self.selected()
        self.restore_button.setEnabled(bool(b) and b.status == "ok")
        self.verify_button.setEnabled(bool(b) and b.status == "ok")
        self.open_button.setEnabled(bool(b) and b.path.exists())
        self.delete_button.setEnabled(bool(b) and b.status != "unreachable")
        # A switched-off button says nothing about why, so the reason goes on
        # the button and in the detail line both.
        why = self.WHY_NOT.get(b.status, "") if b else "Choose a backup first."
        for button in (self.restore_button, self.verify_button):
            button.setToolTip(why)
        if not b:
            self.detail.setText("Nothing here yet." if not self.tree.topLevelItemCount()
                                else "Choose a backup.")
            return
        bits = [str(b.path)]
        if b.prefix_path:
            bits.append(f"Of {b.prefix_path}" + (f", on {b.machine}" if b.machine else ""))
        if b.host_files:
            bits.append(f"Includes {len(b.host_files)} desktop file(s) and the "
                        "Affinity document associations.")
        elif b.status == "ok":
            bits.append("The prefix only — no desktop files.")
        if b.prefix_path and b.path.exists():
            disk = backups.describe_location(b.location, b.prefix_path)
            if disk.same_disk:
                bits.append("On the same physical disk as the prefix.")
        bits += b.notes
        if why:
            bits.append(f"<b>Verify and Restore are not available:</b> {why}")
        self.detail.setText("<br>".join(html.escape(x) if not x.startswith("<b>")
                                        else x for x in bits))

    def _restore(self):
        b = self.selected()
        if not b:
            return
        dialog = RestoreBackupDialog(self, b)
        if dialog.exec() != QDialog.DialogCode.Accepted or dialog.plan is None:
            return
        self.accept()
        self.manager.run_restore(dialog.plan)

    def _verify(self):
        b = self.selected()
        if not b:
            return
        QApplication.setOverrideCursor(Qt.CursorShape.WaitCursor)
        try:
            problems = backups.verify(b)
        finally:
            QApplication.restoreOverrideCursor()
        if problems:
            QMessageBox.warning(self, "This backup does not match its record",
                                "\n".join(problems[:10]))
        else:
            QMessageBox.information(
                self, "Verified",
                f"{b.files} files and {probe.human_size(b.bytes)}, as recorded.")

    def _open(self):
        b = self.selected()
        if b:
            opener.open_folder(b.path)

    def _delete(self):
        b = self.selected()
        if not b:
            return
        if not ConfirmDialog.ask(
                self, "Delete this backup",
                f"Permanently delete <b>{b}</b>?<br><br>{b.path}<br>"
                f"{probe.human_size(b.bytes) if b.bytes else ''}<br><br>"
                "There is no undo, and a backup is the thing you would undo "
                "with.", confirm="Delete backup"):
            return
        try:
            backups.remove(b)
        except (backups.BackupError, OSError) as exc:
            QMessageBox.warning(self, "Could not delete it", str(exc))
        self._reload()


class SettingsDialog(SizedDialog):
    FIT_MIN_WIDTH = 620

    """Where prefixes live, and which theme to wear.

    The base directory defaults to ~/.AffinityLinuxManager and is changed here
    rather than demanded on first run -- most people never move it, and an
    install that opens with a directory chooser is an install that gets
    cancelled."""

    def __init__(self, parent):
        super().__init__(parent)
        self.setWindowTitle("Settings")
        self.setModal(True)
        ui.apply(self)

        self._original_base = registry.base_dir()
        self._original_theme = ui.current_theme()
        self.base_changed = False
        self.theme_changed = False

        form = QFormLayout()

        row = QHBoxLayout()
        self.base = QLineEdit(str(self._original_base))
        browse = QPushButton("Browse…")
        browse.setToolTip("Choose the base directory, where new prefixes are made.")
        browse.setObjectName("actionButton")
        browse.clicked.connect(self._browse)
        row.addWidget(self.base, 1)
        row.addWidget(browse)
        holder = QWidget()
        holder.setLayout(row)
        form.addRow("Base directory", holder)

        row3 = QHBoxLayout()
        self._original_backups = backups.default_location()
        self.backup_location = QLineEdit(str(self._original_backups))
        pick_backups = QPushButton("Browse…")
        pick_backups.setToolTip(
            "Choose where backups go unless you pick another folder each time.")
        pick_backups.setObjectName("actionButton")
        pick_backups.clicked.connect(self._pick_backups)
        row3.addWidget(self.backup_location, 1)
        row3.addWidget(pick_backups)
        holder3 = QWidget()
        holder3.setLayout(row3)
        form.addRow("Backup location", holder3)
        backups_note = QLabel(
            "Where 'Back up this prefix' offers first. Any folder can still be chosen for "
            "a single backup. For a backup that survives a disk failing, pick "
            "one on a different physical disk -- the backup dialog says which "
            "ones are.")
        backups_note.setObjectName("descriptionLabel")
        backups_note.setWordWrap(True)
        form.addRow("", backups_note)

        self.theme = QComboBox()
        for name in ui.THEMES:
            self.theme.addItem(ui.DISPLAY_NAMES[name], name)
        self.theme.setCurrentIndex(ui.THEMES.index(self._original_theme))
        form.addRow("Theme", self.theme)

        self.menu_entry = QCheckBox("Show the manager in the application menu")
        self.menu_entry.setChecked(selfentry.exists())
        self.menu_entry.setEnabled(selfentry.exists() or selfupdate.launcher() is not None)
        self.menu_entry.setToolTip(
            "The menu entry opens the manager at once from the copy already "
            "downloaded, then offers any newer version. Available when the "
            "manager was started with its curl command.")
        form.addRow("", self.menu_entry)

        self.reset_layout = QPushButton("Reset Manager Window Layout")
        self.reset_layout.setObjectName("actionButton")
        self.reset_layout.setToolTip(
            "Forget the manager window's size and position, the column widths, "
            "the sizes of its dialogs, the selected prefix and the folders file "
            "choosers open in. Affinity's own layout and everything else are not "
            "changed.")
        self.reset_layout.clicked.connect(self._reset_layout)
        form.addRow("Layout", self.reset_layout)

        note = QLabel(
            f"Prefixes are created as subdirectories of the base directory, "
            f"alongside a '{registry.MANAGER_SUBDIR}' subdirectory holding this "
            "application's data. Changing it moves that data (the list of prefixes, "
            "their logs, snapshots and the sign-in router) to the new folder; "
            "prefixes already managed stay where they are. Themes come from the "
            "AffinityOnLinux installer, so the two match."
        )
        note.setObjectName("descriptionLabel")
        note.setWordWrap(True)

        buttons = QDialogButtonBox(
            QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel
        )
        buttons.accepted.connect(self._accept)
        buttons.rejected.connect(self.reject)

        layout = QVBoxLayout(self)
        layout.addLayout(form)
        layout.addWidget(note)
        layout.addWidget(buttons)

    def _browse(self):
        chosen = QFileDialog.getExistingDirectory(
            self, "Base directory for managed prefixes", self.base.text() or str(Path.home())
        )
        if chosen:
            self.base.setText(chosen)

    def _accept(self):
        typed = self.base.text().strip()
        # Absolute, whatever was typed: a relative path saved as typed meant a
        # different folder for every directory the manager was started from.
        chosen = Path(typed).expanduser().resolve() if typed else registry.DEFAULT_BASE
        if chosen != self._original_base.expanduser().resolve() and not self._change_base(chosen):
            return
        chosen_backups = self.backup_location.text().strip()
        if chosen_backups and Path(chosen_backups).expanduser() != self._original_backups:
            backups.set_default_location(chosen_backups)

        if self.menu_entry.isChecked() != selfentry.exists():
            try:
                if self.menu_entry.isChecked():
                    selfentry.write()
                else:
                    selfentry.remove()
            except (OSError, RuntimeError) as e:
                QMessageBox.warning(self, "Menu entry", str(e))
                return

        theme = self.theme.currentData()
        if theme != self._original_theme:
            ui.set_theme(theme)
            self.theme_changed = True
        self.accept()

    def _change_base(self, chosen: Path) -> bool:
        """Move the manager's data to the new base, after saying so (R44).
        False when nothing was changed."""
        lock = getattr(self.parent(), "lock", None)
        held = lock.held if lock is not None else None
        if held is not None:
            QMessageBox.information(
                self, "Not now",
                f"{held.label} is running in {held.prefix}. Change the base folder when it "
                "has finished.")
            return False
        if QMessageBox.question(
                self, "Change the base folder",
                basemove.plan_text(self._original_base, chosen) + "\n\nChange it?") \
                != QMessageBox.StandardButton.Yes:
            return False
        try:
            notes = basemove.change_base(chosen, old_base=self._original_base)
        except basemove.CannotChangeBase as exc:
            QMessageBox.critical(self, "Cannot use this folder", str(exc))
            return False
        self.base_changed = True
        # The affinity:// entry and its routes follow the router's new place.
        try:
            defaultentry.keep_router()
        except OSError as exc:
            notes.append(f"The sign-in router could not be updated: {exc}")
        if notes:
            QMessageBox.information(self, "Base folder changed", "\n\n".join(notes))
        return True

    def _reset_layout(self):
        reset = getattr(self.parent(), "reset_layout", None)
        if reset is not None:
            reset()
        uistate.reset()
        self._user_sized = False          # or this dialog saves its own size back
        self.reset_layout.setText("Manager Window Layout reset")
        self.reset_layout.setEnabled(False)

    def _pick_backups(self):
        chosen = QFileDialog.getExistingDirectory(
            self, "Default backup location", self.backup_location.text())
        if chosen:
            self.backup_location.setText(chosen)


class AppImageActions:
    """What the state panel's AppImage row offers, for an install made by or
    from an AppImage: upgrading it from a newer AppImage, going back to the
    install kept from the last upgrade, deleting that, pointing at the
    AppImage file again after it was moved, and finishing or undoing an
    interrupted upgrade. Its settings snapshots are the ordinary Snapshots
    dialog -- kept beside the install, but the same thing.

    The slow ones (upgrade, delete, finish) run through the manager's
    operation lock off the UI thread; going back is two renames."""

    def __init__(self, manager, entry):
        self.manager = manager
        self.entry = entry
        self.path = Path(entry["path"]).expanduser()

    def run(self, what: str) -> None:
        {"resume": self._resume, "upgrade": self._upgrade, "download": self._download,
         "switch": self._switch,
         "remove-previous": self._remove_previous, "locate": self._locate,
         "regular": self._make_regular}[what]()

    def _done(self, title, notes, error):
        self.manager.refresh()
        self.manager.state_panel.refresh()
        if error:
            QMessageBox.critical(self.manager, title, error)
        elif notes:
            QMessageBox.information(self.manager, title, "\n".join(notes[:16]))

    def _in_background(self, operation, message, fn, done_title, failed_title):
        name = self.entry["name"]

        def work(_progress):
            return fn(self.path)

        def finished(notes, error):
            self._done(failed_title if error else done_title,
                       notes or ["Nothing was left to do."], str(error) if error else None)

        self.manager._run_task(name, operation, message, work, finished)

    def _resume(self):
        self._in_background("Finish the upgrade", f"Finishing the interrupted upgrade of {self.entry['name']}",
                            appimage.resume, "Done", "Could not finish it")

    def _download(self):
        """Find the newest AppImage where this one's updates are published,
        download it beside the one in use, then offer the upgrade."""
        inst = appimage.inspect(self.path)
        image = inst.image_path if inst else None
        have = inst.image_version if inst else ""
        source = appimagefetch.source_of(image if image is not None and image.is_file() else None)
        QApplication.setOverrideCursor(Qt.CursorShape.WaitCursor)
        try:
            release = appimagefetch.newest(source)
        except appimage.AppImageError as exc:
            QApplication.restoreOverrideCursor()
            QMessageBox.warning(self.manager, "Could not check", str(exc))
            return
        QApplication.restoreOverrideCursor()
        if have and not appimagefetch.is_newer(release, have):
            QMessageBox.information(
                self.manager, "Up to date",
                f"AppImage {release.version} is the newest at {source.page}, and "
                f"{self.entry['name']} came from {have}.")
            return
        folder = appimagefetch.default_folder(image)
        box = QMessageBox(self.manager)
        box.setWindowTitle("Download the newest AppImage")
        box.setText(f"AppImage {release.version} is the newest at {source.page}"
                    + (f"; {self.entry['name']} came from {have}." if have else ".")
                    + f"\n\nDownload {release.name} ({probe.human_size(release.size)}) into "
                    f"{folder}? The AppImage you have is kept. Once it is checked, the "
                    "manager offers the upgrade.")
        get = box.addButton("Download", QMessageBox.ButtonRole.AcceptRole)
        elsewhere = box.addButton("Another folder…", QMessageBox.ButtonRole.ActionRole)
        box.addButton(QMessageBox.StandardButton.Cancel)
        box.setDefaultButton(get)
        box.exec()
        if box.clickedButton() is elsewhere:
            chosen = QFileDialog.getExistingDirectory(self.manager, "Download the AppImage into",
                                                      str(folder))
            if not chosen:
                return
            folder = Path(chosen)
        elif box.clickedButton() is not get:
            return
        name = self.entry["name"]

        def work(progress):
            last = [-1]

            def step(done, total):
                pct = int(done * 100 / total) if total else 0
                if pct != last[0]:              # whole percents, not every megabyte
                    last[0] = pct
                    progress(pct)
            return appimagefetch.download(release, folder, step)

        def finished(path, error):
            if error or path is None:
                QMessageBox.critical(self.manager, "Download failed", str(error or "No file."))
                return
            if QMessageBox.question(
                    self.manager, "Downloaded",
                    f"{path} is downloaded and checked.\n\nUpgrade {name} to it now?",
                    QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
                    QMessageBox.StandardButton.Yes) == QMessageBox.StandardButton.Yes:
                self._upgrade(str(path))

        self.manager._run_task(name, "Download AppImage", f"Downloading AppImage {release.version}",
                               work, finished)

    def _upgrade(self, chosen=None):
        if not chosen:
            found = appimagerun.candidates()
            start = str(found[0]) if found else uistate.start_dir("appimage", Path.home())
            chosen, _ = QFileDialog.getOpenFileName(
                self.manager, "The newer AppImage", start,
                "AppImages (*.AppImage *.appimage);;All files (*)")
            if not chosen:
                return
            uistate.remember_dir("appimage", chosen)
        # Off the UI thread (R37): an AppImage too old to know --manage starts
        # Affinity instead, and the manager froze until that closed.
        def asked(status, error):
            if error:
                QMessageBox.warning(self.manager, "Cannot upgrade from this AppImage", str(error))
            elif isinstance(status, dict):
                self._upgrade_confirm(chosen, status)

        self.manager._run_task(self.entry["name"], "Check AppImage",
                               f"Reading {Path(chosen).name}",
                               lambda _progress: appimagerun.status(chosen, self.path), asked)

    def _upgrade_confirm(self, chosen, status):
        image, inst = status.get("image") or {}, status.get("install") or {}
        relation = status.get("relation")
        text = (f"Upgrade {self.entry['name']} to AppImage {image.get('version')}: "
                f"Affinity {image.get('affinity')}, Wine {image.get('wine')}.\n\n"
                f"It has Affinity {inst.get('affinity') or '?'} now.\n\n"
                "Your settings, presets, fonts and sign-in are saved first and "
                "carried into the upgraded install.")
        current = appimage.inspect(self.path)
        if current is not None and current.kind == appimage.UNPACKED:
            text += (f"\n\nIt is managed as a regular prefix: the upgrade copies the "
                     f"AppImage's Wine {image.get('wine') or ''} in, in place of the one it "
                     "runs on now, and the manager keeps looking after it.").replace("  ", " ")
        if relation == "same":
            text += "\n\nThis is the AppImage the install already came from."
        elif relation == "older":
            text += "\n\nThis AppImage is OLDER than the one the install came from."
        dialog = QDialog(self.manager)
        dialog.setWindowTitle("Upgrade")
        ui.apply(dialog)
        lay = QVBoxLayout(dialog)
        label = QLabel(text)
        label.setWordWrap(True)
        lay.addWidget(label)
        keep = QCheckBox("Keep the current install, so I can go back to it "
                         "(it is renamed, not copied)")
        keep.setChecked(True)
        lay.addWidget(keep)
        if inst.get("previous"):
            note = QLabel("That replaces the install kept from the last upgrade.")
            note.setObjectName("descriptionLabel")
            lay.addWidget(note)
        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Ok
                                   | QDialogButtonBox.StandardButton.Cancel)
        buttons.button(QDialogButtonBox.StandardButton.Ok).setText("Upgrade")
        buttons.accepted.connect(dialog.accept)
        buttons.rejected.connect(dialog.reject)
        lay.addWidget(buttons)
        dialog.setMinimumWidth(520)
        if dialog.exec() != QDialog.DialogCode.Accepted:
            return
        args = [] if keep.isChecked() else ["--discard-previous"]
        name = self.entry["name"]
        self.manager._run_task(
            name, "Upgrade", f"Upgrading {name}",
            lambda progress: appimagerun.manage(
                chosen, self.path, "upgrade", *args,
                progress=lambda pct, _text: progress(int(pct))),
            lambda result, error: self.manager._appimage_finished(
                "Upgraded", (result or {}).get("notes"), error))

    def _switch(self):
        inst = appimage.inspect(self.path)
        prev = inst.previous if inst else None
        if prev is None:
            return
        if QMessageBox.question(
                self.manager, "Go back?",
                f"Use the install with Affinity {prev.affinity or '?'} again?\n\n"
                f"The one in use now (Affinity {inst.affinity or '?'}) is kept as "
                f"{prev.path.name}, so you can switch back the same way.",
                QMessageBox.StandardButton.Ok | QMessageBox.StandardButton.Cancel,
                QMessageBox.StandardButton.Cancel) != QMessageBox.StandardButton.Ok:
            return
        try:
            notes = appimage.switch_to_previous(self.path)
        except (OSError, appimage.AppImageError) as exc:
            self._done("Could not switch", None, str(exc))
            return
        self._done("Switched", notes, None)

    def _remove_previous(self):
        prev = appimage.previous_of(self.path)
        if not ConfirmDialog.ask(
                self.manager, "Delete the kept install?",
                f"{prev}\n\nThis is the way back to the install before the last "
                "upgrade. Deleting it cannot be undone. Your settings snapshots "
                "are kept."):
            return
        self._in_background("Delete the kept install",
                            f"Deleting the install kept from the last upgrade of {self.entry['name']}",
                            appimage.remove_previous, "Deleted", "Could not delete it")

    def _make_regular(self):
        """Hand an install that runs from its AppImage to the manager: the
        recommended Wine linked in, the marker made self-contained, its menu
        entries rewritten to start it on that Wine."""
        name = self.entry["name"]
        try:
            build = setup_catalog.load().recommended_wine()
        except (OSError, setup_catalog.CatalogError) as exc:
            QMessageBox.warning(self.manager, "Cannot do that", f"The catalog could not be read: {exc}")
            return
        activity = liveness.scan(self.path)
        if activity.state != liveness.QUIET:
            QMessageBox.information(self.manager, "Close it first",
                                    f"{activity.summary()}\n\nClose Affinity in {name}, then try again.")
            return
        if QMessageBox.question(
                self.manager, "Manage as a regular prefix?",
                f"{name} runs from its AppImage now, which brings its own Wine and fixes.\n\n"
                f"The manager links {winename.titled(build.id)} into it and from then on installs, "
                "updates and repairs its pieces like any other prefix's; the state panel "
                "then shows what it can update. It no longer needs the AppImage to start, "
                "and its menu entries are rewritten to match.\n\n"
                "Your settings, sign-in, documents and the install kept from the last "
                "upgrade are not touched. Upgrading it later from an AppImage still "
                "works: it copies that AppImage's Wine in, and the manager keeps looking "
                "after it.",
                QMessageBox.StandardButton.Ok | QMessageBox.StandardButton.Cancel,
                QMessageBox.StandardButton.Ok) != QMessageBox.StandardButton.Ok:
            return
        notes: list[str] = []
        recorder = installlog.Recorder(name, "Manage as a regular prefix")

        def work(_progress):
            appimage.make_regular(self.path)
            notes.append("Now managed as a regular prefix.")
            ctx = setup_engine.Context(prefix=self.path, log=notes.append,
                                       options={"base": registry.base_dir()})
            try:
                recorder.outcome(setup_checks.fix(ctx, ["wine"], on_step=recorder.step))
            except setup_engine.InstallError as exc:
                raise RuntimeError(
                    f"It is managed as a regular prefix now, but Wine could not be "
                    f"linked in: {exc}\n\nUse Install on its Wine row to try again.") from exc
            try:
                notes.extend(defaultentry.refresh_entries(name, self.path))
            except (OSError, FileNotFoundError) as exc:
                notes.append(f"Its menu entries could not be rewritten: {exc}")
            return notes

        def finished(result, error):
            recorder.finish(installlog.FAILED if error else installlog.DONE, error)
            self.manager.state_panel.end_run(self.path)
            prefixlog.write(name, "Managed as a regular prefix" + (f"; stopped: {error}" if error else ""))
            self._done("Could not finish" if error else "Managed as a regular prefix",
                       (result or notes)[-12:] + ["Update all now offers whatever else it can update."],
                       str(error) if error else None)

        self.manager._run_task(name, "Manage as a regular prefix",
                               f"Linking {winename.titled(build.id)} into {name}", work, finished)

    def _locate(self):
        found = appimagerun.candidates()
        start = str(found[0]) if found else uistate.start_dir("appimage", Path.home())
        chosen, _ = QFileDialog.getOpenFileName(
            self.manager, "The AppImage that runs this install", start,
            "AppImages (*.AppImage *.appimage);;All files (*)")
        if not chosen:
            return
        uistate.remember_dir("appimage", chosen)
        appimage.remember_image(self.path, chosen)
        self._done("Located", [f"{self.entry['name']} now runs from {chosen}."], None)


class InstallAppImageDialog(SizedDialog):
    """Install Affinity from an AppImage, into a prefix with a name.

    The AppImage carries a finished prefix, so this is a copy rather than an
    installer run. The newest AppImage is downloaded by default (Joshua,
    2026-12-11: "the point of the manager is to make all things easy"); one
    already on disk is the other choice. Two kinds of install, said plainly,
    because they behave differently later."""

    FIT_MIN_WIDTH = 640

    def __init__(self, parent, reg):
        super().__init__(parent)
        self.reg = reg
        self.setWindowTitle("Install from an AppImage")
        self.setModal(True)
        ui.apply(self)
        layout = QVBoxLayout(self)
        form = QFormLayout()

        source = appimagefetch.DEFAULT
        self.download = QRadioButton("Download the newest")
        self.download.setToolTip(f"The newest Affinity on Linux AppImage, from {source.page}")
        self.download_note = QLabel(
            f"From <a href='{source.page}'>Affinity on Linux's releases</a>, about 1.7 GB, "
            f"into {html.escape(str(appimagefetch.default_folder(None)))}; checked against "
            "its published checksum before it is used.")
        self.download_note.setOpenExternalLinks(True)
        self.download_note.setWordWrap(True)
        self.download_note.setObjectName("cardCaption")
        self.have = QRadioButton("One I already have:")
        self.download.setChecked(True)
        self.image = QLineEdit()
        found = appimagerun.candidates()
        if found:
            self.image.setText(str(found[0]))
        self.image.textEdited.connect(lambda _t: self.have.setChecked(True))
        self.image.textChanged.connect(self._update)
        browse = QPushButton("Browse…")
        browse.setToolTip("Choose the Affinity AppImage to install from.")
        browse.clicked.connect(self._browse_image)
        image_box = QVBoxLayout()
        image_box.addWidget(self.download)
        image_box.addWidget(self.download_note)
        image_row = QHBoxLayout()
        image_row.addWidget(self.have)
        image_row.addWidget(self.image, 1)
        image_row.addWidget(browse)
        image_box.addLayout(image_row)
        form.addRow("AppImage", image_box)
        for w in (self.download, self.have):
            w.toggled.connect(self._update)

        self.name = QLineEdit(reg.suggest_name())
        self.name.textChanged.connect(self._update)
        form.addRow("Name", self.name)

        self.in_base = QRadioButton()
        self.elsewhere = QRadioButton("Somewhere else:")
        self.in_base.setChecked(True)
        self.where = QLineEdit(str(Path.home()))
        pick = QPushButton("Choose…")
        pick.setToolTip("Choose the folder the new prefix goes in.")
        pick.clicked.connect(self._browse_folder)
        place = QVBoxLayout()
        place.addWidget(self.in_base)
        other = QHBoxLayout()
        other.addWidget(self.elsewhere)
        other.addWidget(self.where, 1)
        other.addWidget(pick)
        place.addLayout(other)
        form.addRow("Where", place)
        for w in (self.in_base, self.elsewhere):
            w.toggled.connect(self._update)
        self.where.textChanged.connect(self._update)
        layout.addLayout(form)

        self.unpacked = QRadioButton("Self-contained")
        self.linked = QRadioButton("Linked to the AppImage file")
        self.unpacked.setChecked(True)
        for radio, caption in (
                (self.unpacked, "Wine is copied into the prefix (about 0.7 GB more). It "
                                "works like every other prefix here, and the AppImage "
                                "file is not needed again."),
                (self.linked, "Smaller. The AppImage starts it, and starting a newer "
                              "AppImage offers to upgrade it. The file has to stay "
                              "where it is.")):
            layout.addWidget(radio)
            note = QLabel(caption)
            note.setWordWrap(True)
            note.setObjectName("cardCaption")
            note.setContentsMargins(24, 0, 0, 6)
            layout.addWidget(note)
        self.target_label = QLabel("")
        self.target_label.setWordWrap(True)
        self.target_label.setObjectName("descriptionLabel")
        layout.addWidget(self.target_label)

        self.buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Ok
                                        | QDialogButtonBox.StandardButton.Cancel)
        self.buttons.button(QDialogButtonBox.StandardButton.Ok).setText("Install")
        self.buttons.accepted.connect(self.accept)
        self.buttons.rejected.connect(self.reject)
        layout.addWidget(self.buttons)
        self._update()

    def _browse_image(self):
        chosen, _ = QFileDialog.getOpenFileName(
            self, "An Affinity AppImage",
            self.image.text() or uistate.start_dir("appimage", Path.home()),
            "AppImages (*.AppImage *.appimage);;All files (*)")
        if chosen:
            uistate.remember_dir("appimage", chosen)
            self.image.setText(chosen)
            self.have.setChecked(True)
            self._update()

    def _browse_folder(self):
        chosen = QFileDialog.getExistingDirectory(self, "Put the prefix in", self.where.text())
        if chosen:
            self.where.setText(chosen)
            self.elsewhere.setChecked(True)

    def target(self) -> Path:
        parent = registry.base_dir() if self.in_base.isChecked() else \
            Path(self.where.text()).expanduser()
        return parent / registry.dir_name(self.name.text())

    def _update(self, *_):
        self.in_base.setText(f"In the manager's folder: {registry.base_dir()}")
        problem = ""
        name = self.name.text().strip()
        try:
            registry.validate_name(name)
            if self.reg.by_name(name):
                problem = f"A prefix named {name!r} is already managed."
        except registry.InvalidName as exc:
            problem = str(exc)
        target = self.target()
        if not problem and target.exists():
            problem = f"{target} already exists."
        if not problem and self.have.isChecked() and not Path(self.image.text()).expanduser().is_file():
            problem = "Choose the AppImage to install from, or download the newest."
        self.target_label.setText(
            f"<span style='color:#E5484D'>{html.escape(problem)}</span>" if problem
            else f"The prefix will be {html.escape(str(target))}")
        self.buttons.button(QDialogButtonBox.StandardButton.Ok).setEnabled(not problem)

    def chosen(self):
        """(image, or None to download the newest; name; target; self-contained)."""
        image = Path(self.image.text()).expanduser() if self.have.isChecked() else None
        return image, self.name.text().strip(), self.target(), self.unpacked.isChecked()


class ManagerWindow(QMainWindow):
    COLUMNS = ["Name", "Flags", "Affinity", "Wine", "Size", "State", "Path"]
    DEFAULT_SIZE = (1080, 760)

    def __init__(self):
        super().__init__()
        self.reg = registry.Registry()
        self.probe_thread = None
        # One operation at a time, across every prefix. See oplock: two
        # prefixes provisioning at once collide in the shared store and the
        # caches whatever this application believes, so this is a correctness
        # matter and not a preference.
        self.lock = oplock.OperationLock()
        # The release the launcher started, when there is one: that is the number
        # the update bar and the release pages talk about.
        running = (selfupdate.current() or "").lstrip("v") or __version__
        self.setWindowTitle(f"Affinity on Linux Manager {running}")
        self.resize(*self.DEFAULT_SIZE)
        ui.apply(self)
        self._build()
        self._restore_layout()
        self._ensure_manager_dir()
        self.refresh()
        # The watchdog. Every release ought to be explicit and in this file it
        # is, but a worker can die without reaching one, so something has to
        # notice. Two seconds is also what keeps the elapsed time in the caution
        # line moving.
        self._lock_timer = QTimer(self)
        self._lock_timer.setInterval(2000)
        self._lock_timer.timeout.connect(self._lock_tick)
        self._lock_timer.start()
        # After the window is up, so these have something to appear over and
        # the list behind them already shows what they name.
        QTimer.singleShot(0, self._startup_reports)
        QTimer.singleShot(0, self._first_run)
        # The manager's own update check. Only a release started by the launcher
        # has something to compare with; anything else skips it at once.
        self._update = None
        self._restart_pending = False
        self._update_thread = None
        if selfupdate.current() is not None:
            QTimer.singleShot(0, self._start_update_check)
        fetch_failed = selfupdate.fetch_failed()
        if fetch_failed:
            QTimer.singleShot(0, lambda: self._offer_retry(fetch_failed))
        QTimer.singleShot(0, self._check_affinity_release)
        # A window left open for days still asks once a day.
        self._release_timer = QTimer(self)
        self._release_timer.setInterval(60 * 60 * 1000)
        self._release_timer.timeout.connect(self._check_affinity_release)
        self._release_timer.start()
        QTimer.singleShot(0, self._offer_menu_entry)
        self._lock_timer.timeout.connect(self._restart_if_free)
        self._lock_timer.timeout.connect(self._close_if_free)

    # ── the manager's own updates ────────────────────────────────────────────

    def _offer_menu_entry(self):
        """Once. Either answer is remembered; Settings can change it later."""
        if not selfentry.should_offer():
            return
        selfentry.mark_offered()
        answer = QMessageBox.question(
            self, "Add the manager to your menu?",
            "Add Affinity on Linux Manager to your application menu?\n\n"
            "It will open at once from the copy already downloaded, and offer "
            "newer versions when there are any. You can remove it in Settings.")
        if answer != QMessageBox.StandardButton.Yes:
            return
        try:
            selfentry.write()
        except (OSError, RuntimeError) as e:
            QMessageBox.warning(self, "Menu entry", str(e))
            return
        self.status.setText("Added Affinity on Linux Manager to the application menu.")

    def _check_affinity_release(self):
        if not affinityupdate.due():
            return
        running = getattr(self, "_release_thread", None)
        if running is not None and running.isRunning():
            return
        self._release_thread = AffinityReleaseThread()
        self._release_thread.found.connect(lambda _found: self.state_panel.refresh())
        self._release_thread.start()

    def _start_update_check(self):
        self._update_thread = UpdateCheckThread()
        self._update_thread.found.connect(self._offer_update)
        self._update_thread.start()

    def _offer_retry(self, why: str):
        """The launcher could not get the newest copy (a download cut off, a
        hotel Wi-Fi page answering instead) and started the one it had (R39):
        say so, and offer to try again. A newer release found by the update
        check replaces this with its own offer."""
        if self._update is not None:
            return
        self.update_label.setText(
            f"The manager could not get its newest version, so it started the copy it "
            f"already had.\n{why}")
        self.update_label.setWordWrap(True)
        self.update_now.setText("Try again")
        self.update_now.setEnabled(selfupdate.restart_command() is not None)
        for button in self.update_release_buttons:
            button.hide()
        self.update_bar.show()

    def _offer_update(self, release):
        self.update_now.setText("Update and restart")
        for button in self.update_release_buttons:
            button.show()
        self._update = release
        self.update_label.setText(
            f"Version {release.tag.lstrip('v')} of the manager is available "
            f"(this is {selfupdate.current().lstrip('v')}).")
        self.update_now.setEnabled(selfupdate.restart_command() is not None)
        self.update_bar.show()

    def _show_whats_new(self):
        release = self._update
        if release is None:
            return
        box = QMessageBox(self)
        box.setWindowTitle(f"What's new in {release.tag.lstrip('v')}")
        box.setTextFormat(Qt.TextFormat.MarkdownText)
        box.setText(release.notes.strip() or "This release has no notes.")
        page = box.addButton("Open the release page", QMessageBox.ButtonRole.ActionRole) \
            if release.url else None
        box.addButton(QMessageBox.StandardButton.Close)
        box.exec()
        if page is not None and box.clickedButton() is page:
            opener.open_url(release.url)

    def _update_later(self):
        """Asked again at the next start."""
        self.update_bar.hide()

    def _skip_update(self):
        if self._update is not None:
            selfupdate.skip(self._update)
        self.update_bar.hide()

    def _update_and_restart(self):
        """Never in the middle of an operation: an install or a backup cut
        off by a restart is exactly the damage the lock is there to stop."""
        if self.lock.held is not None:
            self._restart_pending = True
            self.update_now.setEnabled(False)
            self.update_label.setText(
                "The manager will update and restart when the current operation finishes.")
            return
        self._restart()

    def _restart_if_free(self):
        if self._restart_pending and self.lock.held is None:
            self._restart_pending = False
            self._restart()

    def _restart(self):
        command = selfupdate.restart_command()
        if command is None:
            return
        self.update_label.setText("Downloading the new version…")
        QApplication.processEvents()
        # The new release takes this process over, pid and all; the lock is
        # given up first so nothing is left claiming to be the old version.
        # exec skips closeEvent, so the layout is saved here.
        self._save_layout()
        singleinstance.release()
        try:
            os.execve(command[0], command, selfupdate.restart_env())
        except OSError as exc:
            singleinstance.acquire(__version__)
            self.update_label.setText(f"Could not restart into the new version: {exc}")
            self.update_now.setEnabled(True)

    # ── the first run ────────────────────────────────────────────────────────

    def _first_run(self):
        """Offer something sensible when the prefix list is empty.

        Once, and then not again: coldstart records that the offer was made, so
        a machine-wide walk does not come back every time somebody forgets
        their last prefix. Nothing here acts on its own either -- an Affinity
        install that predates the manager is somebody's working setup, and the
        manager noticing it is not permission to change it."""
        if self.reg.entries:
            return
        self.status.setText("Looking for Affinity installations…")
        QApplication.setOverrideCursor(Qt.CursorShape.WaitCursor)
        # Painted before the walk, not after it. Both of the lines above only
        # schedule; without this the cursor and the sentence appear when the
        # search that they are there to explain has already finished.
        QApplication.processEvents()
        try:
            situation = coldstart.look(self.reg)
        except OSError as exc:
            self.status.setText(f"Could not search for installations: {exc}")
            return
        finally:
            QApplication.restoreOverrideCursor()

        if situation.state == coldstart.FRESH:
            # Also recorded. Nothing was found, and walking the machine again
            # on every start in case something appears is not a trade worth
            # making -- "Find prefixes" is one click and is what somebody
            # who has just installed Affinity elsewhere would reach for.
            coldstart.mark_asked()
            self.status.setText(
                "No Affinity installation found. 'New prefix' creates one under "
                f"{situation.base}; 'Find prefixes' searches again, and its "
                "'Adopt a folder' takes over one the search did not reach.")
            return
        if situation.state != coldstart.ADOPTABLE:
            return
        self._offer_adoption(situation)

    def _offer_adoption(self, situation):
        # Recorded before the answer, not after: the point is that the offer
        # was made. Whatever the user decides -- including "decide later", and
        # including closing the window -- this must not reappear on the next
        # start, and must not re-arm when the last prefix is forgotten.
        coldstart.mark_asked()
        dialog = FirstRunDialog(self, situation)
        if dialog.exec() != QDialog.DialogCode.Accepted:
            self.status.setText(
                f"{len(situation.installs)} installation(s) found and left alone. "
                "'Find prefixes' offers them again.")
            return
        name = dialog.chosen_name()
        install = dialog.install

        if dialog.choice == dialog.IN_PLACE:
            try:
                coldstart.adopt_in_place(self.reg, install, name)
            except (registry.InvalidName, registry.DuplicateName,
                    registry.PathInUse) as exc:
                QMessageBox.warning(self, "Cannot manage this prefix", str(exc))
                return
            self.refresh()
            self.status.setText(f"{name} is managed where it is: {install['path']}")
            return

        try:
            self._busy_start(f"Moving {install['path']}", 100,
                             prefix=name, operation="Move into the base directory")
        except oplock.InUse as exc:
            self._refuse(exc)
            return
        try:
            entry, notes = coldstart.adopt_by_moving(
                self.reg, install, name, base=situation.base,
                progress=lambda pct: self._busy_step(pct, f"Moving {name} — {pct}%"))
        except (maintenance.NotAPrefix, maintenance.DestinationInUse,
                maintenance.NotEnoughSpace, maintenance.Busy,
                maintenance.CloneFailed, registry.InvalidName,
                registry.DuplicateName, registry.PathInUse) as exc:
            self._busy_done("Move failed")
            QMessageBox.critical(self, "Could not move it", str(exc))
            return
        self._busy_done(f"{name} moved to {entry['path']}")
        desktopentry.refresh_menu()
        self.refresh()
        QMessageBox.information(
            self, "Moved", f"{name} is now at {entry['path']}.\n\n"
            + "\n".join(notes[:10]))

    def copy_settings_selected(self):
        entry = self.selected_entry()
        if entry:
            self.offer_settings_copy(entry)

    def offer_settings_copy(self, entry, preselect=None):
        """Returns True when settings were copied, False when not (refused,
        cancelled, failed)."""
        return bool(self._offer_settings_copy(entry, preselect))

    def _offer_settings_copy(self, entry, preselect=None):
        """Bring settings, workspaces, recents and drive letters into a prefix.

        Refused while Affinity runs in the DESTINATION -- it would overwrite
        what was copied on exit. A running SOURCE is only a caution: reading it
        is harmless, it just may not be the last word."""
        path = Path(entry["path"])
        pids = probe.running_pids(path) if path.exists() else []
        if pids:
            QMessageBox.warning(
                self, "Affinity is running there",
                f"Affinity is running in {entry['name']} (pid {pids[0]}). Close "
                "it first: it would write its own settings over these when it "
                "exits.")
            return

        destination = prefsseed.destination_for(path)
        found = prefsseed.sources(_settings_source_dirs(self.reg), exclude=path)

        dialog = CarrySettingsDialog(self, path, destination, found, preselect=preselect)
        if dialog.exec() != QDialog.DialogCode.Accepted:
            return
        source = dialog.chosen_source()
        if source is None:
            return
        letters = dialog.chosen_letters()
        sign_in_from = dialog.chosen_sign_in()

        try:
            self._busy_start(f"Copying settings into {entry['name']}",
                             prefix=entry["name"], operation="Copy settings")
        except oplock.InUse as exc:
            self._refuse(exc)
            return
        # Asked again now, under the lock: Affinity may have been started
        # while the dialog was open (after an install it opens by itself),
        # and it would write its own settings over the copy when it exits
        # (R67).
        pids = probe.running_pids(path) if path.exists() else []
        if pids:
            self._busy_done("Copying settings not started: Affinity is running there",
                            owner=entry["name"])
            QMessageBox.warning(
                self, "Affinity is running there",
                f"Affinity was started in {entry['name']} (pid {pids[0]}) while this was "
                "open, so nothing was copied: it would write its own settings over "
                "these when it exits. Close it, then use Copy settings… again.")
            return False
        try:
            result = prefsseed.seed(source, destination, mode=dialog.mode())
        except (OSError, ValueError) as exc:
            self._busy_done("Copying settings failed", owner=entry["name"])
            # In REPLACE mode the old settings have already been renamed aside
            # by now, so the prefix has no Settings folder at all and the only
            # copy is under a name the user has never seen.
            aside = prefsseed.aside_of(destination)
            where = (f"\n\nThe settings that were there are at {aside}. "
                     "Rename it back to 'Settings' to undo this."
                     if aside else "")
            QMessageBox.critical(self, "Could not copy the settings",
                                 f"{exc}{where}")
            return False

        drive_notes = []
        if letters:
            try:
                drive_notes = prefsseed.import_drive_letters(path, letters)
            except prefsseed.PrefixNotReady as exc:
                drive_notes = [str(exc)]

        sign_in_note = self._copy_sign_in(sign_in_from, path) if sign_in_from else ""

        prefixlog.write(entry["name"],
                        "Settings copied from %s: %d added, %d replaced, %d kept; "
                        "also %s; drive letters: %s; Canva sign-in: %s"
                        % (source.path, len(result.added), len(result.replaced),
                           len(result.kept), ", ".join(result.extras) or "nothing",
                           "; ".join(drive_notes) or "none",
                           sign_in_note or "not copied"))
        self._busy_done(f"Settings copied into {entry['name']}", owner=entry["name"])

        lines = [f"{len(result.added)} added and {len(result.replaced)} replaced "
                 f"in {destination}."]
        if result.extras:
            lines.append("Also copied: " + ", ".join(result.extras) + ".")
        if result.saved_aside:
            lines.append(f"What was there is kept at {result.saved_aside.name}.")
        if drive_notes:
            lines.append("Drive letters:\n  " + "\n  ".join(drive_notes))
        if sign_in_note:
            lines.append(f"Canva sign-in: {sign_in_note}.")
        QMessageBox.information(self, "Settings copied", "\n\n".join(lines))
        return True

    @staticmethod
    def _copy_sign_in(source_prefix, dest_prefix) -> str:
        """Copy the Canva sign-in; what happened, in a few words. Wine must
        not be running in the destination: the wineserver would write its own
        copy of the registry back over the change when it exits."""
        scan = liveness.scan(dest_prefix)
        if scan.state != liveness.QUIET:
            return f"not copied, because Wine is running there ({scan.summary()})"
        try:
            count = signincopy.copy(source_prefix, dest_prefix)
        except OSError as exc:
            return f"not copied: {exc}"
        return (f"copied from {Path(source_prefix).name}" if count
                else f"{Path(source_prefix).name} is not signed in")

    # ── recovery ─────────────────────────────────────────────────────────────

    def _startup_reports(self):
        """One after the other: a dialog's own event loop would otherwise
        run the next timer while the first box is still up."""
        self._report_interrupted()
        self._offer_resume()

    def _offer_resume(self):
        """An install left unfinished when the manager last closed -- closed
        at a pause, or cut off in the middle of a step -- offered once at
        startup. One at a time: an install holds the lock."""
        for entry in list(self.reg.entries):
            pending = entry.get("install_pending")
            if not isinstance(pending, dict):
                continue
            stopped = pending.get("stopped") if isinstance(pending.get("stopped"), dict) else {}
            paused = stopped.get("reason") == "paused"
            cut = (entry.get("state") == prefixstate.INCOMPLETE
                   and entry.get("operation") == "Install")
            if not (paused or cut):
                continue
            name = entry["name"]
            why = ((f"paused after {stopped['detail']}" if stopped.get("detail") else "paused")
                   if paused else "cut off in the middle of a step when the manager closed")
            box = message_box(
                self, QMessageBox.Icon.Question, "Resume the install",
                f"The install into {name} was {why}.\n\nResume install carries it on from "
                "there, with the choices it was started with. The steps already done are "
                "not done again" + ("." if paused else "; the one that was cut off runs again."))
            resume = box.addButton("Resume install", QMessageBox.ButtonRole.AcceptRole)
            box.addButton("Later", QMessageBox.ButtonRole.RejectRole)
            box.exec()
            if box.clickedButton() is resume:
                self._select_name(name)
                self.fix_components(None)
            return

    def _report_interrupted(self):
        """Say what did not finish, once, at startup.

        Anything still marked working was written by a manager that is gone --
        single-instance checking established that before this window existed --
        so the operation it was tracking cannot still be running. Recovering it
        quietly would be the easy thing and the wrong one: an interrupted
        install leaves a prefix that looks finished, and the only warning
        anybody gets is this."""
        changed = self.reg.recover()
        if not changed:
            return
        self.refresh()
        # An install with its choices saved is offered Resume instead
        # (_offer_resume), which says the same and does something about it.
        changed = [e for e in changed
                   if not (e.get("operation") == "Install"
                           and isinstance(e.get("install_pending"), dict))]
        if not changed:
            return

        blocks = []
        for entry in changed:
            condition = prefixstate.classify(entry["path"], entry=entry)
            lines = [f"<b>{entry['name']}</b> — {condition.detail}"]
            if condition.suggestion:
                lines.append(condition.suggestion)
            tail = self._log_tail(entry)
            if tail:
                lines.append(f"<pre>{tail}</pre>")
            blocks.append("<br>".join(lines))

        box = QMessageBox(self)
        box.setIcon(QMessageBox.Icon.Warning)
        box.setWindowTitle("Unfinished work")
        box.setTextFormat(Qt.TextFormat.RichText)
        box.setText(
            f"{len(changed)} prefix{'es' if len(changed) > 1 else ''} had an "
            "operation running when the manager last closed."
        )
        box.setInformativeText("<br><br>".join(blocks))
        ui.apply(box)
        box.exec()

    @staticmethod
    def _log_tail(entry, limit=1200):
        """What the log said after the operation began.

        log_offset was recorded when it started, so this is the part that
        matters rather than the end of a file that may have scrolled past it.
        Returns nothing when there is no log yet, which is the normal case
        until per-prefix logs exist."""
        path = entry.get("log")
        offset = entry.get("log_offset")
        if not path or offset is None:
            return ""
        try:
            # A log that rotated during the operation is shorter than where it
            # began: what the operation wrote since is the whole of the new one
            # (R55).
            if offset > os.path.getsize(path):
                offset = 0
            with open(path, "r", encoding="utf-8", errors="replace") as f:
                f.seek(offset)
                text = f.read(limit).strip()
        except OSError:
            return ""
        return text

    def _ensure_manager_dir(self):
        """Create <base>/Manager up front so the base directory looks managed
        before anything is installed, and so a base on an unwritable disk fails
        here rather than at the end of an install."""
        try:
            registry.manager_dir().mkdir(parents=True, exist_ok=True)
        except OSError as e:
            QMessageBox.critical(
                self,
                "Cannot use this base directory",
                f"{registry.base_dir()} could not be prepared:\n{e}",
            )

    def open_settings(self):
        dialog = SettingsDialog(self)
        if dialog.exec() != QDialog.DialogCode.Accepted:
            return
        if dialog.base_changed:
            # Entries hold absolute paths, so prefixes registered under the old
            # base keep working; only new ones land under the new one.
            self.reg = registry.Registry()
            self._ensure_manager_dir()
        if dialog.theme_changed:
            self.apply_theme()
        self.refresh()

    def apply_theme(self):
        ui.apply_app(QApplication.instance())
        ui.apply(self)
        self.state_panel.restyle()
        # A dynamic-property selector is resolved when the widget is polished,
        # so a restyle after the fact needs the polish redone by hand.
        for button in self.findChildren(QPushButton):
            if button.property("class"):
                button.style().unpolish(button)
                button.style().polish(button)

    # ── the installer's own shape ────────────────────────────────────────────
    #
    # A top bar, then a content area split left-to-right: grouped cards of
    # stacked full-width actions on the left, the thing being worked on in the
    # middle. The button styles were drawn for exactly this -- #actionButton is
    # a 100px-radius pill with left-aligned text and generous padding, which
    # reads as an oversized lozenge in a toolbar row and as a proper menu button
    # stacked in a card.

    @staticmethod
    def _primary(button):
        """Mark a button as the accent action.

        The theme selects on QPushButton#actionButton[class="primary"], a Qt
        dynamic property rather than an object name. Set before the widget is
        shown, as the installer does; changing it later needs an unpolish and
        polish to take effect."""
        button.setObjectName("actionButton")
        button.setProperty("class", "primary")
        return button

    def _action(self, label, slot, description=None, primary=False):
        button = QPushButton(label)
        button.setObjectName("actionButton")
        button.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        button.setMinimumHeight(44)
        button.clicked.connect(slot)
        if description:
            button.setToolTip(description)
        if primary:
            self._primary(button)
        return button

    def _button_card(self, title, actions):
        """One grouped card of stacked actions, in the installer's vocabulary.

        Built here rather than borrowed: create_button_group is tangled with the
        installer's icon loading and its own label bookkeeping, while the object
        names -- which is what the theme actually styles -- are free to use."""
        card = QFrame()
        card.setObjectName("buttonCard")
        card.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Preferred)
        layout = QVBoxLayout(card)
        layout.setSpacing(10)
        layout.setContentsMargins(16, 16, 16, 16)

        heading = QLabel(title)
        heading.setObjectName("sectionTitle")
        layout.addWidget(heading)

        for button in actions:
            layout.addWidget(button)
        return card

    def report_problem(self, repo, *, entry=SELECTED, title="", what=""):
        """A new issue on one project, with the system and the prefix's
        Affinity and Wine filled in (no paths, no names), and, if he agrees,
        a report file of its logs to drag into it (report_mod). entry is the
        selected prefix unless the caller names one; a named None means no
        prefix, never whichever happens to be selected."""
        project = next((label for label, r, _what in REPORT_PROJECTS if r == repo), repo)
        entry = self.selected_entry() if entry is SELECTED else entry
        # The issue page is public: the error text in its title and body
        # can carry a path with the home folder and user name in it.
        title, what = report_mod.redact(title), report_mod.redact(what)
        dialog = ReportDialog(self, project, entry["name"] if entry else None)
        if dialog.exec() != QDialog.DialogCode.Accepted:
            return
        facts = system_facts()
        path = Path(entry["path"]).expanduser() if entry else None
        if path is not None:
            with contextlib.suppress(Exception):
                info = probe.describe(path)
                facts["Affinity"] = info.get("affinity_version") or ""
                facts["Wine"] = winename.shown(info.get("wine"))
        attached = None
        if dialog.include.isChecked():
            try:
                text = report_mod.gather(facts, path, entry["name"] if entry else None, what=what)
                attached = report_mod.write(text)
            except OSError as exc:
                QMessageBox.warning(self, "Report a problem",
                                    f"The report file could not be written: {exc}\n\n"
                                    "The issue page opens without it.")
        url = report_url(repo, facts, title=title, what=what,
                         attached=attached.name if attached else "")
        if not opener.open_url(url):
            QMessageBox.information(self, "Report a problem",
                                    f"Couldn't open a browser. The address is:\n"
                                    f"https://github.com/{repo}/issues/new")
        if attached is None:
            return
        opener.show_file(attached)
        box = message_box(self, QMessageBox.Icon.Information, "Report a problem",
                          f"The issue page is open in your browser, and the report is "
                          f"selected in the file manager:\n\n{attached}\n\n"
                          "Drag it into the issue's text box, where it says \"Paste, drop, "
                          "or click to add files\", then describe what happened and press "
                          "Create.")
        read = box.addButton("Read the report", QMessageBox.ButtonRole.ActionRole)
        box.addButton(QMessageBox.StandardButton.Close)
        box.exec()
        if box.clickedButton() is read:
            opener.open_url(QUrl.fromLocalFile(str(attached)))

    def open_sponsor_page(self):
        """The Sponsor window: the work, then the way to GitHub Sponsors."""
        SponsorDialog(self).exec()

    def _build(self):
        central = QWidget()
        main_layout = QVBoxLayout(central)
        main_layout.setContentsMargins(0, 0, 0, 0)
        main_layout.setSpacing(0)

        # ── top bar ──────────────────────────────────────────────────────────
        top_bar = QFrame()
        top_bar.setObjectName("topBar")
        top_layout = QHBoxLayout(top_bar)
        top_layout.setContentsMargins(20, 10, 20, 10)

        title = QLabel("Affinity on Linux Manager")
        title.setObjectName("titleLabel")
        top_layout.addWidget(title)
        top_layout.addStretch(1)

        sponsor_button = self._primary(QPushButton("Support the Affinity on Linux Manager project"))
        # The accent style's padding is sized for the 44 px action buttons; in
        # the top bar it clips the text, so it gets the bar's own padding.
        sponsor_button.setStyleSheet("padding: 4px 16px;")
        sponsor_button.setMinimumHeight(30)
        sponsor_button.setToolTip(
            "What jfacemyer has built for Affinity on Linux, and what sponsoring supports")
        sponsor_button.clicked.connect(self.open_sponsor_page)

        report_button = QPushButton("Report a problem")
        report_button.setStyleSheet("padding: 4px 16px;")
        report_button.setMinimumHeight(30)
        report_button.setToolTip("Open a new issue for one of the projects, in your browser. "
                                 "You read it and send it yourself.")
        report_menu = QMenu(report_button)
        for label, repo, what in REPORT_PROJECTS:
            action = report_menu.addAction(label)
            if action is not None:
                action.setToolTip(what)
                action.triggered.connect(lambda _=False, r=repo: self.report_problem(r))
        report_menu.setToolTipsVisible(True)
        report_button.setMenu(report_menu)
        top_layout.addWidget(report_button)
        top_layout.addWidget(sponsor_button)

        settings_button = QPushButton("Settings")
        settings_button.setToolTip(
            "The base directory, the backup location, the theme, the menu entry and the layout.")
        settings_button.setObjectName("zoomButton")
        settings_button.setMinimumHeight(30)
        settings_button.clicked.connect(self.open_settings)
        top_layout.addWidget(settings_button)


        main_layout.addWidget(top_bar)

        # ── a newer release of the manager, when there is one ────────────────
        self.update_bar = QFrame()
        self.update_bar.setObjectName("updateBar")
        update_layout = QHBoxLayout(self.update_bar)
        update_layout.setContentsMargins(20, 6, 20, 6)
        self.update_label = QLabel()
        update_layout.addWidget(self.update_label, 1)
        whats_new = QPushButton("What's new")
        whats_new.setToolTip("This release's notes")
        whats_new.clicked.connect(self._show_whats_new)
        self.update_now = self._primary(QPushButton("Update and restart"))
        self.update_now.setStyleSheet("padding: 4px 16px;")
        self.update_now.setToolTip(
            "Download the new version and restart the manager into it. "
            "Your prefixes and settings are not touched.")
        self.update_now.clicked.connect(self._update_and_restart)
        later = QPushButton("Later")
        later.setToolTip("Hide this until the manager is next started")
        later.clicked.connect(self._update_later)
        skip = QPushButton("Skip this version")
        skip.setToolTip("Do not offer this version again; a later one will be offered")
        skip.clicked.connect(self._skip_update)
        for button in (whats_new, self.update_now, later, skip):
            button.setMinimumHeight(28)
            update_layout.addWidget(button)
        # Shown for a newer release; hidden when the bar says the newest copy
        # could not be fetched (_offer_retry), which has no release to describe.
        self.update_release_buttons = (whats_new, skip)
        self.update_bar.hide()
        main_layout.addWidget(self.update_bar)

        # ── content: cards on the left, the prefixes in the middle ───────────
        content = QWidget()
        content.setObjectName("contentArea")
        content_layout = QHBoxLayout(content)
        content_layout.setSpacing(20)
        content_layout.setContentsMargins(20, 20, 20, 20)

        self.new_button = self._action(
            "New prefix", self.new_prefix,
            "Create a prefix under the base directory and install into it", primary=True)
        self.find_button = self._action(
            "Find prefixes", self.find_installations,
            "Search this machine for Affinity installations already present")
        self.install_appimage_button = self._action(
            "Install from AppImage…", self.install_from_appimage,
            "A new prefix copied out of an Affinity AppImage: a finished install, "
            "with no installer run and no downloads")

        self.launch_button = self._action(
            "Launch", self.launch_selected, "Start Affinity in the selected prefix", primary=True)
        self.commands_button = self._action(
            "Commands", self.show_commands,
            "Every way this prefix can be run -- copy, run, or add to the menu")
        self.signin_button = self._action(
            "Sign-in help…", self.show_sign_in_help,
            "When the Canva sign-in does not come back from the browser: paste its link "
            "for Affinity in this prefix")
        self.default_button = self._action(
            "Make Default", self.make_default_selected,
            "The menu's Affinity entry and double-clicked documents both go to this "
            "prefix. (The Canva sign-in goes to whichever Affinity asked for it.)")
        self.menu_button = self._action(
            "Add to menu", self.toggle_menu_selected,
            "A menu entry named after this prefix, beside the Default one. It "
            "does not take the document types")
        self.copy_settings_button = self._action(
            "Copy settings…", self.copy_settings_selected,
            "Bring preferences, workspaces, recent files and drive letters in "
            "from another prefix. Use after installing, before first launch")
        self.protect_button = self._action(
            "Protect", self.toggle_protection, "Mark this prefix as not deletable")
        self.rename_button = self._action(
            "Rename / Move…", self.rename_selected,
            "Change the prefix's name, and optionally move its folder to match. "
            "Menu entries, launchers, the log, snapshots and the Default follow")
        self.forget_button = self._action(
            "Stop managing", self.forget_selected,
            "Remove from the list. The directory is left alone")
        self.clone_button = self._action(
            "Clone…", self.clone_selected,
            "A second prefix, copied from the selected one, to launch and experiment in. "
            "Not a backup: using it changes it")
        self.backups_button = self._action(
            "Backup / Snapshot…", self.show_backups,
            "Back up or snapshot a prefix; restore, verify or delete backups -- including ones whose "
            "prefix has gone or whose disk is unplugged")
        self.clean_button = self._action(
            "Clean", self.clean_selected,
            "Reclaim space: Wine builds this prefix does not use, downloaded archives, saved-aside copies")
        self.delete_button = self._action(
            "Delete", self.delete_selected, "Permanently delete this prefix")
        self.files_button = self._action(
            "Manager Files…", self.show_manager_files,
            "What the manager keeps outside the prefixes: Wine builds, pieces, downloads, kept "
            "Affinity installers and caches, what each is for, and removing what is not needed")
        self.fonts_button = self._action(
            "Check fonts", self.check_fonts_selected,
            "Register the fonts in the prefix's Fonts folder that are not registered, and "
            "remove registrations left by a different Wine -- the fix for text drawn in the "
            "wrong face")

        self.refresh_button = self._action(
            "Refresh", self.refresh, "Re-read the registry and re-inspect every prefix")
        self.help_button = self._action(
            "Help", lambda: helpwindow.show(self),
            "How to use the manager, what the state panel says, and what to do when "
            "something is wrong (F1)")
        help_key = QShortcut(QKeySequence(QKeySequence.StandardKey.HelpContents), self)
        help_key.activated.connect(lambda: helpwindow.show(self))

        left = QWidget()
        left_layout = QVBoxLayout(left)
        left_layout.setSpacing(16)
        left_layout.setContentsMargins(0, 0, 0, 0)
        left_layout.addWidget(self._button_card(
            "Prefixes", [self.new_button, self.install_appimage_button,
                         self.clone_button, self.find_button]))
        left_layout.addWidget(self._button_card(
            "Selected prefix",
            [self.launch_button, self.menu_button, self.default_button,
             self.protect_button, self.copy_settings_button,
             self.commands_button, self.signin_button]))
        # Backup / Snapshot first in Maintenance: its window holds the
        # copies that keep a prefix's state beside the table that tells them
        # apart from a clone, and backing up is the thing to do before an
        # install.
        left_layout.addWidget(self._button_card(
            "Maintenance",
            [self.backups_button, self.clean_button, self.files_button, self.fonts_button,
             self.rename_button, self.forget_button, self.delete_button]))
        left_layout.addWidget(self._button_card("View", [self.refresh_button, self.help_button]))
        left_layout.addStretch(1)

        left_scroll = QScrollArea()
        left_scroll.setWidgetResizable(True)
        left_scroll.setFrameShape(QFrame.Shape.NoFrame)
        left_scroll.setObjectName("leftScroll")
        left_scroll.setWidget(left)
        left_scroll.setMaximumWidth(340)
        content_layout.addWidget(left_scroll, 2)

        # ── the list, under a status card ────────────────────────────────────
        middle = QWidget()
        middle_layout = QVBoxLayout(middle)
        middle_layout.setSpacing(12)
        middle_layout.setContentsMargins(0, 0, 0, 0)

        status_card = QFrame()
        status_card.setObjectName("statusCard")
        status_layout = QVBoxLayout(status_card)
        status_layout.setContentsMargins(16, 14, 16, 14)
        status_layout.setSpacing(6)

        status_title = QLabel("Managed prefixes")
        status_title.setObjectName("statusTitle")
        status_layout.addWidget(status_title)

        self.base_label = QLabel()
        self.base_label.setObjectName("descriptionLabel")
        self.base_label.setWordWrap(True)
        status_layout.addWidget(self.base_label)

        middle_layout.addWidget(status_card)

        # What is running in the selected prefix, live. Above the list rather
        # than in its Status column: the column is filled by a probe that
        # runs on refresh, and the banner is what says the column is out of
        # date -- when it changes state the list is probed again.
        self.activity_banner = ActivityBanner(self, None)
        self.activity_banner.changed.connect(self._activity_changed)
        middle_layout.addWidget(self.activity_banner)

        self.tree = QTreeWidget()
        self.tree.setColumnCount(len(self.COLUMNS))
        self.tree.setHeaderLabels(self.COLUMNS)
        self.tree.setRootIsDecorated(False)
        self.tree.setAlternatingRowColors(False)
        # Ctrl- and Shift-click choose several, for Delete. Everything else
        # acts on one prefix and is off while more than one is selected.
        self.tree.setSelectionMode(QAbstractItemView.SelectionMode.ExtendedSelection)
        self.tree.itemSelectionChanged.connect(self._selection_changed)
        self.tree.itemDoubleClicked.connect(lambda *_: self.show_commands())
        self.tree.header().setSectionResizeMode(
            len(self.COLUMNS) - 1, QHeaderView.ResizeMode.Stretch
        )
        # Columns the user widened or moved are remembered; until then they
        # fit their contents on every refresh. _auto_sizing tells the two
        # kinds of resize apart, since Qt reports both through one signal.
        self._auto_sizing = False
        self._repopulating = False
        self._first_fill = True
        self.tree.header().sectionResized.connect(self._columns_changed)
        self.tree.header().sectionMoved.connect(self._columns_moved)
        self.tree.itemSelectionChanged.connect(self._remember_selection)

        # Under the list, the selected prefix's components and their state.
        # A splitter, so the user decides how much of each to see; the split
        # is remembered with the rest of the layout.
        self.state_panel = StatePanel(self)
        self.state_panel.fix_requested.connect(self.fix_components)
        self.state_panel.start_requested.connect(self.start_and_check)
        self.state_panel.appimage_requested.connect(self.appimage_action)
        self.state_panel.choice_requested.connect(self.choose_component)
        self.state_panel.pause_requested.connect(self._install_pause)
        self.state_panel.cancel_requested.connect(self._install_cancel)
        self.state_panel.release_requested.connect(self._release_lock)
        self.state_panel.reports = registry.manager_dir() / "startchecks"
        self.state_split = QSplitter(Qt.Orientation.Vertical)
        self.state_split.setChildrenCollapsible(False)
        self.state_split.addWidget(self.tree)
        self.state_split.addWidget(self.state_panel)
        self.state_split.setStretchFactor(0, 1)
        self.state_split.setStretchFactor(1, 2)
        middle_layout.addWidget(self.state_split, 1)

        # The action line: what is happening, and beside it how far along.
        # Determinate where there is something to count, indeterminate where
        # there is not -- a copy can report bytes, a prefix scan cannot, and a
        # bar that sits still reads as a hung application.
        #
        # Built here, but added at the foot of the window: an install running
        # in the state panel reports through the same line the list uses.
        status_row = QWidget()
        status_row_layout = QHBoxLayout(status_row)
        status_row_layout.setContentsMargins(20, 8, 20, 14)
        status_row_layout.setSpacing(12)

        self.status = QLabel("")
        self.status.setObjectName("statusText")
        self.status.setWordWrap(True)
        # Under it, what goes on at the same time: an install's background
        # downloads, while the status line above says which step runs.
        self.background_status = QLabel("")
        self.background_status.setObjectName("statusText")
        self.background_status.setWordWrap(True)
        self.background_status.hide()
        status_lines = QVBoxLayout()
        status_lines.setContentsMargins(0, 0, 0, 0)
        status_lines.setSpacing(2)
        status_lines.addWidget(self.status)
        status_lines.addWidget(self.background_status)
        status_row_layout.addLayout(status_lines, 1)

        self.progress = QProgressBar()
        self.progress.setObjectName("busyBar")
        self.progress.setTextVisible(False)
        self.progress.setFixedWidth(200)
        self.progress.setMaximumHeight(8)
        self.progress.hide()
        status_row_layout.addWidget(self.progress, 0)

        content_layout.addWidget(middle, 3)
        main_layout.addWidget(content, 1)


        # What is holding the lock, and the way out if it is never going to
        # let go. Hidden whenever nothing is running, which is nearly always.
        self.lock_row = QWidget()
        lock_layout = QHBoxLayout(self.lock_row)
        lock_layout.setContentsMargins(20, 10, 20, 0)
        lock_layout.setSpacing(12)
        self.lock_banner = QLabel("")
        self.lock_banner.setObjectName("cautionText")
        self.lock_banner.setWordWrap(True)
        lock_layout.addWidget(self.lock_banner, 1)
        self.lock_release_button = QPushButton("Release")
        self.lock_release_button.setToolTip(
            "Stop waiting for this operation. It does not stop the work.")
        self.lock_release_button.clicked.connect(self._release_lock)
        lock_layout.addWidget(self.lock_release_button, 0)
        self.lock_row.hide()

        # The window's content, then caution, then status.
        shell = QWidget()
        shell_layout = QVBoxLayout(shell)
        shell_layout.setContentsMargins(0, 0, 0, 0)
        shell_layout.setSpacing(0)
        shell_layout.addWidget(central, 1)
        shell_layout.addWidget(self.lock_row, 0)
        shell_layout.addWidget(status_row, 0)
        self.setCentralWidget(shell)

        self._selection_changed()


    # ── busy indication ──────────────────────────────────────────────────────
    #
    # Every action that can take longer than an eyeblink says so. Qt gives an
    # indeterminate bar for free by setting both ends of the range to zero,
    # which animates rather than sitting still, so "working" and "wedged" do
    # not look the same.

    BUSY_BUTTONS = ("new_button", "find_button", "launch_button",
                    "install_appimage_button",
                    "commands_button", "clone_button",
                    "default_button", "menu_button",
                    "copy_settings_button",
                    "backups_button",
                    "clean_button", "fonts_button", "protect_button", "forget_button",
                    "delete_button", "refresh_button", "rename_button")

    def _busy_start(self, message, maximum=0, *, prefix=None, operation=None,
                    alive=None):
        """Begin an operation, or refuse because another one is running.

        Two things happen before any work does. The lock is claimed, which can
        raise oplock.InUse -- callers name a prefix, so callers handle that;
        there is no sensible way to carry on regardless. And the registry
        records that the prefix is working, along with the offset its log had
        reached. If the manager dies from here on, that record is what makes
        the interruption visible at the next startup instead of leaving a
        prefix that merely looks finished.

        `alive` is the watchdog's oracle -- a QThread's isRunning for work that
        outlives this call, None for work that does not, which is read as
        still running for as long as the lock is held."""
        if prefix:
            self.lock.claim(prefix, operation or message, alive=alive)
        self._busy_prefix = prefix
        self._last_step = None
        if prefix:
            label = operation or message
            try:
                offset = prefixlog.begin(prefix, label)
                entry = self.reg.by_name(prefix)
                if entry is not None:
                    entry["log"] = str(prefixlog.path_for(prefix))
                self.reg.set_working(prefix, label, log_offset=offset)
            except (KeyError, OSError) as exc:
                # Never block the work on bookkeeping -- but say so. This used
                # to be a bare pass, and it swallowed the one case that
                # mattered: set_working raises KeyError for a prefix the
                # registry does not know, which was every clone, because the
                # destination was not registered until the copy finished.
                prefixlog.write(prefix, f"Could not record the operation: {exc}")
        self.status.setText(message)
        self.progress.setRange(0, maximum)      # 0,0 == indeterminate
        self.progress.setValue(0)
        self.progress.show()
        self._sync_lock_ui()
        QApplication.processEvents()

    def _busy_step(self, value, message=None):
        """Progress from work running ON the UI thread -- a move, a clean --
        which has to let the window repaint between steps.

        Never connect a signal to this; use _busy_progress. processEvents
        delivers whatever is queued, and from a worker thread that is the next
        progress report, which called this, which processed events again: a
        backup's rsync reports many times a second, the calls nested a
        thousand deep and the manager died of a RecursionError mid-backup.
        The guard is for a caller that gets that wrong anyway."""
        self._show_step(value, message)
        if getattr(self, "_in_step", False):
            return
        self._in_step = True
        try:
            QApplication.processEvents()
        finally:
            self._in_step = False

    def _busy_progress(self, value, message):
        """A slot for progress arriving from a worker thread.

        Already on the event loop, so nothing to process. Written only to
        the prefix log every ten percent -- rsync repeats each percentage
        dozens of times, and the log was getting every one. And it never
        raises: an exception leaving a slot aborts the whole process."""
        try:
            self._show_step(value, message, log=value % 10 == 0)
        except Exception as exc:
            with contextlib.suppress(Exception):
                self.status.setText(f"{message} (progress display failed: {exc})")

    def _show_step(self, value, message=None, log=True):
        if message and message != getattr(self, "_last_step", None):
            self._last_step = message
            self.status.setText(message)
            if log and getattr(self, "_busy_prefix", None):
                prefixlog.write(self._busy_prefix, message)
        if self.progress.maximum():
            self.progress.setValue(value)

    def _busy_done(self, message="", owner=None):
        """End an operation, and give up the lock it took.

        `owner` names the prefix whose lock this is entitled to release, and
        defaults to whatever _busy_prefix says. That default is the dangerous
        one: _busy_prefix is a single piece of window state, so a late
        end_operation arriving from prefix A after the watchdog already swept
        it and prefix B took the lock would release B's claim mid-clone.
        OperationLock.release has the owner check that stops it; it was never
        being given anything to check against."""
        prefix = getattr(self, "_busy_prefix", None)
        if owner is not None and prefix is not None and owner != prefix:
            # Somebody else's operation finished late. Release only what is
            # actually theirs, and leave the current operation alone.
            self.lock.release(owner)
            return
        if prefix:
            # Released first, so that everything downstream -- _sync_lock_ui,
            # and _selection_changed under it -- sees a free lock and re-enables
            # what it disabled.
            self.lock.release(owner or prefix)
            if message:
                prefixlog.write(prefix, message)
            try:
                self.reg.clear_state(prefix)
            except KeyError:
                pass                     # forgotten or renamed while working
            self._busy_prefix = None
        self.progress.hide()
        self.progress.setRange(0, 0)
        if message:
            self.status.setText(message)
        self._sync_lock_ui()

    # ── the lock, as the window shows it ─────────────────────────────────────

    def _sync_lock_ui(self, force=False):
        """Make the window agree with the lock.

        One place decides, and it decides from the lock rather than from who
        called it.

        Nothing happens unless the rendered line would change, or the caller
        says the state did. The watchdog calls this twice a second's worth of
        ticks and _selection_changed is not free -- it re-reads the protection
        flag off the selected entry -- so an idle manager should do no work
        here at all."""
        held = self.lock.held
        line = "" if held is None else "%s on %s (%s)" % (
            held.label, held.prefix, held.elapsed)
        if line == getattr(self, "_lock_shown", None) and not force:
            return
        self._lock_shown = line

        panel = getattr(self, "state_panel", None)
        if panel is not None:
            panel.set_busy(held is not None)

        if held is None:
            self.lock_row.hide()
            for name in self.BUSY_BUTTONS:
                b = getattr(self, name, None)
                if b is not None:
                    b.setEnabled(True)
            self._selection_changed()
            return

        for name in self.BUSY_BUTTONS:
            b = getattr(self, name, None)
            if b is not None:
                b.setEnabled(False)

        text = line + " — other prefixes are unavailable until it finishes."
        self.lock_banner.setText(text)
        if panel is not None and hasattr(panel, "set_install_line"):
            panel.set_install_line(text)
        # While the panel shows the install it carries this line, the clock
        # and Release itself, above the rows where it is seen.
        in_panel = panel is not None and getattr(panel, "installing", lambda: False)()
        if in_panel:
            self.lock_row.hide()
            self.progress.hide()
        else:
            self.lock_row.show()
            self.progress.show()

    def _lock_tick(self):
        """The watchdog, and the clock behind the elapsed time."""
        try:
            self._maybe_offer_carry()
        except Exception as exc:          # a slot: nothing may escape it
            print(f"settings copy check failed: {exc}", file=sys.stderr)
        swept = self.lock.sweep()
        if swept is not None:
            # Nothing released it, and whatever vouched for it says it has
            # stopped. Say so rather than quietly opening the lock: work that
            # ended without reporting a result is exactly the case where the
            # prefix needs looking at.
            note = "%s stopped without reporting a result." % swept.label
            if getattr(self, "_busy_prefix", None) == swept.prefix:
                self._busy_done(note)
            else:
                prefixlog.write(swept.prefix, note)
                self.status.setText("%s — %s" % (swept.prefix, note))
        self._sync_lock_ui()

    def _release_lock(self):
        """The user's way out of a lock nothing is going to release."""
        held = self.lock.held
        if held is None:
            return
        if QMessageBox.question(
            self, "Release this operation",
            f"{held.label} on {held.prefix} has been running for "
            f"{held.elapsed}.\n\n"
            "Releasing tells the manager to stop waiting for it. It does not "
            "stop the work. If that operation is in fact still running, this "
            "lets a second one start alongside it — which is the collision the "
            "lock exists to prevent.\n\n"
            f"Release {held.prefix} anyway?",
            QMessageBox.StandardButton.Ok | QMessageBox.StandardButton.Cancel,
            QMessageBox.StandardButton.Cancel,
        ) != QMessageBox.StandardButton.Ok:
            return
        released = self.lock.release()
        if released is None:
            return                       # finished while the question was up
        prefixlog.write(released.prefix,
                        "%s released by hand after %s." % (released.label,
                                                           released.elapsed))
        if getattr(self, "_busy_prefix", None) == released.prefix:
            self._busy_done("%s released." % released.label)
        else:
            self.status.setText("%s on %s released." % (released.label,
                                                        released.prefix))
            self._sync_lock_ui()

    def _refuse(self, exc):
        """Decline a click, naming what is in the way."""
        QMessageBox.warning(
            self, "Something else is running",
            f"{exc}\n\n"
            "Only one prefix can be worked on at a time: installing into two "
            "at once collides in the shared store, the downloads and wineserver, "
            "whichever prefixes they are.\n\n"
            "Wait for it to finish, or release it from the bar at the foot of "
            "the window if you are certain it has stopped.")

    # ── listing ──────────────────────────────────────────────────────────────

    # ── the layout, remembered ──────────────────────────────────────────────

    def _restore_layout(self):
        geometry = uistate.get_bytes("main-window")
        if geometry is not None:
            self.restoreGeometry(geometry)
            self._keep_on_screen()
        header = uistate.get_bytes("prefix-columns")
        if header is not None:
            self._auto_sizing = True
            self.tree.header().restoreState(header)
            self._auto_sizing = False
        split = uistate.get_bytes("state-split")
        if split is not None:
            self.state_split.restoreState(split)

    def _keep_on_screen(self):
        """A window last closed on a monitor that is gone would open where
        nobody can see it. Qt brings most such windows back by itself; this
        catches the rest."""
        frame = self.frameGeometry()
        if any(s.availableGeometry().intersects(frame) for s in QApplication.screens()):
            return
        screen = QApplication.primaryScreen()
        if screen is not None:
            avail = screen.availableGeometry()
            self.resize(min(self.width(), avail.width()), min(self.height(), avail.height()))
            self.move(avail.center() - self.rect().center())

    def _save_layout(self):
        uistate.put_bytes("main-window", self.saveGeometry())
        uistate.put_bytes("state-split", self.state_split.saveState())

    def reset_layout(self):
        """Settings' "Reset Manager Window Layout": back to how a first start looks."""
        uistate.reset()
        self.showNormal()
        self.resize(*self.DEFAULT_SIZE)
        third = self.state_split.height() // 3
        self.state_split.setSizes([third, self.state_split.height() - third])
        header = self.tree.header()
        self._auto_sizing = True
        for logical in range(header.count()):
            header.moveSection(header.visualIndex(logical), logical)
        self._auto_sizing = False
        self._fit_columns()

    def _fit_columns(self):
        if uistate.get("prefix-columns"):
            return
        self._auto_sizing = True
        for i in range(len(self.COLUMNS) - 1):
            self.tree.resizeColumnToContents(i)
        self._auto_sizing = False

    def _columns_changed(self, logical, *_):
        # The last column stretches with the window, so its width is not a
        # choice anyone made.
        if self._auto_sizing or logical == len(self.COLUMNS) - 1:
            return
        uistate.put_bytes("prefix-columns", self.tree.header().saveState())

    def _columns_moved(self, *_):
        if not self._auto_sizing:
            uistate.put_bytes("prefix-columns", self.tree.header().saveState())

    def _remember_selection(self):
        if self._repopulating:
            return
        entry = self.selected_entry()
        if entry is not None:
            uistate.put("selected-prefix", entry["name"])

    def closeEvent(self, event):
        if not self._close_install(event):
            return
        if not self._close_operation(event):
            return
        self._save_layout()
        super().closeEvent(event)

    def _close_operation(self, event) -> bool:
        """Any other operation running when the window is closed (a backup, a
        restore, a clone, Update Affinity, Change Wine, Update/Repair, Start
        and check): quitting at once stopped it mid-step (R60). Ask, and close
        when it has finished. False while the close waits, or was called off."""
        held = self.lock.held
        if held is None or getattr(self, "_install_run", None):
            return True
        event.ignore()
        if getattr(self, "_close_when_free", False):
            return False                        # already on its way
        box = message_box(
            self, QMessageBox.Icon.Question, "Something is running",
            f"{held.label} is running in {held.prefix}.\n\nClosing now would stop it part "
            "way, which can leave that prefix half changed. The manager can close as "
            "soon as it has finished.")
        go = box.addButton("Close when it finishes", QMessageBox.ButtonRole.AcceptRole)
        box.addButton("Keep working", QMessageBox.ButtonRole.RejectRole)
        box.setDefaultButton(go)
        box.exec()
        if box.clickedButton() is not go:
            return False
        if self.lock.held is None:              # it finished while the box was open
            event.accept()
            return True
        self._close_when_free = True
        self.status.setText(f"Closing once {held.label} finishes…")
        return False

    def _close_if_free(self):
        """The lock timer: close once the operation the close waited for is
        done and nothing it reported is still on screen."""
        if (getattr(self, "_close_when_free", False) and self.lock.held is None
                and QApplication.activeModalWidget() is None):
            self._close_when_free = False
            self.close()

    def _close_install(self, event) -> bool:
        """An install running when the window is closed: pause it, and close
        at the pause, so the next session can resume it. False while the
        close waits for the pause, or was called off."""
        run = getattr(self, "_install_run", None)
        if not run:
            return True
        name = run["name"]
        if not run.get("at_pause"):
            event.ignore()
            if run.get("close_when_paused"):
                return False                    # already on its way
            step = run.get("title") or "the current step"
            box = message_box(
                self, QMessageBox.Icon.Question, "An install is running",
                f"Affinity is being installed into {name}.\n\nPause and close: the "
                f"manager closes as soon as {step} finishes (a download stops at "
                "once). Next time, Resume install carries on from there, with the "
                "same choices.")
            go = box.addButton("Pause and close", QMessageBox.ButtonRole.AcceptRole)
            box.addButton("Keep working", QMessageBox.ButtonRole.RejectRole)
            box.setDefaultButton(go)
            box.exec()
            if box.clickedButton() is not go or getattr(self, "_install_run", None) is not run:
                return False
            run["close_when_paused"] = True
            if not run["control"].pause_asked:
                run["control"].pause()
                prefixlog.write(name, "Pause asked for, to close the manager")
            self.state_panel.set_install_state(statepanel_mod.PAUSING, run["title"])
            self.status.setText(f"Closing once {step} finishes…")
            return False
        if not run.get("close_when_paused"):
            box = message_box(
                self, QMessageBox.Icon.Question, "The install is paused",
                f"The install into {name} is paused. Close the manager anyway?\n\n"
                "Next time, Resume install carries it on from here.")
            go = box.addButton("Close", QMessageBox.ButtonRole.AcceptRole)
            box.addButton("Keep open", QMessageBox.ButtonRole.RejectRole)
            box.setDefaultButton(go)
            box.exec()
            if box.clickedButton() is not go:
                event.ignore()
                return False
        self._shelve_install(run)
        return True

    def _shelve_install(self, run):
        """Close at a pause: record the install as paused (not interrupted),
        end the worker waiting at the pause, and give the prefix back."""
        name = run["name"]
        self._install_run = None
        thread = getattr(self, "_task_thread", None)
        if thread is not None:
            # Its end is not a cancel: nothing should report it as one.
            with contextlib.suppress(TypeError, RuntimeError):
                thread.done.disconnect()
        run["recorder"].finish(installlog.PAUSED)
        with contextlib.suppress(KeyError, OSError):
            self.reg.set_install_stopped(name, "paused", run.get("title", ""))
        run["control"].cancel()             # wakes the worker at its pause; it ends there
        if thread is not None:
            thread.wait(10000)
        prefixlog.write(name, "Manager closed with the install paused"
                        + (f" after {run['title']}" if run.get("title") else "")
                        + "; Resume install carries it on")
        self.lock.release(name)
        with contextlib.suppress(KeyError):
            self.reg.clear_state(name)

    def refresh(self):
        self.base_label.setText(
            f"Base directory: {registry.base_dir()} "
            f"(metadata in {registry.MANAGER_SUBDIR}/)"
        )
        self.reg.load()
        # The sign-in router reads every prefix's launch command from its
        # routes: added, renamed, moved and removed prefixes follow here. And a
        # router that is gone, or older than this manager's, is put back.
        with contextlib.suppress(OSError):
            defaultentry.keep_router()
        # The selection survives a refresh. On the first one it is the prefix
        # that was selected when the manager last closed.
        keep = {item.data(0, Qt.ItemDataRole.UserRole) for item in self.tree.selectedItems()}
        if self._first_fill:
            self._first_fill = False
            saved = uistate.get("selected-prefix")
            keep = {saved} if isinstance(saved, str) else set()
        self._repopulating = True
        self.tree.clear()
        self._repopulating = False
        if not self.reg.entries:
            self.status.setText(
                "Nothing managed yet. 'New prefix' creates one under the base "
                "directory and installs into it; 'Find prefixes' takes over an "
                "install you already have, wherever it is, such as ~/.AffinityLinux."
            )
            self._selection_changed()
            return
        default = defaultentry.current()
        for entry in self.reg.entries:
            flags = self._flags(entry, default)
            item = QTreeWidgetItem(
                [
                    entry["name"],
                    flags,
                    "…",
                    "…",
                    "…",
                    "checking…",
                    entry["path"],
                ]
            )
            item.setData(0, Qt.ItemDataRole.UserRole, entry["name"])
            self.tree.addTopLevelItem(item)
            if entry["name"] in keep:
                item.setSelected(True)
        self._fit_columns()

        self.refresh_button.setEnabled(False)
        # A probe still running from a refresh moments ago (two clicks, or
        # start-up after an interrupted operation) is replaced, not freed:
        # dropping the last reference to a running QThread aborts the manager
        # (R59). Its rows are out of date, so it no longer reports.
        previous = self.probe_thread
        if previous is not None and previous.isRunning():
            try:
                previous.done.disconnect(self._probed)
            except TypeError:
                pass
        self.probe_thread = ProbeThread(self.reg.entries)
        self.probe_thread.done.connect(self._probed)
        keep_until_finished(self.probe_thread)
        self.probe_thread.start()

    @staticmethod
    def _flags(entry, default):
        return ", ".join(f for f, on in (
            ("Default", entry["name"] == default),
            ("in menu", defaultentry.has_menu_entry(entry["name"])),
            ("locked", registry.is_protected(entry))) if on)

    def refresh_rows(self, *names):
        """Read these prefixes again and update their rows only: after an
        install, an update or any other operation on them. The rest of the
        list is left as it is, so nothing else is walked for its size again."""
        self.reg.load()
        entries = [e for e in (self.reg.by_name(n) for n in names) if e is not None]
        if not entries:
            return
        default = defaultentry.current()
        wanted = {e["name"]: e for e in entries}
        for i in range(self.tree.topLevelItemCount()):
            item = self.tree.topLevelItem(i)
            entry = wanted.get(item.data(0, Qt.ItemDataRole.UserRole)) if item is not None else None
            if item is not None and entry is not None:
                item.setText(1, self._flags(entry, default))
        thread = ProbeThread(entries)
        thread.done.connect(self._probed)
        keep_until_finished(thread)
        thread.start()

    def _probed(self, rows):
        self.refresh_button.setEnabled(True)
        by_name = {entry["name"]: info for entry, info in rows}
        restored = [name for name, info in by_name.items() if info.get("renderer_restored")]
        for name in restored:
            prefixlog.write(name, "Wine's renderer setting was missing (OpenGL); set it to Vulkan again")
        if restored:
            self.status.setText(
                "Wine's renderer was set back to Vulkan in " + ", ".join(restored)
                + ": the setting was missing, so Affinity drew with OpenGL.")
        for i in range(self.tree.topLevelItemCount()):
            item = self.tree.topLevelItem(i)
            info = by_name.get(item.data(0, Qt.ItemDataRole.UserRole))
            if not info:
                continue
            # One place decides what condition a prefix is in -- prefixstate --
            # so the badge, the tooltip, whether buttons are enabled and what
            # the recovery message says can never disagree with each other.
            # This used to be four hand-written strings that knew nothing about
            # an operation having been interrupted.
            item.setText(2, info["affinity_version"] or "—")
            item.setText(3, winename.shown(info["wine"]) or "—")
            item.setText(4, probe.human_size(info["size"]) if info["exists"] else "—")
            item.setData(4, Qt.ItemDataRole.UserRole, info)
            self._show_condition(item, info)
        self._fit_columns()
        self._selection_changed()

    def _show_condition(self, item, info):
        entry = self.reg.by_name(item.data(0, Qt.ItemDataRole.UserRole)) or {}
        condition = prefixstate.classify(info["path"], entry=entry, facts=info)
        item.setText(5, condition.label)
        item.setData(5, Qt.ItemDataRole.UserRole, condition.name)

        tip = condition.detail
        if condition.suggestion:
            tip = f"{tip}\n\n{condition.suggestion}"
        # A prefix that could not be read reports as though it were not
        # there, which is a different problem with a different fix. Say
        # which it was.
        if info.get("unreadable"):
            tip = (f"{tip}\n\nThis prefix could not be read: "
                   f"{info['unreadable']}")
        for column in range(len(self.COLUMNS)):
            item.setToolTip(column, tip)

    # ── selection ────────────────────────────────────────────────────────────

    def selected_entry(self):
        """The one selected prefix -- None when none, or when several are.

        None for several on purpose: every action but Delete is about one
        prefix, and each already does nothing without one. Quietly acting on
        whichever row Qt lists first would be launching, cloning or backing
        up a prefix the user did not single out."""
        entries = self.selected_entries()
        return entries[0] if len(entries) == 1 else None

    def selected_entries(self):
        out = []
        for item in self.tree.selectedItems():
            entry = self.reg.by_name(item.data(0, Qt.ItemDataRole.UserRole))
            if entry is not None:
                out.append(entry)
        return out

    def _selection_changed(self):
        # Nothing in this list is actionable while an operation holds the
        # lock. The check lives here as well as in _sync_lock_ui because
        # refresh() calls this, and a refresh during a clone would otherwise
        # hand the buttons back mid-operation.
        if self.lock.held is not None:
            for name in self.BUSY_BUTTONS:
                b = getattr(self, name, None)
                if b is not None:
                    b.setEnabled(False)
            return
        entry = self.selected_entry()
        self._follow_selection(entry)
        if entry is None:
            self.state_panel.show_prefix(None, None)
        elif self.state_panel._prefix != Path(entry["path"]):
            self.state_panel.show_prefix(entry["name"], entry["path"])
        if entry is not None:
            self.state_panel.set_resumable(registry.install_pending(entry) is not None)
        for b in (
            self.launch_button,
            self.forget_button,
            self.commands_button,
            self.signin_button,
            self.copy_settings_button,
            self.protect_button,
            self.rename_button,
            self.delete_button,
            # Clone and Clean act on the selection too, and refresh() rebuilds
            # the tree without restoring it -- so these were clickable with
            # nothing selected and did nothing at all when clicked.
            self.clone_button,
            self.clean_button,
            self.fonts_button,
            self.default_button,
            self.menu_button,
        ):
            b.setEnabled(entry is not None)
        several = len(self.selected_entries())
        self.delete_button.setText(f"Delete {several}…" if several > 1 else "Delete")
        if several > 1:
            self.delete_button.setEnabled(True)
            self.status.setText(f"{several} prefixes selected — only Delete acts "
                                "on more than one.")
        if entry is None:
            self.protect_button.setText("Protect")
            return
        locked = registry.is_protected(entry)
        self.protect_button.setText("Unprotect" if locked else "Protect")
        self.menu_button.setText("Remove from menu"
                                 if defaultentry.has_menu_entry(entry["name"]) else "Add to menu")
        # Left enabled while locked so the refusal can explain itself, rather
        # than a greyed button leaving the user guessing why.
        self.delete_button.setEnabled(True)

    def _follow_selection(self, entry):
        path = Path(entry["path"]).expanduser() if entry else None
        if path is not None and not path.exists():
            path = None
        if path != self.activity_banner.prefix:
            self.activity_banner.set_prefix(path, name=entry["name"] if entry else None)

    def _activity_changed(self, state):
        """Bring the selected row's Status into line with the banner.

        Not a refresh: that rebuilds the list and loses the selection, and
        re-measures every prefix. The row keeps the facts its last probe
        found; only whether Affinity is running is replaced, and prefixstate
        classifies again from those -- the same one place as always."""
        try:
            items = self.tree.selectedItems()
            if len(items) != 1 or self.activity_banner.prefix is None:
                return              # the banner follows one prefix, or none
            item = items[0]
            info = item.data(4, Qt.ItemDataRole.UserRole)
            if not info:
                return
            pids = self.activity_banner.activity.running_pids
            facts = dict(info, running=bool(pids), pids=pids)
            item.setData(4, Qt.ItemDataRole.UserRole, facts)
            self._show_condition(item, facts)
        except Exception as exc:                # a slot must never raise
            self.status.setText(f"Could not update the status: {exc}")

    # ── actions ──────────────────────────────────────────────────────────────

    def new_prefix(self):
        """New prefix: name it (and, under Options, choose the Wine build, the
        Affinity installer, the Help window and a settings source), then the
        manager installs everything into it with its own steps (step 5)."""
        dialog = NewPrefixDialog(self, self.reg)
        if dialog.exec() != QDialog.DialogCode.Accepted or not dialog.result_entry:
            return
        entry = dialog.result_entry
        carry = dialog.carry_from()
        if carry is not None:
            self.reg.set_carry(entry["name"], carry)
            prefixlog.write(entry["name"], f"Settings copy chosen at creation: from {carry}")
        options, skip = dialog.install_options()
        self.refresh()
        self._select_name(entry["name"])
        self.install_prefix(entry["name"], options, skip)

    def _select_name(self, name):
        for i in range(self.tree.topLevelItemCount()):
            item = self.tree.topLevelItem(i)
            if item is not None:
                item.setSelected(item.data(0, Qt.ItemDataRole.UserRole) == name)

    def install_prefix(self, name, options, skip):
        """Run (or resume) a new prefix's install: every step in order, each
        row of the state panel turning OK as it finishes. Stops at the first
        failure and keeps the prefix; Retry carries on from there. Pause and
        Cancel (the panel's, in install mode) act between steps."""
        entry = self.reg.by_name(name)
        if entry is None:
            return
        path = Path(entry["path"]).expanduser()
        # A pending install from before (stopped, paused, interrupted): this
        # run carries it on.
        resumed = isinstance(entry.get("install_pending"), dict)
        # Kept on the entry until the install finishes: Resume install, even
        # in a later session, carries on with these choices (fix_components).
        self.reg.set_install_pending(name, options, skip)
        notes: list[str] = []
        # Parented to the window, so a question from a step (an Affinity
        # installer the manager does not list, say) comes up over it rather
        # than wherever the desktop puts an orphan box; freed in _installed.
        asker, steps = Asker(self), StepSignal(self)
        control = InstallControl(on_paused=steps.paused.emit)
        self._install_signals = (asker, steps)      # alive while the worker uses them
        self._install_run = {"name": name, "path": path, "control": control, "title": ""}
        steps.step.connect(lambda key, title, what: self._install_step(name, key, title, what))
        steps.note.connect(self.state_panel.set_banner)
        steps.log.connect(lambda line: self._install_log(line))
        steps.activity.connect(lambda word, pct: self._install_activity(word, pct))
        steps.paused.connect(lambda paused: self._install_paused(paused))
        steps.background.connect(lambda text: self._show_background(text))

        def log(line):
            notes.append(line)
            steps.log.emit(line)

        recorder = installlog.Recorder(name, "Install (resumed)" if resumed else "Install")
        self._install_run["recorder"] = recorder

        def on_step(comp, what):
            recorder.step(comp, what)
            steps.step.emit(comp.key, comp.title, what)

        def work(progress):
            ctx = setup_engine.Context(prefix=path, log=log, ask=asker.ask,
                                       note=steps.note.emit, cancelled=control.cancelled,
                                       checkpoint=control.checkpoint,
                                       activity=steps.activity.emit,
                                       background=steps.background.emit,
                                       options={"base": registry.base_dir(), "prefetch": True,
                                                **options})
            try:
                return setup_checks.install_new(ctx, skip=skip, on_step=on_step)
            except setup_engine.Cancelled:
                return INSTALL_CANCELLED
            except setup_engine.InstallError as exc:
                raise RuntimeError(str(exc)) from exc

        self.state_panel.begin_install(path, skip)
        def finished(done, error):
            cancelled = done == INSTALL_CANCELLED
            recorder.outcome(done)
            recorder.finish(installlog.CANCELLED if cancelled else
                            installlog.FAILED if error else installlog.DONE, error)
            self._installed(name, options, skip, notes, error, cancelled=cancelled)

        self._run_task(name, "Install", f"Installing into {name}", work, finished)
        self.progress.setRange(0, 0)         # the panel has the real bar
        self._restatus(name)

    def _install_step(self, name, key, title, what):
        run = getattr(self, "_install_run", None) or {}
        if what == "start":
            run["title"] = title
            # The step itself says when Affinity's setup window opens (after
            # its download), through the note signal.
            self._show_step(0, f"Installing into {name}: {title}…")
            self.state_panel.install_step(key, "Installing")
        elif what == "check":
            self.state_panel.install_activity("Checking")
        else:
            self._show_step(0, f"Installing into {name}: {title} "
                            + ("left out (optional)" if what == "skipped" else "done"))
            self.state_panel.set_banner("")
            self.state_panel.install_step(None)
            self.state_panel.refresh()

    def _show_background(self, text):
        """The second status line: what downloads beside the running step."""
        self.background_status.setText(text)
        self.background_status.setVisible(bool(text))

    def _install_log(self, line):
        word = install_activity(line)
        if word:
            self.state_panel.install_activity(word)

    def _install_activity(self, word, pct):
        self.state_panel.install_activity(word, pct)

    def _install_pause(self):
        """Pause, or Resume when paused: the panel's one button."""
        run = getattr(self, "_install_run", None)
        if not run:
            return
        control = run["control"]
        if control.pause_asked:
            run.pop("close_when_paused", None)      # Resume calls a pending close off
            control.resume()
            self.state_panel.set_install_state(statepanel_mod.RUNNING)
        else:
            control.pause()
            self.state_panel.set_install_state(statepanel_mod.PAUSING, run["title"])
            prefixlog.write(run["name"], "Pause asked for; it takes effect after the current step")

    def _install_paused(self, paused):
        """The worker reached the pause (True), or left it (False)."""
        run = getattr(self, "_install_run", None)
        if not run:
            return
        with contextlib.suppress(KeyError, OSError):
            self.reg.set_paused(run["name"], paused)
        run["at_pause"] = paused
        if paused and run.get("close_when_paused"):
            QTimer.singleShot(0, self.close)        # the close asked for, now it can
        if paused:
            self.state_panel.install_step(None)
            self.state_panel.set_install_state(statepanel_mod.PAUSED, run["title"])
            prefixlog.write(run["name"], "Install paused")
            self.status.setText(f"Install into {run['name']} paused")
        elif not run["control"].cancel_asked:
            self.state_panel.set_install_state(statepanel_mod.RUNNING)
            prefixlog.write(run["name"], "Install resumed")
        self._restatus(run["name"])

    def _install_cancel(self):
        run = getattr(self, "_install_run", None)
        if not run or run["control"].cancel_asked:
            return
        if QMessageBox.question(
                self, "Cancel the install",
                f"Stop installing into {run['name']}?\n\n"
                "A download stops at once. Any other step finishes first: stopping "
                "Wine's setup halfway can leave the prefix broken.\n\n"
                "The prefix is kept. Update all carries the install on later, from "
                "where it stopped; or remove the prefix.",
                QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
                QMessageBox.StandardButton.No) != QMessageBox.StandardButton.Yes:
            return
        if not getattr(self, "_install_run", None):
            return                          # finished while the question was up
        run["control"].cancel()
        self.state_panel.set_install_state(statepanel_mod.CANCELLING, run["title"])
        prefixlog.write(run["name"], "Cancel asked for")

    def _restatus(self, name):
        """The list's status for one prefix, again, from the facts its row
        already has: the operation's state changed, not the disk."""
        with contextlib.suppress(Exception):
            entry = self.reg.by_name(name)
            if entry is None:
                return
            for i in range(self.tree.topLevelItemCount()):
                item = self.tree.topLevelItem(i)
                if item is not None and item.data(0, Qt.ItemDataRole.UserRole) == name:
                    info = item.data(4, Qt.ItemDataRole.UserRole)
                    if info:
                        self._show_condition(item, info)

    def _installed(self, name, options, skip, notes, error, *, cancelled=False):
        for obj in getattr(self, "_install_signals", ()):
            obj.deleteLater()
        self._install_signals = ()
        run = getattr(self, "_install_run", None) or {}
        step = run.get("title") or ""
        self._install_run = None
        self.state_panel.set_banner("")
        self.state_panel.end_install()
        self._show_background("")
        prefixlog.write(name, "Install: " + ("; ".join(notes) or "nothing to do")
                        + ("; cancelled" if cancelled else f"; stopped: {error}" if error
                           else "; finished"))
        if cancelled or error:
            with contextlib.suppress(KeyError, OSError):
                self.reg.set_install_stopped(name, "cancelled" if cancelled else "failed",
                                             "" if cancelled else str(error))
        self._restatus(name)
        if cancelled:
            self.status.setText(f"Install into {name} cancelled. The prefix is kept: Update "
                                "all carries the install on, or remove the prefix.")
            return
        if error:
            box = message_box(self, QMessageBox.Icon.Warning, "Install not finished",
                              f"{error}\n\nThe prefix is kept. Retry carries on where it "
                              "stopped; the steps already done are not done again.")
            retry = box.addButton("Retry", QMessageBox.ButtonRole.AcceptRole)
            remove = box.addButton("Remove this prefix…", QMessageBox.ButtonRole.DestructiveRole)
            report = box.addButton("Report this…", QMessageBox.ButtonRole.ActionRole)
            report.setToolTip("Open an issue about it, with this prefix's logs to attach")
            box.addButton(QMessageBox.StandardButton.Close)
            box.exec()
            if box.clickedButton() is retry:
                self.install_prefix(name, options, skip)
            elif box.clickedButton() is remove:
                self._select_name(name)
                self.delete_selected()
            elif box.clickedButton() is report:
                path = run.get("path")
                self.report_problem(report_mod.manager_repo(selfupdate.repo()),
                                    entry=self.reg.by_name(name) or (
                                        {"name": name, "path": str(path)} if path else None),
                                    title=f"Install stopped{' at ' + step if step else ''}: "
                                          f"{str(error)[:80]}",
                                    what=f"Installing into a new prefix stopped: {error}")
            return
        with contextlib.suppress(KeyError):     # renamed or forgotten meanwhile
            self.reg.set_install_pending(name, None)
        self.state_panel.set_resumable(False)
        self._restatus(name)
        self._default_after_install(name, options)
        self._maybe_offer_carry()            # settings go in before Affinity first starts
        box = message_box(self, QMessageBox.Icon.Information, "Affinity is installed",
                          f"{name} is ready. Start and check starts Affinity there and "
                          "reports what it really uses (GPU, Vulkan, the loader).\n\n"
                          "Affinity then asks you to sign in with a free Canva account. "
                          "Until that is done, the Canva sign-in row in the state panel "
                          "says Not signed in, and its Sign in button shows how.")
        start = box.addButton("Start and check", QMessageBox.ButtonRole.AcceptRole)
        box.addButton(QMessageBox.StandardButton.Close)
        box.exec()
        if box.clickedButton() is start:
            self._select_name(name)
            self.start_and_check()

    def _default_after_install(self, name, options):
        """New prefix's "Make it the Default" (on unless unchecked): the new
        prefix becomes the Default, as Make Default does, and an entry somebody
        else wrote is set aside. Unchecked, the Default is left alone and only
        the Canva sign-in link is set up. An install started by a manager
        without the box keeps the rule it had: the Default only when there is
        none (_default_if_none)."""
        choice = (options or {}).get("make_default")
        if choice is None:
            self._default_if_none(name)
            return
        entry = self.reg.by_name(name)
        if entry is None:
            return
        if not choice:
            self._claim_sign_in(name, entry["path"], ask=True)
            return
        try:
            plan = defaultentry.plan(name, entry["path"])
        except FileNotFoundError:
            return                       # Affinity not installed after all
        self._apply_default(plan, quiet=True)

    def _default_if_none(self, name):
        """With no Affinity menu entry at all, a prefix that has finished Setup
        becomes the Default without asking -- there is nothing to take it from.
        An entry somebody else wrote is left for Make Default, which asks; the
        Canva sign-in link is still taken when nothing takes it."""
        entry = self.reg.by_name(name)
        if entry is None:
            return
        if defaultentry.main_entry().exists():
            self._claim_sign_in(name, entry["path"], ask=True)
            return
        try:
            plan = defaultentry.plan(name, entry["path"])
        except FileNotFoundError:
            return                       # Affinity not installed yet
        self._apply_default(plan, quiet=True)

    def _claim_sign_in(self, name, path, ask=False):
        """Before Affinity starts in a prefix: make sure the Canva sign-in can
        come back to it (defaultentry.claim_sign_in: the sign-in router, unless
        somebody else's working handler is there). Noted in the prefix's log.

        With `ask` (an install has just finished), a handler of somebody
        else's that would take the sign-in away from this prefix is named, and
        the manager takes it only on the user's say."""
        try:
            notes = defaultentry.claim_sign_in(name, path)
            elsewhere = defaultentry.sign_in_elsewhere() if ask and not notes else None
            if elsewhere and not defaultentry.sign_in_supported(Path(path).expanduser()):
                elsewhere = None
        except (FileNotFoundError, OSError) as exc:
            if not isinstance(exc, FileNotFoundError):
                prefixlog.write(name, f"Canva sign-in link not set up: {exc}")
            return
        for note in notes:
            prefixlog.write(name, note)
        if not elsewhere:
            return
        answer = QMessageBox.question(
            self, "Canva sign-in",
            f"Signing in to Canva ends with your browser handing the sign-in back to "
            f"Affinity. Right now it goes to {elsewhere}, which was set up outside the "
            f"manager, so signing in from {name} would not finish.\n\n"
            "Let the manager take it? The sign-in then comes back to whichever Affinity "
            "asked for it, in any prefix the manager lists, even with the manager closed. "
            "The current setting is kept aside, not deleted.",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            QMessageBox.StandardButton.Yes)
        if answer != QMessageBox.StandardButton.Yes:
            prefixlog.write(name, f"Canva sign-in left with {elsewhere}: signing in from "
                            f"{name} needs Make Default or Sign-in help")
            return
        try:
            notes = defaultentry.take_sign_in(name, path)
        except OSError as exc:
            notes = [f"Canva sign-in not taken: {exc}"]
        for note in notes:
            prefixlog.write(name, note)

    def _maybe_offer_carry(self):
        """Offer a settings copy chosen when a prefix was created, as soon as
        the prefix is in the state the copy needs: nothing running in the
        manager, Wine has made the prefix, Affinity is installed and not
        running. Checked on the lock timer, so it does not depend on how the
        install ended (finished, stopped, a restart of the manager); every
        reason for waiting goes to the prefix's log once."""
        if self.lock.held is not None or getattr(self, "_carry_open", False):
            return
        for entry in self.reg.entries:
            source = entry.get("carry_from")
            if not source:
                continue
            path = Path(entry["path"]).expanduser()
            if not prefsseed.is_initialised(path):
                reason = "waiting for Wine to set the prefix up"
            elif not probe.has_affinity(path):
                reason = "waiting for Affinity to be installed"
            elif probe.running_pids(path):
                reason = "waiting for Affinity to be closed there"
            else:
                reason = None
            if reason:
                noted = getattr(self, "_carry_noted", {})
                if noted.get(entry["name"]) != reason:
                    noted[entry["name"]] = reason
                    self._carry_noted = noted
                    prefixlog.write(entry["name"], f"Settings copy from {source}: {reason}")
                continue
            self._carry_open = True
            try:
                prefixlog.write(entry["name"], f"Settings copy from {source}: offering it")
                copied = self.offer_settings_copy(entry, preselect=Path(source))
                prefixlog.write(entry["name"], "Settings copy: " + ("done" if copied else "not done (declined or failed); 'Copy settings…' is still there"))
                self.reg.set_carry(entry["name"], None)
            finally:
                self._carry_open = False
            return

    def adopt(self, parent=None) -> bool:
        """Manage a folder chosen by hand. True when one was added."""
        parent = parent or self
        chosen = QFileDialog.getExistingDirectory(
            parent, "Existing Affinity prefix",
            uistate.start_dir("adopt-prefix", Path.home())
        )
        if not chosen:
            return False
        uistate.remember_dir("adopt-prefix", chosen)
        if not probe.is_prefix(chosen):
            reply = QMessageBox.question(
                parent,
                "Not a Wine prefix",
                f"{chosen} has no drive_c/dosdevices, so it does not look like a "
                "Wine prefix.\n\nManage it anyway?",
                QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
                QMessageBox.StandardButton.No,
            )
            if reply != QMessageBox.StandardButton.Yes:
                return False
        suggested = Path(chosen).name.lstrip(".") or "Affinity"
        name, ok = _ask_name(parent, suggested)
        if not ok:
            return False
        try:
            self.reg.add(name, chosen)
        except (registry.InvalidName, registry.DuplicateName, registry.PathInUse) as e:
            QMessageBox.warning(parent, "Cannot adopt this prefix", str(e))
            return False
        self.refresh()
        return True

    def launch_selected(self):
        entry = self.selected_entry()
        if not entry:
            return
        pids = probe.running_pids(entry["path"])
        if pids:
            # Launching a second instance is not a nuisance here: the running
            # one dies, taking unsaved work with it.
            QMessageBox.information(
                self,
                "Already running",
                f"{entry['name']} is already running (pid {pids[0]}).\n\n"
                "Starting a second instance in the same prefix kills the first, "
                "so this was not done.",
            )
            return
        self._claim_sign_in(entry["name"], entry["path"])
        try:
            commands_mod.launch_affinity(entry["path"])
        except FileNotFoundError as e:
            QMessageBox.warning(self, "Cannot launch", str(e))
            return
        self.status.setText(f"Started Affinity in {entry['name']}.")

    def appimage_action(self, what):
        """The state panel's AppImage row: see AppImageActions."""
        entry = self.selected_entry()
        if not entry or not appimage.is_install(entry["path"]):
            return
        AppImageActions(self, entry).run(what)

    def _appimage_finished(self, title, notes, error):
        self.refresh()
        self.state_panel.refresh()
        if error:
            QMessageBox.critical(self, failed_title(title),
                                 f"{error}\n\nAn upgrade that stops part way is undone "
                                 "before it switches installs, and finished after; "
                                 "the AppImage row in its state panel says which.")
            return
        QMessageBox.information(self, title, "\n".join((notes or [])[:16]) or title)

    def install_from_appimage(self):
        dialog = InstallAppImageDialog(self, self.reg)
        if dialog.exec() != QDialog.DialogCode.Accepted:
            return
        image, name, target, unpacked = dialog.chosen()
        args = ["--unpacked"] if unpacked else []

        def work(progress, note):
            nonlocal image
            share = 0
            if image is None:
                note("Looking for the newest AppImage")
                release = appimagefetch.newest(appimagefetch.DEFAULT)
                folder = appimagefetch.default_folder(None)
                note(f"Downloading {release.name}")
                share = 40          # of the bar: the download, then the install

                def got(done, total):
                    if total:
                        progress(int(share * done / total))
                image = appimagefetch.download(release, folder, got)
                note(f"Downloaded {image}")
            note(f"Installing from {image.name}")
            return appimagerun.manage(
                image, target, "install", *args,
                progress=lambda pct, _t: progress(share + int(pct) * (100 - share) // 100))

        def done(result, error):
            if error:
                prefixlog.write(name, f"Install from AppImage: {error}")
            if not error:
                try:
                    self.reg.add(name, target)
                except (registry.InvalidName, registry.DuplicateName,
                        registry.PathInUse) as exc:
                    error = f"Installed into {target}, but it could not be listed: {exc}"
                else:
                    self.reg.clear_state(name)
            self._appimage_finished(
                "Installed", [f"{name} is ready: {target}",
                              "Self-contained: it no longer needs the AppImage."
                              if unpacked else f"It runs from {image}."], error)
            if not error:
                self._default_if_none(name)
                self._offer_copy_into_new(name)

        self._run_task(name, "Install from AppImage",
                       f"Installing {name} from " + (image.name if image else "the newest AppImage"),
                       work, done, noted=True)

    def _offer_copy_into_new(self, name):
        """A new install from an AppImage starts with the image's empty
        settings: offer the Copy settings dialog (settings, drive letters,
        the Canva sign-in), as a new prefix's install does, when another
        prefix has settings to copy."""
        entry = self.reg.by_name(name)
        if entry is None:
            return
        path = Path(entry["path"]).expanduser()
        if prefsseed.sources(_settings_source_dirs(self.reg), exclude=path):
            self.offer_settings_copy(entry)

    def plan_backup(self, entry, parent=None):
        """Ask where and what to back up; the plan, or None if cancelled."""
        dialog = BackupDialog(parent or self, entry)
        if dialog.exec() != QDialog.DialogCode.Accepted:
            return None
        return dialog.plan

    def run_backup(self, entry, plan):
        self._run_task(
            entry["name"], "Backup",
            f"Backing up {entry['name']} to {plan.dest.parent}",
            lambda progress: backups.create(plan, progress=progress),
            self._backup_finished)

    def _backup_finished(self, result, error):
        if error:
            QMessageBox.critical(
                self, "Backup failed",
                f"{error}\n\nWhat was copied so far is listed under Backups as "
                "unfinished, and can be deleted from there.")
            return
        problems = backups.verify(result)
        body = (f"{result}\n{result.path}\n\n{result.files} files, "
                f"{probe.human_size(result.bytes)}")
        if result.host_files:
            body += f", and {len(result.host_files)} desktop file(s)"
        if problems:
            QMessageBox.warning(self, "Backed up, but it does not verify",
                                body + ".\n\n" + "\n".join(problems[:8]))
        else:
            QMessageBox.information(self, "Backed up", body + ". Verified.")

    def show_backups(self):
        entry = self.selected_entry()
        BackupsDialog(self, self, entry["name"] if entry else None).exec()

    def run_restore(self, plan):
        name = plan.backup.prefix_name
        self._run_task(
            name, "Restore",
            f"Restoring {plan.backup}",
            lambda progress: backups.restore(plan, progress=progress),
            lambda result, error: self._restore_finished(plan, result, error))

    def _list_set_aside(self, plan) -> list[str]:
        """The prefix a restore set aside goes into the list, so it can be
        launched if the restore turns out to be the wrong one, or removed with
        everything else it left on the host. Whether the restore finished or
        not: one that failed after the swap had set it aside too (R61)."""
        if not (plan.moved_aside_to and plan.moved_aside_to.exists()):
            return []
        if self.reg.by_path(plan.moved_aside_to) is not None:
            return []
        aside_name = backups.aside_name(plan.backup.prefix_name)
        try:
            self.reg.add(aside_name, plan.moved_aside_to)
            return [f"The prefix that was there is listed as '{aside_name}'."]
        except (registry.InvalidName, registry.DuplicateName,
                registry.PathInUse) as exc:
            return [f"The prefix that was there is at {plan.moved_aside_to} ({exc})."]

    def _restore_finished(self, plan, notes, error):
        if error:
            # Said from what is on disk: a failure in the desktop files comes
            # after the prefix was swapped, and "has not been moved" was then
            # untrue (R61).
            if plan.moved_aside_to and plan.moved_aside_to.exists():
                where = (f"{plan.target} holds the restored copy."
                         if plan.target.exists() else
                         f"{plan.target} is missing; the restored copy is at "
                         f"{plan.target.with_name(plan.target.name + '.restoring')}.")
                said = (f"The prefix was swapped before this failed: the one that was there "
                        f"is now {plan.moved_aside_to}, and {where}")
                said = "\n".join([said, *self._list_set_aside(plan)])
            else:
                said = "The prefix that was there has not been moved."
            QMessageBox.critical(self, "Restore failed", f"{error}\n\n{said}")
            self.refresh()
            return
        extra = self._list_set_aside(plan)
        if plan.restore_prefix and self.reg.by_path(plan.target) is None:
            for candidate in (plan.backup.prefix_name,
                              plan.backup.prefix_name + " restored"):
                try:
                    self.reg.add(candidate, plan.target)
                    break
                except (registry.InvalidName, registry.DuplicateName,
                        registry.PathInUse):
                    continue
        self.refresh()
        QMessageBox.information(self, "Restored",
                                "\n".join((notes or [])[:16] + extra))

    def _run_task(self, prefix, operation, message, fn, on_done, *, noted=False):
        """A long job for one prefix: under the lock, off the UI thread, with
        the progress bar, and its result handed to on_done(result, error).
        noted: fn also gets note(text), whose steps show in the status line
        and the prefix log."""
        thread = TaskThread(fn, noted)
        try:
            self._busy_start(message, 100, prefix=prefix, operation=operation,
                             alive=thread.isRunning)
        except oplock.InUse as exc:
            self._refuse(exc)
            return
        self._task_thread = thread           # a live reference, or Qt deletes it
        keep_until_finished(thread)          # and one that outlives a later task's (R59)
        thread.progress.connect(lambda pct: self._busy_progress(pct, f"{message} — {pct}%"))
        thread.note.connect(lambda text: self._show_step(0, text, log=not text.startswith("Downloading"))
                            if text else None)

        def finished(result, error):
            # A slot: anything escaping it aborts the process, and this one
            # runs at the end of an eleven-gigabyte copy.
            try:
                ended = ("cancelled" if result == INSTALL_CANCELLED
                         else "failed" if error else "finished")
                self._busy_done(f"{operation} {ended}", owner=prefix)
                on_done(result, error)
            except Exception as exc:
                prefixlog.write(prefix, f"{operation}: reporting failed: {exc}")
                QMessageBox.warning(self, operation,
                                    f"{operation} ended, but reporting it failed: {exc}")
            # Whatever it was, its row shows the prefix as it is now. Only
            # looks: a failure here is not worth a message.
            try:
                self.refresh_rows(prefix)
            except Exception:  # noqa: BLE001,S110 -- the next refresh puts it right
                pass

        thread.done.connect(finished)
        thread.start()

    def show_snapshots(self, entry=None, parent=None):
        entry = entry or self.selected_entry()
        if not entry:
            return
        SnapshotsDialog(parent or self, entry).exec()

    def sign_in_here(self, entry):
        """The Canva sign-in row's Sign in…: make sure the sign-in can come
        back to this prefix, say how it goes, and start Affinity if it is not
        open. The row turns to Signed in once Wine has saved it."""
        name, path = entry["name"], Path(entry["path"]).expanduser()
        self._claim_sign_in(name, path, ask=True)
        running = bool(probe.running_pids(path))
        box = message_box(
            self, QMessageBox.Icon.Information, f"Sign in to Canva: {name}",
            ("" if running else "Start Affinity first. ")
            + "In Affinity, choose Sign in with Canva. Your browser opens: sign in there "
            "(a free Canva account is enough) and allow Affinity. The browser then hands the "
            "sign-in back to Affinity; if it asks whether to open the link, allow it.\n\n"
            "The manager does not need to stay open. If Affinity has not signed in a minute "
            "after the browser is done, use Sign-in help, which takes the link from the "
            "browser by hand.")
        start = None if running else box.addButton("Start Affinity",
                                                   QMessageBox.ButtonRole.AcceptRole)
        helper = box.addButton("Sign-in help…", QMessageBox.ButtonRole.ActionRole)
        box.addButton(QMessageBox.StandardButton.Close)
        box.exec()
        if start is not None and box.clickedButton() is start:
            self._select_name(name)
            self.launch_selected()
        elif box.clickedButton() is helper:
            SignInDialog(self, entry).exec()

    def changeEvent(self, event):
        # Back to the front: somebody may have just signed in from Affinity.
        if event is not None and event.type() == QEvent.Type.ActivationChange \
                and self.isActiveWindow():
            self.state_panel.recheck_sign_in()
        super().changeEvent(event)

    def show_sign_in_help(self):
        entry = self.selected_entry()
        if entry:
            SignInDialog(self, entry).exec()

    def show_commands(self):
        """One dialog at a time, and not while the prefix is being worked on.

        It is modeless on purpose -- copying a command while looking at the
        list is the point -- which also meant a fresh one per double-click,
        each of them live, and every one of them able to run winecfg or
        wineserver -k against a prefix in the middle of a clone or an install.
        The lock covers the manager's own buttons and knew nothing about
        these."""
        entry = self.selected_entry()
        if not entry:
            return
        held = self.lock.held
        if held is not None:
            QMessageBox.information(
                self, "Something is running",
                f"{held.label} is running on {held.prefix} ({held.elapsed}).\n\n"
                "The commands here start Wine processes and end Wine sessions, "
                "which is not safe against a prefix being worked on. Wait for "
                "it to finish.")
            return
        existing = getattr(self, "_commands_dialog", None)
        if existing is not None:
            existing.close()
            existing.deleteLater()
        self._commands_dialog = CommandsDialog(self, entry, on_tool_started=self.watch_tool)
        self._commands_dialog.show()

    TOOL_SETTLE = 30        # seconds to wait for the prefix to go quiet after a tool
    TOOL_POLL_MS = 1000

    def watch_tool(self, entry, process, label):
        """Check the prefix again when a tool that can change it closes
        (decision 19). Once the tool has exited, wait for the prefix to go
        quiet -- its wineserver writes the registry when it exits -- but no
        longer than TOOL_SETTLE, in case Affinity is open there too."""
        path = Path(entry["path"]).expanduser()
        timer = QTimer()                  # kept alive by the set below
        timer.setInterval(self.TOOL_POLL_MS)
        exited = []
        watchers = self.__dict__.setdefault("_tool_watchers", set())

        def tick():
            try:
                if process.poll() is None:
                    return
                if not exited:
                    exited.append(time.monotonic())
                if (liveness.scan(path).state != liveness.QUIET
                        and time.monotonic() - exited[0] < self.TOOL_SETTLE):
                    return
                timer.stop()
                watchers.discard(timer)
                timer.deleteLater()
                if self.state_panel._prefix == path:
                    self.state_panel.refresh()
                    self.status.setText(f"{label} closed; {entry['name']} checked again.")
            except Exception as exc:  # noqa: BLE001 -- a timer slot: nothing may escape it
                timer.stop()
                watchers.discard(timer)
                prefixlog.write(entry["name"], f"Watching {label} failed: {exc}")

        timer.timeout.connect(tick)
        watchers.add(timer)
        timer.start()

    def find_installations(self):
        dialog = FindDialog(self, self.reg)
        if dialog.exec() == QDialog.DialogCode.Accepted:
            self.refresh()

    def make_default_selected(self):
        entry = self.selected_entry()
        if not entry:
            return
        try:
            plan = defaultentry.plan(entry["name"], entry["path"])
        except FileNotFoundError as exc:
            QMessageBox.information(self, "Not installed yet", f"{exc}\n\nInstall into it first.")
            return
        reply = QMessageBox.question(
            self, f"Make {entry['name']} the Default?", plan.summary,
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            QMessageBox.StandardButton.Yes)
        if reply != QMessageBox.StandardButton.Yes:
            return
        self._apply_default(plan)

    def _apply_default(self, plan, quiet=False):
        try:
            notes = defaultentry.apply(plan)
        except OSError as exc:
            QMessageBox.critical(self, "Could not change the Default", str(exc))
            return
        self.refresh()
        self.status.setText(f"{plan.to_name} is the Default.")
        prefixlog.write(plan.to_name, "Made the Default" + "".join(f"; {n}" for n in notes))
        if notes and not quiet:
            QMessageBox.information(self, "Default changed", "\n\n".join(notes))

    def toggle_menu_selected(self):
        entry = self.selected_entry()
        if not entry:
            return
        name = entry["name"]
        try:
            if defaultentry.has_menu_entry(name):
                defaultentry.remove_menu_entry(name)
                self.status.setText(f"Removed '{defaultentry.menu_name(name)}' from the menu.")
            else:
                defaultentry.add_menu_entry(name, entry["path"])
                self.status.setText(f"Added '{defaultentry.menu_name(name)}' to the menu.")
        except (OSError, PermissionError) as exc:
            QMessageBox.warning(self, "Menu entry", str(exc))
            return
        self.refresh()

    def rename_selected(self):
        entry = self.selected_entry()
        if not entry:
            return
        old = entry["name"]
        # The registry's own dict: renaming.move repoints it in place, so the
        # path before has to be kept now or a move is never logged (R65).
        before = entry["path"]
        held = self.lock.held
        if held is not None:
            # The running operation, its state panel run and its log are keyed by
            # name and path; changing either under it would split one job in two.
            QMessageBox.information(
                self, "Not now",
                f"{held.label} is running in {held.prefix}. Rename or move "
                f"{old} when it has finished.")
            return
        dialog = RenameMoveDialog(self, self.reg, entry)
        if dialog.exec() != QDialog.DialogCode.Accepted:
            return
        new, dest = dialog.result()
        if dest is not None and probe.running_pids(entry["path"]):
            QMessageBox.warning(self, "Affinity is running",
                                f"Close Affinity in {old} first: its folder cannot "
                                "be moved while it runs.")
            return
        notes = []
        try:
            if new != old:
                notes += renaming.rename(self.reg, old, new)
            if dest is not None:
                notes += renaming.move(self.reg, new, dest)
        except (registry.InvalidName, registry.DuplicateName) as exc:
            QMessageBox.warning(self, "Cannot use that name", str(exc))
            return
        except (renaming.CannotMove, OSError) as exc:
            QMessageBox.warning(
                self, "Not moved",
                (f"{old} is now {new}, but its folder was not moved:\n\n{exc}"
                 if new != old else f"The folder was not moved:\n\n{exc}"))
        moved = self.reg.by_name(new)["path"] if self.reg.by_name(new) else before
        what = ([f"renamed from {old}"] if new != old else []) + \
               ([f"moved to {moved}"] if moved != before else [])
        if what:
            # An open Commands window holds the old name and paths; a tool run
            # from it would make a fresh prefix at the old place (R46).
            commands_dialog = getattr(self, "_commands_dialog", None)
            if commands_dialog is not None:
                commands_dialog.close()
                self._commands_dialog = None
            prefixlog.write(new, "Prefix " + " and ".join(what))
            self.status.setText(f"{new}: " + " and ".join(what) + ".")
        self.refresh()
        if notes:
            QMessageBox.information(self, "Rename / Move", "\n".join(notes))

    def toggle_protection(self):
        entry = self.selected_entry()
        if not entry:
            return
        locked = registry.is_protected(entry)
        if locked:
            # Unprotecting gets its own confirmation. The whole value of the
            # mark is that removing it has to be deliberate; a silent toggle
            # next to a Delete button would be worth nothing.
            reply = QMessageBox.warning(
                self,
                "Remove protection",
                f"{entry['name']} is protected from deletion.\n\n"
                "Removing the protection makes it deletable. Continue?",
                QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
                QMessageBox.StandardButton.No,
            )
            if reply != QMessageBox.StandardButton.Yes:
                return
        self.reg.set_protected(entry["name"], not locked)
        self.refresh()
        self.status.setText(
            f"{entry['name']} is now {'deletable' if locked else 'protected from deletion'}."
        )

    def clone_selected(self, entry=None, *, suggested_name=None, purpose=None, then=None):
        """Copy the selected prefix (or the one given) into a new managed one.

        The copy is registered like any other prefix, so it appears in the list
        and can be launched, cleaned or deleted from here. Change Wine on a
        copy passes a name, a sentence saying what happens next (purpose), and
        then(new name, new path), run once the copy is made."""
        entry = entry or self.selected_entry()
        if not entry:
            return
        name, path = entry["name"], Path(entry["path"])
        self._clone_then = None

        pids = probe.running_pids(path)
        if pids:
            QMessageBox.warning(
                self, "Still running",
                f"Affinity is running in {name} (pid {pids[0]}).\n\n"
                "Close it first -- a prefix copied while it is running is "
                "copied mid-write, and the registry in the copy may not match "
                "the files beside it.",
            )
            return

        suggested = suggested_name if suggested_name and not self.reg.by_name(suggested_name) \
            else self.reg.suggest_name()
        new_name, ok = _ask_name(
            self, suggested,
            title=f"Clone {name}",
            label=f"Copy {path} to a new prefix under {registry.base_dir()}.\n\nName for the copy:",
        )
        if not ok or not new_name:
            return

        try:
            new_name = registry.validate_name(new_name)
        except registry.InvalidName as exc:
            QMessageBox.warning(self, "Not a usable name", str(exc))
            return
        if self.reg.by_name(new_name):
            QMessageBox.warning(self, "Already managed",
                                f"A prefix named {new_name!r} is already in the list.")
            return

        dest = self.reg.suggest_path(new_name)
        builds = maintenance.describe_builds(path)
        keep = None
        if builds:
            chooser = BuildChoiceDialog(self, name, builds)
            if chooser.exec() != QDialog.DialogCode.Accepted:
                return
            keep = chooser.chosen()

        try:
            plan = maintenance.plan_clone(path, dest, keep_builds=keep)
        except (maintenance.NotAPrefix, maintenance.DestinationInUse) as exc:
            QMessageBox.warning(self, "Cannot clone", str(exc))
            return

        dropped = (f"<br>Leaving out: {', '.join(plan.drop_builds)}"
                   if plan.drop_builds else "")
        if KindConfirmDialog(
            self, "Clone this prefix", "clone",
            f"Copy <b>{path}</b><br>to <b>{dest}</b><br><br>"
            f"About {probe.human_size(plan.est_size)}.{dropped}<br><br>"
            "This reads the original and writes only to the copy. The copy "
            "joins the list as a prefix of its own. "
            + (purpose or "If what you want is something to fall back to after an "
               "upgrade, use <b>Back up this prefix</b> in <b>Backup / Snapshot…</b> "
               "instead."), "Clone",
        ).exec() != QDialog.DialogCode.Accepted:
            return

        # Built before the claim so the watchdog has something to ask about,
        # and claimed before start() so no work begins that the lock would have
        # refused. isRunning is bound to this thread object, not to the
        # attribute, so a later clone replacing it cannot make this operation
        # look alive.
        #
        # The lock refuses a second clone, but only once _busy_start is
        # reached -- and these three attributes are overwritten above it. A
        # second clone therefore dropped the first CloneThread's only Python
        # reference before finding out it was not allowed to run, and Qt
        # deleted a running QThread.
        running = getattr(self, "_clone_thread", None)
        if running is not None and running.isRunning():
            QMessageBox.information(
                self, "Already copying",
                f"{getattr(self, '_clone_name', 'A prefix')} is still being "
                "copied. Wait for that to finish before starting another.")
            return
        # Registered BEFORE the copy starts, not after it finishes. A clone
        # that was interrupted -- and this is the operation most likely to be,
        # since it is the long one -- left a partial multi-gigabyte tree at the
        # destination that nothing knew about: set_working raised KeyError for
        # a name the registry had never heard of, so there was no "working" row
        # for the next startup to recover, and no row to tell the user that the
        # directory sitting there is not a prefix.
        try:
            self.reg.add(new_name, dest)
        except (registry.InvalidName, registry.DuplicateName,
                registry.PathInUse) as exc:
            QMessageBox.warning(self, "Cannot clone", str(exc))
            return

        self._clone_name = new_name
        self._clone_dest = dest
        self._clone_then = then
        self._clone_thread = CloneThread(plan)
        try:
            self._busy_start(
                f"Copying {name} to {new_name} — {probe.human_size(plan.est_size)}",
                100, prefix=new_name, operation=f"Clone from {name}",
                alive=self._clone_thread.isRunning)
        except oplock.InUse as exc:
            self.reg.forget(new_name)    # nothing was copied; leave no row
            self._refuse(exc)
            return
        self._clone_thread.progress.connect(
            lambda pct: self._busy_progress(pct, f"Copying {name} to {new_name} — {pct}%"))
        self._clone_thread.done.connect(self._clone_finished)
        self._clone_thread.start()

    def _clone_finished(self, problems, error):
        if error:
            # The row stays, and stays marked, so the partial copy at the
            # destination is visible in the list as something to deal with
            # rather than an unexplained directory.
            self._busy_done("Clone failed", owner=self._clone_name)
            try:
                self.reg.set_working(self._clone_name, "Clone (failed)")
            except KeyError:
                pass
            self.refresh()
            QMessageBox.critical(
                self, "Clone failed",
                f"{error}\n\nWhatever was copied is still at "
                f"{self._clone_dest}. {self._clone_name} is in the list, marked "
                "unfinished, so you can look at it or remove it.")
            return

        repointed = [p for p in problems if "->" in p]
        failures = [p for p in problems if "->" not in p]
        # Already in the list -- it was added before the copy began, so an
        # interruption leaves something to recover. Nothing to add here, and
        # therefore nothing that can raise in a slot.
        self._busy_done(f"Cloned to {self._clone_name}", owner=self._clone_name)
        self.refresh()

        then, self._clone_then = getattr(self, "_clone_then", None), None
        if then is not None:
            for line in problems:
                prefixlog.write(self._clone_name, f"Clone: {line}")
            try:
                then(self._clone_name, self._clone_dest)
            except Exception as exc:  # noqa: BLE001 -- a slot: nothing may escape it
                QMessageBox.warning(self, "Cloned", f"{self._clone_name} was made, but the "
                                    f"next step could not start: {exc}")
            return

        detail = ""
        if repointed:
            detail += "\n\nSymlinks repointed into the copy:\n  " + "\n  ".join(repointed[:6])
        if failures:
            detail += "\n\nProblems:\n  " + "\n  ".join(failures[:6])
        QMessageBox.information(
            self, "Cloned",
            f"{self._clone_name} is now managed.{detail}")

    def clean_selected(self):
        """Offer what can be reclaimed from the selected prefix."""
        entry = self.selected_entry()
        if not entry:
            return
        name, path = entry["name"], Path(entry["path"])

        try:
            items = maintenance.cleanable(path)
        except maintenance.NotAPrefix as exc:
            QMessageBox.warning(self, "Not a prefix", str(exc))
            return
        # The store, the download cache and the kept installers are no one
        # prefix's, so every prefix's Clean offers them.
        QApplication.setOverrideCursor(Qt.CursorShape.WaitCursor)
        try:
            store_users = maintenance.store_users(registry.base_dir())
            catalog = setup_catalog.load()
            items += maintenance.shared_cleanable(store_users, catalog, registry.base_dir())
        except (OSError, ValueError) as exc:
            store_users, catalog = [], None
            prefixlog.write(name, f"Clean: the shared items could not be read: {exc}")
        finally:
            QApplication.restoreOverrideCursor()
        # An AppImage install's previous install sits beside it, not in it,
        # so it is offered here rather than by cleanable(). Never ticked:
        # deleting it is deleting the way back.
        previous = appimage.previous_of(path)
        if appimage.is_install(path) and probe.is_prefix(previous):
            items.append(maintenance.Item(
                previous, "appimage-previous", maintenance._du(previous),
                "The install kept from the last upgrade, to go back to. "
                "Without it there is no going back"))

        if not items:
            QMessageBox.information(
                self, "Nothing to clean",
                f"{name} has no spare Wine builds, archives or saved-aside copies, "
                "and nothing shared is unused.")
            return

        dialog = CleanDialog(self, name, items)
        if dialog.exec() != QDialog.DialogCode.Accepted:
            return
        chosen = dialog.selected()
        if not chosen:
            return

        size = probe.human_size(sum(i.size for i in chosen))
        shared = sum(1 for i in chosen if i.kind in maintenance.SHARED_KINDS)
        where = (f"from {name}" if not shared else
                 f"({shared} of them shared by every prefix)" if shared < len(chosen) else
                 "shared by every prefix")
        if QMessageBox.question(
            self, "Remove these?",
            f"Permanently remove {len(chosen)} item(s) {where}, freeing about {size}.\n\n"
            "There is no undo.",
            QMessageBox.StandardButton.Ok | QMessageBox.StandardButton.Cancel,
            QMessageBox.StandardButton.Cancel,
        ) != QMessageBox.StandardButton.Ok:
            return

        try:
            self._busy_start(f"Cleaning {name}", len(chosen),
                             prefix=name, operation="Clean")
        except oplock.InUse as exc:
            self._refuse(exc)
            return
        freed, problems = 0, []
        handled = 0
        try:
            for n, item in enumerate(chosen, 1):
                handled = n - 1                 # done before this one (R63)
                self._busy_step(n, f"Cleaning {name} — {item.path.name}")
                if item.kind in maintenance.SHARED_KINDS:
                    if catalog is None:
                        problems.append(f"kept {item.path.name}: the catalog could not be read")
                        continue
                    got, trouble = maintenance.clean_shared(
                        [item], store_users, catalog, registry.base_dir())
                    freed += got
                    problems += trouble
                    continue
                if item.kind == "appimage-previous":
                    try:
                        appimage.remove_previous(path)
                        freed += item.size
                    except (appimage.AppImageError, OSError) as exc:
                        problems.append(str(exc))
                    continue
                got, trouble = maintenance.clean(path, [item])
                freed += got
                problems += trouble
        except maintenance.Busy as exc:
            # A Busy on a later item comes after the earlier ones were removed,
            # a shared Wine build among them, so "Nothing was removed" was
            # untrue (R63).
            said = ("Nothing was removed" if handled == 0 else
                    f"Stopped after {handled} of {len(chosen)} item(s), freeing "
                    f"{probe.human_size(freed)}; the rest were kept")
            self._busy_done(said)
            self.refresh()
            QMessageBox.warning(self, "Still running", f"{exc}\n\n{said}.")
            return

        self._busy_done(f"Freed {probe.human_size(freed)} from {name}")
        self.refresh()
        if problems:
            QMessageBox.warning(
                self, "Some items were kept",
                "Freed " + probe.human_size(freed) + ".\n\n" + "\n".join(problems[:8]))

    def show_manager_files(self):
        """Everything the manager keeps outside the prefixes, and removing
        what is ticked. Needs no selection: none of it is one prefix's."""
        base = registry.base_dir()
        state: dict = {}

        def load():
            QApplication.setOverrideCursor(Qt.CursorShape.WaitCursor)
            try:
                state["users"] = maintenance.store_users(base)
                try:
                    state["catalog"] = setup_catalog.load()
                except (OSError, ValueError):
                    state["catalog"] = None
                names = {str(Path(e["path"]).expanduser()): e["name"] for e in self.reg.entries}
                return managerfiles.inventory(state["users"], state["catalog"], base, names)
            finally:
                QApplication.restoreOverrideCursor()

        def remove(chosen):
            held = self.lock.held
            if held is not None:
                QMessageBox.warning(
                    self, "Something else is running",
                    f"{held}\n\nNothing is removed while the manager is working: an "
                    "install may be downloading or unpacking into these folders.")
                return None
            if state.get("catalog") is None:
                QMessageBox.warning(self, "Catalog unreadable",
                                    "The catalog could not be read, so nothing was removed.")
                return None
            QApplication.setOverrideCursor(Qt.CursorShape.WaitCursor)
            try:
                got = maintenance.clean_shared([managerfiles.as_item(e) for e in chosen],
                                               maintenance.store_users(base), state["catalog"], base)
            finally:
                QApplication.restoreOverrideCursor()
            self.status.setText(f"Manager Files: freed {probe.human_size(got[0])}")
            return got

        managerfilesview.ManagerFilesDialog(self, load, remove).exec()
        self.refresh()

    def delete_selected(self):
        entries = self.selected_entries()
        if not entries:
            return

        protected = [e["name"] for e in entries if registry.is_protected(e)]
        if protected:
            QMessageBox.information(
                self,
                "Protected",
                f"{', '.join(protected)} "
                f"{'is' if len(protected) == 1 else 'are'} protected from "
                "deletion.\n\nUse Unprotect first if you really mean to delete "
                + ("it." if len(protected) == 1 else "them.")
                + ("" if len(protected) == len(entries) else
                   "\n\nNothing was deleted. Select the others without "
                   f"{'it' if len(protected) == 1 else 'them'} to go on."),
            )
            return

        # Itemised, because the things most easily forgotten here are the ones
        # that bite later: a menu entry that launches nothing, and a document
        # association that silently stops working because the prefix holding it
        # has gone. The list is the confirmation. A running prefix is shown in
        # it, live, rather than refused here -- it may be closed while the
        # list is read.
        plans = []
        for e in entries:
            try:
                plans.append(removal.plan(self.reg, e["name"]))
            except KeyError:
                pass
        if not plans:
            self.refresh()
            return
        dialog = RemovalDialog(self, plans)
        if dialog.exec() != QDialog.DialogCode.Accepted:
            return
        chosen = dialog.chosen_by_plan()
        if not chosen:
            return

        # Through the lock like the others, one prefix at a time. Removing
        # several gigabytes takes long enough to overlap a clone, and a clone
        # reading the tree this is deleting from is the worst of the
        # collisions -- it would produce a copy that is quietly half a prefix.
        report = []
        removed = 0
        for plan, items in chosen:
            name = plan.name
            try:
                self._busy_start(f"Removing {name}", prefix=name, operation="Remove")
            except oplock.InUse as exc:
                report.append(f"{name}: not removed -- {exc}")
                continue
            notes = []
            try:
                notes = removal.apply(self.reg, plan, items)
            finally:
                # Released before the refresh: the registry row may be gone,
                # and _busy_done clears the working state off an entry that
                # has to exist. What it logs is what happened (R62): nothing
                # when apply refused, and no line at all when the log itself
                # was removed, which writing would have made again.
                said = (f"Remove: {notes[0]}" if removal.refused(notes)
                        else "" if any(i.kind == "log" for i in items)
                        else f"Removed {len(items)} item(s) belonging to {name}")
                self._busy_done(said)
            removed += not removal.refused(notes)
            report.append(f"{name}:")
            report += [f"  {n}" for n in notes[:14]]
        self.refresh()
        title = ("Nothing removed" if not removed
                 else f"{chosen[0][0].name} removed" if len(chosen) == 1
                 else f"{removed} of {len(chosen)} prefixes removed" if removed < len(chosen)
                 else f"{len(chosen)} prefixes removed")
        QMessageBox.information(self, title, "\n".join(report[:60]))

    def start_and_check(self):
        """Start Affinity through the prefix's menu command, wait until it is
        up, read what it really uses, save that with the date, and leave it
        open (item 16). Refused while any Affinity runs, in any prefix."""
        entry = self.selected_entry()
        if not entry:
            return
        name, path = entry["name"], Path(entry["path"]).expanduser()
        running = startcheck.affinity_anywhere()
        if running:
            QMessageBox.information(
                self, "Close Affinity first",
                "Affinity is already running. Start and check starts Affinity itself, and a "
                "second Affinity can take the first down. Close it, then try again.")
            return
        try:
            command, _ = defaultentry.launch_command(path)
        except FileNotFoundError as exc:
            QMessageBox.warning(self, "Cannot start Affinity", str(exc))
            return
        self._claim_sign_in(name, path)

        def work(progress):
            return startcheck.run(path, command.run)

        self._run_task(name, "Start and check", f"Starting Affinity in {name}", work,
                       lambda report, error: self._start_checked(name, report, error))

    def _start_checked(self, name, report, error):
        if error:
            prefixlog.write(name, f"Start and check: {error}")
            QMessageBox.warning(self, "Start and check", error)
            return
        saved = startcheck.save(report, registry.manager_dir() / "startchecks")
        problems = [f.what for f in report.findings if f.state == startcheck.PROBLEM]
        prefixlog.write(name, f"Start and check: {report.outcome} "
                        + (f"Problems: {', '.join(problems)}. " if problems else "")
                        + f"Saved as {saved.name}")
        self.state_panel.refresh()
        box = QMessageBox.warning if report.worst == startcheck.PROBLEM else QMessageBox.information
        box(self, f"Start and check: {name}", startcheck.summary(report))
        if report.no_window:
            self._offer_fresh_profile(name, Path(report.prefix))

    def _offer_fresh_profile(self, name, path):
        """Affinity runs and shows no window (queue O10): offer a start with
        a fresh profile, his kept aside, and do it only on his yes. The old
        launcher did it by itself, and a slow start could cost a healthy
        profile."""
        if QMessageBox.question(
                self, "Start with a fresh profile?",
                f"Affinity is running in {name} but shows no window. A damaged profile can "
                "do this.\n\nStart with a fresh profile? Affinity in this prefix is closed, "
                "and your profile (settings, brushes, workspaces, the Canva sign-in) is moved "
                "aside, not deleted, so you can go back to it. You will need to sign in to "
                "Canva again.",
                QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
                QMessageBox.StandardButton.No) != QMessageBox.StandardButton.Yes:
            return
        try:
            liveness.end_leftovers(path, include_affinity=True)
            kept = freshprofile.set_aside(path)
        except (OSError, liveness.StillRunning) as exc:
            QMessageBox.warning(self, "Fresh profile", f"The profile was not set aside: {exc}")
            return
        prefixlog.write(name, f"Fresh profile: the old one is kept at {kept}")
        self.status.setText(f"{name}: the old profile is kept at {kept.name}. Starting again.")
        self.start_and_check()

    def _appimage_owns(self, entry, what: str) -> bool:
        """True (and says so) when the prefix runs from its AppImage, which
        owns its Wine and pieces: the manager leaves them alone, since the
        next upgrade would replace what it changed."""
        inst = appimage.inspect(Path(entry["path"]).expanduser())
        if inst is None or inst.kind != appimage.LINKED:
            return False
        QMessageBox.information(
            self, what,
            f"{entry['name']} runs from its AppImage, which brings its own Wine and "
            "fixes; an upgrade from the next AppImage would replace anything changed "
            "here.\n\nUpgrade it from a newer AppImage, or choose Manage > Manage as a "
            "regular prefix in its AppImage row to have the manager look after it.")
        return True

    def fix_components(self, keys):
        """The state panel's Update / Install / Repair, and Update all.

        checks.fix does the work and refuses by itself while anything runs,
        but asking first gives a sentence instead of an error. Pieces come
        from the shared store under the base folder, downloaded once and
        verified against the catalog."""
        entry = self.selected_entry()
        if not entry:
            return
        if self._appimage_owns(entry, "Update"):
            return
        name, path = entry["name"], Path(entry["path"]).expanduser()
        activity = liveness.scan(path)
        if activity.state != liveness.QUIET:
            QMessageBox.information(
                self, "Close it first",
                f"{activity.summary()}\n\nClose Affinity in {name} (and end any "
                "leftovers), then try again.")
            return
        pending = registry.install_pending(entry)
        if pending is not None and keys is None:
            # A new prefix's install that stopped: Update all carries it on,
            # with the choices it was started with and its last steps.
            self.install_prefix(name, *pending)
            return
        if keys is None:
            planned = self.state_panel.planned()
            if planned and QMessageBox.question(
                    self, "Update all",
                    f"In {name}, in this order:\n\n" + "\n".join(f"• {line}" for line in planned)
                    + "\n\nEach is checked again afterwards; a step that does not put its row "
                    "right stops here and says what the check still sees.",
                    QMessageBox.StandardButton.Ok | QMessageBox.StandardButton.Cancel,
                    QMessageBox.StandardButton.Ok) != QMessageBox.StandardButton.Ok:
                return
        notes: list[str] = []

        asker, steps = Asker(self), StepSignal(self)
        chosen = pending[0] if pending is not None else {}
        titles = {c.key: c.title for c in setup_checks.components()}
        what = "Update all" if keys is None else "Update " + ", ".join(titles.get(k, k) for k in keys)
        recorder = installlog.Recorder(name, what)
        steps.step.connect(lambda key, _title, phase: self.state_panel.step_timing(
            path, key if phase not in ("done", "skipped") else None))
        self.state_panel.begin_run(path)

        def on_step(comp, phase):
            recorder.step(comp, phase)
            steps.step.emit(comp.key, comp.title, phase)

        def work(progress):
            ctx = setup_engine.Context(prefix=path, log=notes.append, ask=asker.ask,
                                       options={"base": registry.base_dir(), **chosen})
            try:
                return setup_checks.fix(ctx, keys, on_step=on_step, with_dependents=True)
            except setup_engine.InstallError as exc:
                raise RuntimeError(str(exc)) from exc

        def finished(done, error):
            asker.deleteLater()
            steps.deleteLater()
            recorder.outcome(done)
            recorder.finish(installlog.FAILED if error else installlog.DONE, error)
            self.state_panel.end_run(path)
            self._components_fixed(name, notes, done, error)

        self._run_task(name, what, f"Updating {name}", work, finished)

    def choose_component(self, key, choice, payload):
        """One of a state panel row's own choices (an interface size, say):
        through the lock and off the UI thread like a fix, and only with
        Affinity closed, since most of them write the registry."""
        entry = self.selected_entry()
        if not entry:
            return
        if key == "signin" and choice in ("signin", "help"):
            # With Affinity open is the point: no lock, no registry written.
            if choice == "signin":
                self.sign_in_here(entry)
            else:
                SignInDialog(self, entry).exec()
            return
        if key != "signin" and self._appimage_owns(entry, "Change"):
            return                              # the sign-in is the prefix's, not the AppImage's
        name, path = entry["name"], Path(entry["path"]).expanduser()
        activity = liveness.scan(path)
        if activity.state != liveness.QUIET:
            QMessageBox.information(
                self, "Close it first",
                f"{activity.summary()}\n\nClose Affinity in {name} (and end any "
                "leftovers), then try again.")
            return
        if key == "wine":
            self.change_wine(entry, choice, payload)
            return
        if key == "affinity":
            self.update_affinity(entry, choice, payload)
            return
        title = next((c.title for c in setup_checks.components() if c.key == key), key)
        options = {"base": registry.base_dir(), **StatePanel.check_options()}   # the screen: UI thread

        def work(_progress):
            ctx = setup_engine.Context(prefix=path, options=options)
            try:
                notes = setup_checks.choose(ctx, key, choice, payload)
            except setup_engine.InstallError as exc:
                raise RuntimeError(str(exc)) from exc
            if key in ("renderer", "gpu"):      # carried by the launch command (decision 13)
                try:
                    notes += defaultentry.refresh_entries(name, path)
                except (OSError, FileNotFoundError) as exc:
                    notes.append(f"Its menu entries could not be rewritten: {exc}")
            return notes

        def finished(lines, error):
            prefixlog.write(name, f"{title}: " + (f"failed: {error}" if error else " ".join(lines or [])))
            self.state_panel.refresh()
            if error:
                QMessageBox.warning(self, title, str(error))
            else:
                self.status.setText(" ".join(lines or []) or f"{title} changed.")

        self._run_task(name, title, f"Changing {title.lower()} for {name}", work, finished)

    def change_wine(self, entry, choice, payload):
        """Change Wine (decision 17). A newer revision of the same Wine is
        changed in place, like the row's Update. Another version, or an older
        revision, is changed on a copy unless he says otherwise, so the
        prefix he works in stays as it is; in place needs a second yes. Undo
        points back at the build before the last change."""
        name, path = entry["name"], Path(entry["path"]).expanduser()
        payload = payload if isinstance(payload, dict) else {}
        if choice == "undo":
            to = payload.get("to", "the one before")
            if QMessageBox.question(
                    self, "Undo the Wine change",
                    f"Point {name} back at {winename.titled(to)}?\n\nThe prefix is updated for it (wineboot), "
                    "as when it was changed.") != QMessageBox.StandardButton.Yes:
                return
            self._change_wine_in(name, path, None)
            return
        build_id = payload.get("id")
        if not isinstance(build_id, str):
            return
        if payload.get("kind") == "revision":
            self._change_wine_in(name, path, build_id)
            return
        current = payload.get("from") or "the Wine it has"
        box = message_box(
            self, QMessageBox.Icon.Question, "Change Wine",
            f"Change {name} from {winename.titled(current)} to {winename.titled(build_id)}?\n\n"
            "Moving to another Wine version (or back to an older build) can change how "
            "Affinity behaves. Changing a copy leaves this prefix exactly as it is to go "
            "back to; you can make the copy the Default once it works.")
        copy = box.addButton("Change a copy", QMessageBox.ButtonRole.AcceptRole)
        here = box.addButton("Change this prefix…", QMessageBox.ButtonRole.DestructiveRole)
        box.addButton(QMessageBox.StandardButton.Cancel)
        box.setDefaultButton(copy)
        box.exec()
        if box.clickedButton() is copy:
            self.clone_selected(
                entry, suggested_name=f"{name} Wine {build_id}"[:64],
                purpose=f"Once it is made, the copy is changed to <b>{winename.titled(build_id)}</b>; "
                        f"<b>{name}</b> keeps {winename.titled(current)}.",
                then=lambda new_name, new_path: self._change_wine_in(
                    new_name, Path(new_path), build_id, copy_of=name))
        elif box.clickedButton() is here and QMessageBox.warning(
                self, "Change this prefix",
                f"Change {name} itself to {winename.titled(build_id)}?\n\nUndo on the Wine row points it "
                f"back at {winename.titled(current)}, which stays until Clean removes it. A backup first "
                "(Backup / Snapshot) is the safer way back.",
                QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.Cancel,
                QMessageBox.StandardButton.Cancel) == QMessageBox.StandardButton.Yes:
            self._change_wine_in(name, path, build_id)

    def _change_wine_in(self, name, path, build_id, copy_of=None):
        """Change (build_id) or undo (None) the Wine of one prefix, under the
        lock and off the UI thread, each step shown as it happens."""
        activity = liveness.scan(path)
        if activity.state != liveness.QUIET:
            QMessageBox.information(
                self, "Close it first",
                f"{activity.summary()}\n\nClose Affinity in {name} (and end any "
                "leftovers), then try again.")
            return
        base = registry.base_dir()
        what = winename.titled(build_id) if build_id else "the earlier Wine"

        def work(_progress, note):
            def say(line):
                prefixlog.write(name, line)
                note(line)
            ctx = setup_engine.Context(prefix=path, log=say, note=note, options={"base": base})
            try:
                if build_id is None:
                    return setup_checks.undo_wine(ctx)
                return setup_checks.change_wine(ctx, build_id)
            except setup_engine.InstallError as exc:
                raise RuntimeError(str(exc)) from exc

        def finished(lines, error):
            self.refresh()
            self._select_name(name)
            self.state_panel.refresh()
            if error:
                QMessageBox.warning(self, "Change Wine", f"{name}: {error}")
                return
            text = " ".join(lines or [])
            if copy_of:
                text += f"\n\n{copy_of} is unchanged. Try {name}; if it works, Make Default on it."
            self.status.setText(f"{name}: {(lines or ['Wine changed.'])[0]}")
            QMessageBox.information(self, "Change Wine", f"{name}: {text}")

        self._run_task(name, "Change Wine", f"Changing {name} to {what}", work, finished, noted=True)

    def update_affinity(self, entry, choice, payload):
        """Update Affinity (decision 16): in place after an automatic backup,
        on a copy, or Undo update."""
        name, path = entry["name"], Path(entry["path"]).expanduser()
        version = probe.affinity_version(path) or "the version it has"
        if choice == "undo":
            if QMessageBox.question(
                    self, "Undo update",
                    f"Put back Affinity {payload} in {name}, with the settings it had before "
                    "the update?\n\nThe Affinity there now is renamed, not deleted, and the "
                    "current settings are snapshotted first.") != QMessageBox.StandardButton.Yes:
                return
            self._undo_affinity_update(name, path)
            return
        if choice == "update-copy":
            self._update_affinity_copy(entry, payload, version)
            return
        if choice == "update-file":
            self._update_affinity_from_file(entry, version)
            return
        if choice != "update":
            return
        where = backups.default_location()
        box = message_box(
            self, QMessageBox.Icon.Question, "Update Affinity",
            f"Update {name} from Affinity {version} to {payload}?\n\n"
            f"First Affinity and its settings are backed up (a few GB) to {where}. Then "
            "Serif's setup window opens: click Install in it, and Close when it is done. "
            "Afterwards everything is checked again, and anything the update undid is set up "
            f"again.\n\nUndo update puts {version} back from that backup.")
        go = box.addButton("Update", QMessageBox.ButtonRole.AcceptRole)
        copy = box.addButton("Update a copy instead", QMessageBox.ButtonRole.ActionRole)
        box.addButton(QMessageBox.StandardButton.Cancel)
        box.setDefaultButton(go)
        box.exec()
        if box.clickedButton() is go:
            self._update_affinity_in(name, path, backup=True)
        elif box.clickedButton() is copy:
            self._update_affinity_copy(entry, payload, version)

    def _update_affinity_from_file(self, entry, version):
        """Update from an Affinity installer he already has (R26), as the old
        Update and AffinityUpdater.sh did: the same backup, setup window and
        checks as Update."""
        name, path = entry["name"], Path(entry["path"]).expanduser()
        start = uistate.start_dir("affinity-installer", Path.home())
        chosen, _ = QFileDialog.getOpenFileName(
            self, "An Affinity installer", start,
            "Installers (*.exe);;All files (*)")
        if not chosen:
            return
        uistate.remember_dir("affinity-installer", chosen)
        where = backups.default_location()
        if QMessageBox.question(
                self, "Update Affinity",
                f"Run {Path(chosen).name} over Affinity {version} in {name}?\n\n"
                f"First Affinity and its settings are backed up (a few GB) to {where}. Then "
                "Serif's setup window opens: click Install in it, and Close when it is done. "
                "Afterwards everything is checked again, and anything the update undid is set "
                f"up again.\n\nUndo update puts {version} back from that backup.") \
                != QMessageBox.StandardButton.Yes:
            return
        self._update_affinity_in(name, path, backup=True, installer=chosen)

    def _update_affinity_copy(self, entry, target, version):
        name = entry["name"]
        self.clone_selected(
            entry, suggested_name=f"{name} {target}"[:64],
            purpose=f"Once it is made, Affinity in the copy is updated to <b>{target}</b>; "
                    f"<b>{name}</b> keeps {version}.",
            then=lambda new_name, new_path: self._update_affinity_in(
                new_name, Path(new_path), backup=False, copy_of=name))

    def _update_affinity_in(self, name, path, *, backup, copy_of=None, installer=None):
        activity = liveness.scan(path)
        if activity.state != liveness.QUIET:
            QMessageBox.information(
                self, "Close it first",
                f"{activity.summary()}\n\nClose Affinity in {name} (and end any "
                "leftovers), then try again.")
            return
        asker = Asker(self)
        options = {"base": registry.base_dir(), "name": name,
                   "affinity_latest": affinityupdate.latest(),
                   "backup_location": str(backups.default_location()),
                   **StatePanel.check_options()}
        if installer:
            options["affinity_installer"] = str(installer)

        def work(_progress, note):
            def say(line):
                prefixlog.write(name, line)
                note(line)
            ctx = setup_engine.Context(prefix=path, log=say, note=note, ask=asker.ask,
                                       options=options)
            try:
                return setup_checks.update_affinity(ctx, backup=backup)
            except setup_engine.InstallError as exc:
                raise RuntimeError(str(exc)) from exc

        def finished(lines, error):
            asker.deleteLater()
            self.refresh()
            self._select_name(name)
            self.state_panel.refresh()
            if error:
                QMessageBox.warning(self, "Update Affinity", f"{name}: {error}")
                return
            self.status.setText(f"{name}: {(lines or ['Affinity updated.'])[0]}")
            QMessageBox.information(self, "Update Affinity", f"{name}: " + "\n\n".join(lines or []))
            if copy_of:
                self._offer_default(name, copy_of)

        self._run_task(name, "Update Affinity", f"Updating Affinity in {name}", work, finished,
                       noted=True)

    def _offer_default(self, name, instead_of):
        """After a copy was updated: make it the Default, on his say."""
        entry = self.reg.by_name(name)
        if not entry:
            return
        try:
            plan = defaultentry.plan(name, entry["path"])
        except FileNotFoundError:
            return
        if QMessageBox.question(
                self, f"Make {name} the Default?",
                f"{name} has the updated Affinity; {instead_of} is as it was.\n\n{plan.summary}",
                QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
                QMessageBox.StandardButton.No) == QMessageBox.StandardButton.Yes:
            self._apply_default(plan)

    def _undo_affinity_update(self, name, path):
        activity = liveness.scan(path)
        if activity.state != liveness.QUIET:
            QMessageBox.information(
                self, "Close it first",
                f"{activity.summary()}\n\nClose Affinity in {name} (and end any "
                "leftovers), then try again.")
            return

        def finished(lines, error):
            self.state_panel.refresh()
            if error:
                QMessageBox.warning(self, "Undo update", f"{name}: {error}")
                return
            self.status.setText((lines or ["Update undone."])[0])
            QMessageBox.information(self, "Undo update", "\n\n".join(lines or []))

        self._run_task(name, "Undo update", f"Putting back the Affinity {name} had before",
                       lambda progress: affinityupdate.undo(name, path, progress=progress), finished)

    def _components_fixed(self, name, notes, done, error):
        prefixlog.write(name, "State panel: " + ("; ".join(notes) or "nothing to do")
                        + (f"; stopped: {error}" if error else ""))
        self.state_panel.refresh()
        if error:
            QMessageBox.warning(self, "Not finished",
                                f"{error}\n\n" + ("Done before it stopped:\n" + "\n".join(notes)
                                                  if notes else "Nothing was changed."))
            return
        if done:
            QMessageBox.information(
                self, "Done",
                "\n".join(f"{c.title}: {b.state.value} → {a.state.value}" for c, b, a in done)
                + "\n\nStart Affinity again to use the changes.")

    def check_fonts_selected(self):
        """The Fonts row of the state panel, from a button: check the selected
        prefix's fonts and repair them when they are not right.

        Fresh prefixes have come out with the core fonts on disk but not
        registered in the 64-bit Fonts keys, and with Microsoft Yahei
        registered from another Wine's folder -- Affinity's bold text then
        falls back to Arial Narrow and Yahei."""
        entry = self.selected_entry()
        if not entry or self._appimage_owns(entry, "Check fonts"):
            return
        name, path = entry["name"], Path(entry["path"]).expanduser()
        fonts = next(c for c in setup_checks.components() if c.key == "fonts")
        if fonts.status(setup_engine.Context(prefix=path)).state is setup_engine.State.OK:
            QMessageBox.information(
                self, "Fonts are fine",
                f"Every core font in {name} is registered, and none is borrowed "
                "from another Wine. Nothing was changed.")
            return
        self.fix_components(["fonts"])

    def forget_selected(self):
        entry = self.selected_entry()
        if not entry:
            return
        reply = QMessageBox.question(
            self,
            "Stop managing",
            f"Remove {entry['name']} from the list?\n\n"
            f"{entry['path']} is left exactly as it is — nothing is deleted.",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            QMessageBox.StandardButton.No,
        )
        if reply != QMessageBox.StandardButton.Yes:
            return
        self.reg.forget(entry["name"])
        self.refresh()


class RenameMoveDialog(SizedDialog):
    """A new name for a prefix, and whether its folder follows.

    Two separate things, said separately, because they differ in what they
    touch. The name is the manager's own: the list, the menu entries it wrote,
    the log and snapshots. The folder is the path every launcher, Wine file
    association and backup names -- moving it rewrites those (each kept beside
    itself as .before-move-*), and needs Affinity closed."""

    FIT_MIN_WIDTH = 560

    def __init__(self, parent, reg, entry):
        super().__init__(parent)
        self.setWindowTitle("Rename / Move prefix")
        self.setModal(True)
        ui.apply(self)
        self.reg = reg
        self.entry = entry
        self.path = Path(entry["path"]).expanduser()
        layout = QVBoxLayout(self)
        layout.addWidget(QLabel("<b>Name</b>"))
        self.field = QLineEdit(entry["name"])
        layout.addWidget(self.field)
        note = QLabel(
            "The name is what this list, the menu entries and the log use. "
            "Renaming changes those, the prefix's snapshots, and the Default's "
            "entries if this is the Default. Nothing in the prefix changes.")
        note.setWordWrap(True)
        note.setObjectName("descriptionLabel")
        layout.addWidget(note)
        layout.addSpacing(8)
        self.move_box = QCheckBox("Also move the folder to match the name")
        layout.addWidget(self.move_box)
        self.move_note = QLabel("")
        self.move_note.setWordWrap(True)
        self.move_note.setObjectName("descriptionLabel")
        layout.addWidget(self.move_note)
        self.problem = QLabel("")
        self.problem.setWordWrap(True)
        layout.addWidget(self.problem)
        self.buttons = QDialogButtonBox(
            QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel)
        self.buttons.accepted.connect(self.accept)
        self.buttons.rejected.connect(self.reject)
        layout.addWidget(self.buttons)
        self.field.textChanged.connect(self._update)
        self.move_box.toggled.connect(self._update)
        self._update()

    def destination(self) -> Path:
        return self.path.parent / registry.dir_name(self.field.text().strip() or "x")

    def _update(self):
        name = self.field.text().strip()
        dest = self.destination()
        problem = ""
        try:
            registry.validate_name(name)
        except registry.InvalidName as exc:
            problem = str(exc)
        else:
            clash = self.reg.by_name(name)
            if clash is not None and clash is not self.entry:
                problem = f"A prefix named {name!r} is already managed."
        same_place = dest == self.path
        self.move_box.setEnabled(not same_place)
        if same_place:
            self.move_note.setText(f"The folder already matches: {self.path}")
        else:
            self.move_note.setText(
                f"{self.path}\n→ {dest}\n\nA rename on the same disk: instant, "
                "nothing is copied. Launchers and menu entries that name the old "
                "folder are rewritten, each kept beside itself as .before-move-*. "
                "Affinity must be closed in it.")
            if self.move_box.isChecked() and dest.exists():
                problem = problem or f"{dest} already exists."
        self.problem.setText(f"<span style='color:#E5484D'>{html.escape(problem)}</span>"
                             if problem else "")
        unchanged = name == self.entry["name"] and not (self.move_box.isChecked() and not same_place)
        self.buttons.button(QDialogButtonBox.StandardButton.Ok).setEnabled(
            not problem and not unchanged)

    def result(self):
        """(new name, destination folder or None)."""
        move = self.move_box.isChecked() and self.move_box.isEnabled()
        return self.field.text().strip(), (self.destination() if move else None)


def _ask_name(parent, suggested, *, title="Name this prefix", label="Name"):
    dialog = QDialog(parent)
    dialog.setWindowTitle(title)
    dialog.setModal(True)
    dialog.setMinimumWidth(460)
    ui.apply(dialog)
    field = QLineEdit(suggested)
    buttons = QDialogButtonBox(
        QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel
    )
    buttons.accepted.connect(dialog.accept)
    buttons.rejected.connect(dialog.reject)
    layout = QVBoxLayout(dialog)
    prompt = QLabel(label)
    prompt.setWordWrap(True)
    layout.addWidget(prompt)
    layout.addWidget(field)
    layout.addWidget(buttons)
    fit_to_contents(dialog, min_width=460)
    accepted = dialog.exec() == QDialog.DialogCode.Accepted
    return field.text().strip(), accepted


def _log_unhandled(kind, value, tb):
    """PyQt aborts the process when an exception escapes a slot and
    sys.excepthook is the default one, so one bug in a timer callback took the
    whole manager down, mid-install. Log it instead and keep going."""
    import traceback
    text = "".join(traceback.format_exception(kind, value, tb))
    print(text, file=sys.stderr)
    try:
        log = registry.manager_dir() / "logs" / "manager-errors.log"
        log.parent.mkdir(parents=True, exist_ok=True)
        with log.open("a", encoding="utf-8") as f:
            f.write(f"[{time.strftime('%Y-%m-%d %H:%M:%S')}] {__version__}\n{text}\n")
    except OSError:
        pass


def main():
    sys.excepthook = _log_unhandled
    app = QApplication(sys.argv)
    # The window's identity on the desktop. Left unset, Wayland is told
    # "python3", the interpreter's name, and the task bar matches that to any
    # menu entry claiming python3 -- Vorta's does -- and shows that program's
    # name and icon.
    # The same name as the menu entry (selfentry.FILE_NAME), so the task bar
    # finds its icon there; on X11 Qt also writes it into
    # _KDE_NET_WM_DESKTOP_FILE and _GTK_APPLICATION_ID.
    app.setApplicationName(selfentry.APP_NAME)
    app.setDesktopFileName(selfentry.APP_ID)
    # Carried by the window itself, for task bars that do not go through a
    # menu entry: X11, and Wayland compositors with the toplevel-icon protocol.
    app.setWindowIcon(QIcon(str(selfentry.ICON_SOURCE)))
    # Before any dialog: a question that pops up while the user is typing
    # elsewhere must not be answered by the next keystroke.
    keyguard.install(app)
    # Style, palette and stylesheet for the whole application, before any
    # window: the conflict dialogs below appear first and must match.
    ui.apply_app(app)

    # Before the window, because the answer can be "do not open one". Two
    # managers means two writers to the prefix list and two of them driving the
    # same package manager; the standalone installer means something outside
    # this window is provisioning a prefix we think we own.
    conflict = singleinstance.check(__version__)
    if not conflict.may_start:
        QMessageBox.critical(None, "Already running", conflict.detail)
        return 1
    if conflict.action == singleinstance.WARN:
        answer = QMessageBox.warning(
            None, "Something else is running",
            conflict.detail + "\n\nStart anyway?",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            QMessageBox.StandardButton.No,
        )
        if answer != QMessageBox.StandardButton.Yes:
            return 1

    singleinstance.acquire(__version__)
    # aboutToQuit rather than a finally: Qt can leave sys.exit(app.exec())
    # by a path that does not unwind this frame.
    app.aboutToQuit.connect(singleinstance.release)

    window = ManagerWindow()
    window.show()
    return app.exec()


if __name__ == "__main__":
    sys.exit(main())
