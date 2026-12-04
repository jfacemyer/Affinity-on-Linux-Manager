"""The manager's look: the AoLM themes, or the desktop's own.

AoLM Dark (the default) and AoLM Light are the manager's own: dark or light
gray, with blue and gold highlights. Each is one table of colors
(PALETTES), applied twice -- as a Qt palette, so every widget Qt draws is
colored, including ones written later; and through one stylesheet template,
for the few things a palette cannot do (rounded cards, the top bar, the
primary button). A new screen is themed by using the existing object names,
not by writing more stylesheet.

System changes nothing: the desktop's style and palette, high contrast
included, are left alone.

Every text color here clears WCAG AA (4.5:1) against the background it sits
on; tests/test_theme.py measures them. The brand blue #1177DD falls just short
under white text (4.46), so filled buttons and selections use #0F6BC6.

The two widgets below still come from the installer until it is folded in.
"""

from __future__ import annotations

import os
import string

from PyQt6.QtCore import Qt

from . import aol, settings

THEMES = ("aolm-dark", "aolm-light", "system")
DISPLAY_NAMES = {"aolm-dark": "AoLM Dark", "aolm-light": "AoLM Light", "system": "System"}
DEFAULT_THEME = "aolm-dark"
# What the old installer-borrowed themes become, so a saved choice carries over.
LEGACY = {"mattscreative": "aolm-dark", "dark": "aolm-dark", "light": "aolm-light"}

PALETTES: dict[str, dict[str, str]] = {
    "aolm-dark": {
        "bg": "#2B2D31",          # the window
        "surface": "#33363B",     # cards, the top bar
        "base": "#222427",        # lists, text fields, the log
        "alt": "#282A2E",         # alternate list rows
        "raised": "#3C4046",      # buttons
        "raised_hover": "#474B52",
        "border": "#4A4E55",
        "text": "#E8E9EB",
        "dim": "#A9ADB4",         # captions, secondary text
        "faint": "#7A7E86",       # disabled
        "blue": "#1177DD",        # focus, borders, the logo's blue
        "blue_fill": "#0F6BC6",   # filled buttons and selections (white text)
        "blue_text": "#5AA8FF",   # headings and links on this background
        "gold": "#FFCC00",
        "on_gold": "#1E1F22",
        "ok": "#5CC98A",
        "warn": "#FFCC00",
        "bad": "#FF7A70",
        "danger": "#C0392B",
        "danger_hover": "#D64535",
        "scroll": "#4A4E55",
        "scroll_hover": "#5C616A",
    },
    "aolm-light": {
        "bg": "#E6E7EA",
        "surface": "#F0F1F3",
        "base": "#FAFAFB",
        "alt": "#F1F2F4",
        "raised": "#D9DBDF",
        "raised_hover": "#CDD0D5",
        "border": "#B3B7BE",
        "text": "#1E1F22",
        "dim": "#4C5057",
        "faint": "#8A8E95",
        "blue": "#1177DD",
        "blue_fill": "#0F6BC6",
        "blue_text": "#0055AA",
        "gold": "#EEBB00",
        "on_gold": "#1E1F22",
        "ok": "#1B6E41",
        "warn": "#7A5700",        # gold is too pale for text on light gray
        "bad": "#A8231B",
        "danger": "#B3261E",
        "danger_hover": "#C8342B",
        "scroll": "#B3B7BE",
        "scroll_hover": "#9DA2AA",
    },
}

# The text colors and what each sits on, for the contrast test.
TEXT_PAIRS = (("text", "bg"), ("text", "surface"), ("text", "base"), ("dim", "bg"),
              ("dim", "surface"), ("blue_text", "bg"), ("blue_text", "surface"),
              ("ok", "bg"), ("warn", "bg"), ("bad", "bg"), ("on_gold", "gold"))

