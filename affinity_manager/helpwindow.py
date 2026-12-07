"""The Help window: the Markdown pages in help/, shown inside the manager.

The same files read properly on GitHub, so there is one source, it works
offline, and it always matches the installed version. Qt's Markdown reader
drops HTML anchors, so a link's #fragment is matched against the headings'
GitHub-style slugs instead: one link works in both places.
"""

from __future__ import annotations

import re
from pathlib import Path

from PyQt6.QtCore import QTimer, QUrl
from PyQt6.QtGui import (
    QColor,
    QFontMetricsF,
    QTextBlockFormat,
    QTextCharFormat,
    QTextCursor,
)
from PyQt6.QtWidgets import (
    QDialog,
    QHBoxLayout,
    QListWidget,
    QTextBrowser,
    QVBoxLayout,
)

from . import opener, ui

HELP_DIR = Path(__file__).resolve().parent.parent / "help"
PAGES = [
    ("Getting started", "getting-started.md"),
    ("The state panel", "state-panel.md"),
    ("Troubleshooting", "troubleshooting.md"),
    ("Components", "components.md"),
]


ONLINE = "https://github.com/jfacemyer/Affinity-on-Linux-Manager/blob/main/help/"


def online(page: str, heading: str = "") -> str:
    """The page on GitHub, at the heading: the same text, for sharing."""
    return ONLINE + page + (f"#{slug(heading)}" if heading else "")


_sections: dict[str, tuple[str, str, str]] | None = None


def about(heading: str, page: str = "components.md") -> tuple[str, str, str]:
    """A section's lead paragraph, as HTML, and its project's name and address
    ("Project: [name](url)"), or "" for each that it does not have."""
    global _sections
    if _sections is None:
        _sections = {}
        try:
            text = (HELP_DIR / page).read_text(encoding="utf-8")
        except OSError:
            text = ""
        for part in re.split(r"^### ", text, flags=re.MULTILINE)[1:]:
            title, _, body = part.partition("\n")
            paras = [x.strip() for x in body.strip().split("\n\n") if x.strip()]
            lead = next((x for x in paras if not x.startswith(("Project:", "-", "#"))), "")
            m = next((re.match(r"Project: \[([^\]]+)\]\(([^)]+)\)", x) for x in paras
                      if x.startswith("Project:")), None)
            html = re.sub(r"\*\*(.+?)\*\*", r"<b>\1</b>", lead.replace("&", "&amp;")
                          .replace("<", "&lt;"))
            html = re.sub(r"`([^`]+)`", r"\1", html)
            _sections[title.strip()] = (html, m[1] if m else "", m[2] if m else "")
    return _sections.get(heading, ("", "", ""))


def slug(heading: str) -> str:
    """GitHub's anchor for a heading: lower case, punctuation dropped,
    spaces to hyphens. "When it refuses" -> "when-it-refuses"."""
    s = re.sub(r"[^\w\- ]", "", heading.strip().lower())
    return s.replace(" ", "-")


# Space above a heading, in lines of body text, by level: a section starts
# clearly apart from the one before it. Qt's Markdown reader gives headings
# barely more room than a paragraph, and style sheets do not reach them.
HEADING_SPACE = {1: 0.6, 2: 2.0, 3: 1.5, 4: 1.0}


