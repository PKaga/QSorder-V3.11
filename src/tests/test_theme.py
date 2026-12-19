"""Theme tests (no Qt needed)."""
import re
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

import theme  # noqa: E402

PAIRS = [("text", "background"), ("text", "panel"), ("text", "input"), ("text", "table_bg"),
         ("button_text", "button"), ("primary_text", "primary"), ("danger_text", "danger"),
         ("selection_text", "selection"), ("muted", "background"), ("accent", "panel"),
         ("status_on", "panel"), ("status_busy", "panel"), ("status_error", "panel")]


@pytest.mark.parametrize("t", theme.BUILTIN.values(), ids=lambda t: t.name)
def test_builtin_complete_and_readable(t):
    assert set(t.colors) == set(theme.TOKENS)
    for fg, bg in PAIRS:
        assert theme.contrast(t.colors[fg], t.colors[bg]) >= 4.5, (t.name, fg, bg)
    sheet = theme.build_stylesheet(t.colors)
    assert "${" not in sheet and "$" not in sheet


@pytest.mark.parametrize("t", theme.BUILTIN.values(), ids=lambda t: t.name)
def test_roundtrip(t):
    loaded, warnings = theme.from_xml(theme.to_xml(t))
    assert loaded.name == t.name and loaded.colors == t.colors and not warnings


def test_colorblind_status_colors_differ_by_lightness_or_hue():
    c = theme.COLORBLIND.colors
    assert len({c["status_on"], c["status_busy"], c["status_error"]}) == 3
    # not the red/green pair that is confused most often
    assert c["status_on"] != "#5fd38d" and not c["status_on"].startswith("#0")


def test_example_file_is_valid_and_complete():
    loaded, warnings = theme.from_xml((ROOT / "themes" / "example-amber.xml").read_bytes())
    assert not warnings and loaded.name.startswith("Example")
    assert set(re.findall(r'<color name="(\w+)"', (ROOT / "themes" / "example-amber.xml").read_text())) \
        == set(theme.TOKENS)
    assert theme.contrast(loaded.colors["primary_text"], loaded.colors["primary"]) >= 4.5


def test_missing_and_unknown_colors():
    xml = ('<qsorder-theme base="Light" name="Mine"><color name="accent" value="#F00"/>'
           '<color name="nonsense" value="#000000"/></qsorder-theme>')
    loaded, warnings = theme.from_xml(xml)
    assert loaded.colors["accent"] == "#ff0000"
    assert loaded.colors["background"] == theme.LIGHT.colors["background"]
    assert len(warnings) == 1 and "nonsense" in warnings[0]


@pytest.mark.parametrize("xml", [
    "not xml", "<other/>", '<qsorder-theme><color name="text" value="red"/></qsorder-theme>',
    '<!DOCTYPE x [<!ENTITY a "b">]><qsorder-theme/>',
])
def test_bad_files_are_rejected(xml):
    with pytest.raises(theme.ThemeError):
        theme.from_xml(xml)


def test_special_characters_in_name():
    t = theme.DARK.copy('My "dark" <theme> & co')
    assert theme.from_xml(theme.to_xml(t))[0].name == t.name