_TEMPLATE = """
QWidget { background-color: $bg; color: $text; font-size: 13px; }
QMainWindow, QDialog, QMessageBox { background-color: $bg; }
QWidget#contentArea, QScrollArea, QScrollArea > QWidget > QWidget { background-color: $bg; }
QScrollArea { border: none; }

QFrame#topBar { background-color: $surface; border: none; border-bottom: 2px solid $gold; }
QFrame#topBar QLabel { background: transparent; }
QLabel#titleLabel { font-size: 18px; font-weight: 600; color: $text; }
QFrame#updateBar { background-color: $surface; border: none; border-left: 4px solid $gold; }
QFrame#updateBar QLabel { background: transparent; }

QFrame#buttonCard, QFrame#statusCard { background-color: $surface; border: 1px solid $border;
    border-radius: 10px; }
QFrame#buttonCard QLabel, QFrame#statusCard QLabel { background: transparent; }
QLabel#sectionTitle, QLabel#statusTitle { font-size: 15px; font-weight: 600; color: $blue_text;
    background: transparent; }
QLabel#descriptionLabel, QLabel#statusText, QLabel#cardCaption { color: $dim;
    background: transparent; border: none; }
QLabel#cautionText { color: $warn; background: transparent; }

QPushButton { background-color: $raised; color: $text; border: 1px solid $border;
    border-radius: 6px; padding: 7px 14px; }
QPushButton:hover { background-color: $raised_hover; }
QPushButton:pressed { background-color: $border; }
QPushButton:focus { border: 1px solid $blue; }
QPushButton:disabled { color: $faint; background-color: $bg; border-color: $raised; }
QPushButton[class="primary"], QPushButton#okButton { background-color: $blue_fill; color: #FFFFFF;
    border: 1px solid $blue_fill; font-weight: 600; }
QPushButton[class="primary"]:hover, QPushButton#okButton:hover { background-color: $gold;
    color: $on_gold; border-color: $gold; }
QPushButton[class="primary"]:disabled, QPushButton#okButton:disabled { background-color: $raised;
    color: $faint; border-color: $raised; }
QPushButton[class="danger"] { background-color: $danger; color: #FFFFFF; border-color: $danger; }
QPushButton[class="danger"]:hover { background-color: $danger_hover; }
QPushButton[class="danger"]:disabled { background-color: $raised; color: $faint; border-color: $raised; }
QPushButton#themeToggle, QPushButton#zoomButton { padding: 5px 12px; }

QLineEdit, QSpinBox, QPlainTextEdit, QTextEdit { background-color: $base; color: $text;
    border: 1px solid $border; border-radius: 6px; padding: 6px;
    selection-background-color: $blue_fill; selection-color: #FFFFFF; }
QLineEdit:focus, QSpinBox:focus, QPlainTextEdit:focus, QTextEdit:focus { border-color: $blue; }
QComboBox { background-color: $raised; color: $text; border: 1px solid $border;
    border-radius: 6px; padding: 5px 10px; combobox-popup: 0; }
QComboBox:hover { border-color: $blue; }
QComboBox:disabled { color: $faint; }
QComboBox::drop-down { border: 0; width: 22px; }
QComboBox QAbstractItemView { background-color: $base; color: $text; border: 1px solid $border;
    outline: 0; padding: 4px; selection-background-color: $blue_fill; selection-color: #FFFFFF; }
QComboBox QAbstractItemView::item { min-height: 26px; padding: 0 8px; }

QTreeWidget, QTreeView, QListView, QTableView { background-color: $base; color: $text;
    alternate-background-color: $alt; border: 1px solid $border; border-radius: 8px; outline: 0; }
QTreeView::item, QListView::item { padding: 6px 4px; }
QTreeView::item:selected, QListView::item:selected { background-color: $blue_fill; color: #FFFFFF; }
QTreeView::item:hover:!selected, QListView::item:hover:!selected { background-color: $alt; }
QHeaderView::section { background-color: $surface; color: $dim; border: 0;
    border-bottom: 1px solid $border; padding: 6px; }

QProgressBar { background-color: $base; border: 1px solid $border; border-radius: 5px;
    text-align: center; color: $text; min-height: 10px; }
QProgressBar::chunk { background-color: $blue; border-radius: 4px; }

QGroupBox { border: 1px solid $border; border-radius: 8px; margin-top: 14px; padding-top: 8px; }
QGroupBox::title { subcontrol-origin: margin; left: 10px; padding: 0 4px; color: $blue_text; }
QTabWidget::pane { border: 1px solid $border; border-radius: 6px; }
QTabBar::tab { background: $raised; color: $dim; padding: 6px 14px; border: 1px solid $border;
    border-bottom: none; border-top-left-radius: 6px; border-top-right-radius: 6px; }
QTabBar::tab:selected { background: $surface; color: $text; border-bottom: 2px solid $gold; }

QMenu { background-color: $base; color: $text; border: 1px solid $border; padding: 4px; }
QMenu::item { padding: 6px 18px; }
QMenu::item:selected { background-color: $blue_fill; color: #FFFFFF; }
QToolTip { background-color: $surface; color: $text; border: 1px solid $blue; padding: 5px; }

QScrollBar:vertical { background: transparent; width: 10px; margin: 0; }
QScrollBar:horizontal { background: transparent; height: 10px; margin: 0; }
QScrollBar::handle:vertical { background: $scroll; border-radius: 5px; min-height: 30px; }
QScrollBar::handle:horizontal { background: $scroll; border-radius: 5px; min-width: 30px; }
QScrollBar::handle:hover { background: $scroll_hover; }
QScrollBar::add-line, QScrollBar::sub-line { width: 0; height: 0; }
QScrollBar::add-page, QScrollBar::sub-page { background: none; }

QCheckBox { spacing: 8px; background: transparent; }
"""

