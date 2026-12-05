"""The help pages (step 6): all there, every link between them lands on a
real page and heading, and every state panel row has its entry."""
import os
import re

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
from PyQt6.QtWidgets import QApplication

from affinity_manager import helpwindow
from affinity_manager.setup import checks

QAPP = QApplication.instance() or QApplication([])


@pytest.fixture
def window():
    w = helpwindow.HelpWindow()
    yield w
    w.close()


def headings(name):
    text = (helpwindow.HELP_DIR / name).read_text()
    return {helpwindow.slug(m) for m in re.findall(r"^#+ (.+)$", text, re.MULTILINE)}


def test_every_page_is_there_and_loads(window):
    for _, name in helpwindow.PAGES:
        window.show_page(name)
        assert window.current == name and len(window.text.toPlainText()) > 200


def test_every_link_between_pages_lands(window):
    for _, name in helpwindow.PAGES:
        text = (helpwindow.HELP_DIR / name).read_text()
        for target in re.findall(r"\]\(([^)]+)\)", text):
            if target.startswith(("http://", "https://")):
                continue
            page, _, fragment = target.partition("#")
            page = page or name
            assert (helpwindow.HELP_DIR / page).is_file(), f"{name}: {target}"
            if fragment:
                assert fragment in headings(page), f"{name}: {target}"
                window.show_page(page)
                assert window.scroll_to(fragment)


def test_every_component_has_an_entry(window):
    window.show_page("components.md")
    for comp in checks.components():
        assert window.scroll_to(helpwindow.slug(comp.title)), comp.title


def test_slugs_match_githubs():
    assert helpwindow.slug("When it refuses") == "when-it-refuses"
    assert helpwindow.slug(".NET Framework 4.8") == "net-framework-48"
    assert helpwindow.slug("Affinity on Linux loader") == "affinity-on-linux-loader"


def test_the_pages_have_no_double_spaces():
    for _, name in helpwindow.PAGES:
        for n, line in enumerate((helpwindow.HELP_DIR / name).read_text().splitlines(), 1):
            body = line.lstrip(" ")             # list continuation indents are Markdown
            assert "  " not in body and not line.endswith(" "), f"{name}:{n}"
