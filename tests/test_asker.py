"""The window's Asker: a question from a worker thread, answered on the UI thread."""
import os

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PyQt6.QtCore import QEventLoop, QThread, QTimer
from PyQt6.QtWidgets import QApplication, QMessageBox, QWidget

import AffinityLinuxManager as app

QAPP = QApplication.instance() or QApplication([])


def test_a_worker_gets_the_ui_threads_answer(monkeypatch):
    seen = []

    def question(parent, title, text, buttons, default):
        seen.append((title, QThread.currentThread() is QAPP.thread()))
        return QMessageBox.StandardButton.Yes

    monkeypatch.setattr(app.QMessageBox, "question", question)
    owner = QWidget()
    asker = app.Asker(owner)
    answers = []

    class Worker(QThread):
        def run(self):
            answers.append(asker.ask("Install from the MSI?", "text"))

    worker = Worker()
    loop = QEventLoop()
    worker.finished.connect(loop.quit)
    QTimer.singleShot(5000, loop.quit)
    worker.start()
    loop.exec()
    worker.wait(1000)
    assert answers == [True]
    assert seen == [("Install from the MSI?", True)]        # shown on the UI thread
