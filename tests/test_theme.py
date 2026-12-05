"""The AoLM themes and System: complete, readable, and a saved choice carries over."""
import re
from pathlib import Path

import pytest

from affinity_manager import settings, ui


def luminance(hex_color: str) -> float:
    h = hex_color.lstrip("#")
    channels = [int(h[i:i + 2], 16) / 255 for i in (0, 2, 4)]
    linear = [c / 12.92 if c <= 0.03928 else ((c + 0.055) / 1.055) ** 2.4 for c in channels]
    return 0.2126 * linear[0] + 0.7152 * linear[1] + 0.0722 * linear[2]


def contrast(a: str, b: str) -> float:
    hi, lo = sorted((luminance(a), luminance(b)), reverse=True)
    return (hi + 0.05) / (lo + 0.05)


@pytest.mark.parametrize("theme", sorted(ui.PALETTES))
def test_every_text_color_clears_wcag_aa(theme):
    c = ui.PALETTES[theme]
    for fg, bg in ui.TEXT_PAIRS:
        assert contrast(c[fg], c[bg]) >= 4.5, f"{theme}: {fg} on {bg} is {contrast(c[fg], c[bg]):.2f}"
    assert contrast("#FFFFFF", c["blue_fill"]) >= 4.5     # white on a filled button or selection
    assert contrast("#FFFFFF", c["danger"]) >= 4.5


def test_both_aolm_palettes_have_the_same_keys():
    dark, light = (set(ui.PALETTES[t]) for t in ("aolm-dark", "aolm-light"))
    assert dark == light


@pytest.mark.parametrize("theme", sorted(ui.PALETTES))
def test_the_stylesheet_is_filled_in(theme, tmp_path, monkeypatch):
    monkeypatch.setenv("XDG_CACHE_HOME", str(tmp_path))
    ui._stylesheet_cache.clear()
    css = ui.stylesheet(theme)
    assert "$" not in css                                   # no placeholder left unfilled
    assert ui.PALETTES[theme]["gold"] in css and ui.PALETTES[theme]["blue_fill"] in css
    for name in ("topBar", "buttonCard", "statusCard", "descriptionLabel", "okButton", "updateBar"):
        assert name in css
    assert css.count("{") == css.count("}")


def test_system_leaves_the_desktop_alone():
    ui._stylesheet_cache.clear()
    css = ui.stylesheet("system")
    assert not re.search(r"#[0-9A-Fa-f]{6}", css)          # no colors of its own
    assert ui.colors("system") is None


@pytest.mark.parametrize("saved, now", [("mattscreative", "aolm-dark"), ("dark", "aolm-dark"),
                                        ("light", "aolm-light"), (None, "aolm-dark"),
                                        ("nonsense", "aolm-dark"), ("system", "system")])
def test_a_saved_choice_carries_over(saved, now, monkeypatch):
    monkeypatch.setattr(settings, "get", lambda k, d=None: saved if saved is not None else d)
    assert ui.current_theme() == now


def test_the_theme_is_chosen_in_settings_not_the_top_bar():
    source = (Path(__file__).resolve().parents[1] / "AffinityLinuxManager.py").read_text()
    assert "theme_button" not in source and "cycle_theme" not in source
    assert 'form.addRow("Theme", self.theme)' in source