# The few rules System still needs: heading sizes, and a caption must not sit
# on a band of its own. Sizes and weights only -- no colors.
_SYSTEM = """
QLabel#titleLabel { font-size: 18px; font-weight: 600; }
QLabel#sectionTitle, QLabel#statusTitle { font-size: 15px; font-weight: 600; }
QLabel#cardCaption { background: transparent; border: none; }
"""

_stylesheet_cache: dict[str, str] = {}
_system_look: dict[str, object] = {}


# The installer's own widgets. Resolved on use rather than at import, so that
# a manager whose installer cannot be found still starts and can say so.
def log_widget_class():
    return aol.module().ZoomableTextEdit


def spinner_class():
    return aol.module().ProgressSpinner


def _cached_svg(name: str, svg: str) -> str:
    try:
        base = os.environ.get("XDG_CACHE_HOME", "").strip() or \
            os.path.join(os.path.expanduser("~"), ".cache")
        path = os.path.join(base, "AffinityOnLinux", "manager-ui", name)
        os.makedirs(os.path.dirname(path), exist_ok=True)
        try:
            with open(path) as f:
                current = f.read()
        except OSError:
            current = ""
        if current != svg:
            with open(path, "w") as f:
                f.write(svg)
        return path
    except OSError:
        return ""


_CHECK_SVG = (
    '<svg xmlns="http://www.w3.org/2000/svg" width="16" height="16" '
    'viewBox="0 0 16 16"><path d="M3.2 8.4l3 3 6.6-7" fill="none" '
    'stroke="#FFFFFF" stroke-width="2.2" stroke-linecap="round" '
    'stroke-linejoin="round"/></svg>')


def _checkbox_rules(c: dict[str, str]) -> str:
    """A visible box in both AoLM themes, blue with a white tick when ticked.
    Fusion otherwise draws an unticked box in the background color, so the
    tick that arms Remove read as a sentence. The same box for the tick column
    of a list, which a view draws itself."""
    image = _cached_svg("check.svg", _CHECK_SVG)
    tick = f' image: url("{image}");' if image else ""
    rules = []
    for widget in ("QCheckBox", "QTreeView", "QListView"):
        rules.append(f"""
{widget}::indicator {{ width: 16px; height: 16px; border-radius: 3px;
    border: 2px solid {c["dim"]}; background: {c["base"]}; }}
{widget}::indicator:hover {{ border-color: {c["blue"]}; }}
{widget}::indicator:checked {{ background: {c["blue_fill"]}; border-color: {c["blue_fill"]};{tick} }}
{widget}::indicator:indeterminate {{ background: {c["blue"]}; border-color: {c["blue_fill"]}; }}
{widget}::indicator:disabled {{ border-color: {c["faint"]}; }}
{widget}::indicator:checked:disabled {{ background: {c["faint"]}; border-color: {c["faint"]}; }}""")
    return "".join(rules) + "\n"