class HelpWindow(QDialog):
    def __init__(self, parent=None):
        super().__init__(parent)
        self.setWindowTitle("Affinity on Linux Manager: Help")
        ui.apply(self)
        self.resize(900, 640)
        self.pages = QListWidget()
        self.pages.setMaximumWidth(200)
        for title, _ in PAGES:
            self.pages.addItem(title)
        self.pages.currentRowChanged.connect(lambda row: self.show_page(PAGES[row][1]))
        self.text = QTextBrowser()
        self.text.setOpenLinks(False)           # links are handled in _follow
        self.text.anchorClicked.connect(self._follow)
        row = QHBoxLayout()
        row.addWidget(self.pages)
        row.addWidget(self.text, 1)
        lay = QVBoxLayout(self)
        lay.addLayout(row)
        self.current = ""

    def show_page(self, name: str, fragment: str = "") -> None:
        if name != self.current:
            path = HELP_DIR / name
            try:
                self.text.setMarkdown(path.read_text(encoding="utf-8"))
            except OSError as exc:
                self.text.setPlainText(f"The help page {path} could not be read: {exc}")
                return
            self._color_links()
            self._space_headings()
            self.current = name
            names = [p for _, p in PAGES]
            if name in names and self.pages.currentRow() != names.index(name):
                self.pages.blockSignals(True)
                self.pages.setCurrentRow(names.index(name))
                self.pages.blockSignals(False)
        self.scroll_to(fragment)

    def scroll_to(self, fragment: str) -> bool:
        """Put the heading whose slug is fragment at the top; "" is the top."""
        bar = self.text.verticalScrollBar()
        if not fragment:
            if bar is not None:
                bar.setValue(0)
            return True
        doc = self.text.document()
        if doc is None:
            return False
        block = doc.begin()
        while block.isValid():
            if block.blockFormat().headingLevel() and slug(block.text()) == fragment:
                self.text.setTextCursor(QTextCursor(block))
                self._scroll_block(block)
                # A window not yet shown is laid out at another width and has no
                # scroll range: measure and scroll again once it is shown.
                QTimer.singleShot(0, lambda b=block: self._scroll_block(b))
                return True
            block = block.next()
        return False

    def _space_headings(self) -> None:
        doc = self.text.document()
        if doc is None:
            return
        line = QFontMetricsF(self.text.font()).lineSpacing()
        cursor = QTextCursor(doc)
        block = doc.begin()
        first = True
        while block.isValid():
            level = block.blockFormat().headingLevel()
            if level and not first:
                fmt = QTextBlockFormat()
                fmt.setTopMargin(line * HEADING_SPACE.get(level, 1.0))
                cursor.setPosition(block.position())
                cursor.mergeBlockFormat(fmt)
            first = False
            block = block.next()

    def _color_links(self) -> None:
        """Qt's Markdown reader paints links in the application palette's
        link color when it reads the page (pure blue, unreadable on the dark
        theme); repaint them in the theme's. System keeps the desktop's."""
        link = (ui.colors() or {}).get("blue_text")
        doc = self.text.document()
        if not link or doc is None:
            return
        fmt = QTextCharFormat()
        fmt.setForeground(QColor(link))
        block = doc.begin()
        while block.isValid():
            it = block.begin()
            while not it.atEnd():
                frag = it.fragment()
                if frag.isValid() and frag.charFormat().isAnchor():
                    cursor = QTextCursor(doc)
                    cursor.setPosition(frag.position())
                    cursor.setPosition(frag.position() + frag.length(), QTextCursor.MoveMode.KeepAnchor)
                    cursor.mergeCharFormat(fmt)
                it += 1
            block = block.next()

    def _scroll_block(self, block) -> None:
        doc, bar = self.text.document(), self.text.verticalScrollBar()
        layout = doc.documentLayout() if doc is not None else None
        if bar is not None and layout is not None and block.isValid():
            bar.setValue(int(layout.blockBoundingRect(block).top()))

    def _follow(self, url: QUrl) -> None:
        if url.scheme() in ("http", "https", "mailto"):
            opener.open_url(url)
            return
        name = Path(url.path()).name or self.current
        self.show_page(name, url.fragment())


_window: HelpWindow | None = None


def show(parent=None, page: str = "getting-started.md", fragment: str = "") -> HelpWindow:
    """One Help window, raised and turned to the page asked for."""
    global _window
    if _window is None:
        _window = HelpWindow(parent)
    _window.show_page(page, fragment)
    _window.show()
    _window.raise_()
    _window.activateWindow()
    return _window