def _arrow_rules(theme: str, c: dict[str, str]) -> str:
    """The dropdown arrow: styling a QComboBox's border takes Fusion's away."""
    svg = ('<svg xmlns="http://www.w3.org/2000/svg" width="12" height="12" '
           'viewBox="0 0 12 12"><path d="M2.5 4.5l3.5 3.5 3.5-3.5" fill="none" '
           f'stroke="{c["text"]}" stroke-width="1.8" stroke-linecap="round" '
           'stroke-linejoin="round"/></svg>')
    image = _cached_svg(f"arrow-{theme}.svg", svg)
    if not image:
        return ""
    return f'\nQComboBox::down-arrow {{ image: url("{image}"); width: 12px; height: 12px; }}\n'


def current_theme() -> str:
    theme = settings.get("theme", DEFAULT_THEME)
    theme = LEGACY.get(theme, theme)
    return theme if theme in THEMES else DEFAULT_THEME


def set_theme(theme: str) -> None:
    if theme in THEMES:
        settings.set("theme", theme)


def next_theme(theme: str | None = None) -> str:
    theme = theme or current_theme()
    return THEMES[(THEMES.index(theme) + 1) % len(THEMES)]


def colors(theme: str | None = None) -> dict[str, str] | None:
    """The theme's color table; None for System, which has none of its own."""
    return PALETTES.get(theme or current_theme())


def stylesheet(theme: str | None = None) -> str:
    theme = theme or current_theme()
    if theme not in _stylesheet_cache:
        c = PALETTES.get(theme)
        if c is None:
            css = _SYSTEM
        else:
            css = (string.Template(_TEMPLATE).substitute(c)
                   + _checkbox_rules(c) + _arrow_rules(theme, c))
        _stylesheet_cache[theme] = css
    return _stylesheet_cache[theme]


def palette(theme: str | None = None):
    """The QPalette for an AoLM theme, so what the stylesheet does not reach
    -- message boxes, native menus, Qt's own drawing -- matches it."""
    from PyQt6.QtGui import QColor, QPalette
    c = PALETTES[theme or current_theme()]
    pal = QPalette()
    role, group = QPalette.ColorRole, QPalette.ColorGroup
    for r, key in ((role.Window, "bg"), (role.WindowText, "text"), (role.Base, "base"),
                   (role.AlternateBase, "alt"), (role.Text, "text"), (role.Button, "raised"),
                   (role.ButtonText, "text"), (role.ToolTipBase, "surface"),
                   (role.ToolTipText, "text"), (role.PlaceholderText, "faint"),
                   (role.Highlight, "blue_fill"), (role.Link, "blue_text"),
                   (role.LinkVisited, "blue_text"), (role.Mid, "border"), (role.Dark, "border"),
                   (role.Light, "raised_hover"), (role.Midlight, "raised")):
        pal.setColor(r, QColor(c[key]))
    pal.setColor(role.HighlightedText, QColor("#FFFFFF"))
    pal.setColor(role.BrightText, QColor(c["gold"]))
    for r in (role.WindowText, role.Text, role.ButtonText):
        pal.setColor(group.Disabled, r, QColor(c["faint"]))
    return pal


def apply_app(app, theme: str | None = None) -> None:
    """The whole application: style, palette and stylesheet. System puts back
    the style and palette the desktop gave, recorded on the first call."""
    from PyQt6.QtWidgets import QStyleFactory
    theme = theme or current_theme()
    if not _system_look:
        _system_look["style"] = app.style().name()
        _system_look["palette"] = app.palette()
    if theme in PALETTES:
        fusion = QStyleFactory.create("Fusion")
        if fusion is not None:
            app.setStyle(fusion)
        app.setPalette(palette(theme))
    else:
        native = QStyleFactory.create(str(_system_look["style"]))
        if native is not None:
            app.setStyle(native)
        app.setPalette(_system_look["palette"])
    app.setStyleSheet(stylesheet(theme))


def apply(widget, theme: str | None = None) -> None:
    widget.setStyleSheet(stylesheet(theme))
    widget.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)

