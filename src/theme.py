"""Colour themes: built-in themes, XML load/save and the Qt style sheet generator.

A theme is a set of named colours (see TOKENS). Everything else (hover colours,
disabled colours, ...) is derived from them, so a theme file stays short and easy to edit.
This module does not need Qt, which keeps it testable.
"""

from __future__ import annotations

import re
import xml.etree.ElementTree as ET
from dataclasses import dataclass, field
from string import Template
from xml.sax.saxutils import quoteattr

FORMAT_VERSION = "1"
ROOT_TAG = "qsorder-theme"

# name -> description (the description is written as a comment into saved files)
TOKENS: dict[str, str] = {
    "background": "Window background",
    "text": "Normal text",
    "muted": "Secondary text, table headers, captions",
    "chrome": "Menu bar, status bar and the separators between docks",
    "panel": "Cards, group boxes, menus",
    "title_bar": "Dock title bars and table header",
    "input": "Input fields and the log",
    "border": "Borders of input fields, slider grooves",
    "accent": "Headings, dock titles, big numbers, focus frame",
    "selection": "Selected table row and selected list entries",
    "selection_text": "Text on selected rows",
    "hover": "Highlighted menu entry",
    "button": "Normal buttons",
    "button_text": "Text on normal buttons",
    "primary": "Main action button (Start / Play), checked boxes, slider fill",
    "primary_text": "Text on the main action button",
    "danger": "Stop button",
    "danger_text": "Text on the stop button",
    "status_on": "Status 'Recording'",
    "status_busy": "Status 'Starting' / 'Stopping'",
    "status_error": "Status 'Error'",
    "table_bg": "Table rows",
    "table_alt": "Alternate table rows",
    "check_border": "Border of check boxes",
    "slider_handle": "Slider handle",
    "scroll_handle": "Scroll bar handle",
}

_HEX = re.compile(r"^#([0-9a-fA-F]{3}|[0-9a-fA-F]{6})$")


class ThemeError(ValueError):
    """The theme file cannot be used."""


def normalize_color(value: str) -> str:
    """'#abc' or '#aabbcc' -> '#aabbcc' (lower case). Raises ThemeError."""
    text = str(value).strip()
    if not _HEX.match(text):
        raise ThemeError(f"not a colour (use #RRGGBB): {value!r}")
    if len(text) == 4:
        text = "#" + "".join(c * 2 for c in text[1:])
    return text.lower()


def _rgb(color: str) -> tuple[int, int, int]:
    return int(color[1:3], 16), int(color[3:5], 16), int(color[5:7], 16)


def mix(a: str, b: str, amount: float) -> str:
    """Blend colour a towards colour b (amount 0 = a, 1 = b)."""
    ra, rb = _rgb(a), _rgb(b)
    return "#" + "".join(f"{round(x + (y - x) * amount):02x}" for x, y in zip(ra, rb))


def luminance(color: str) -> float:
    def channel(value: int) -> float:
        v = value / 255
        return v / 12.92 if v <= 0.03928 else ((v + 0.055) / 1.055) ** 2.4
    r, g, b = (channel(x) for x in _rgb(color))
    return 0.2126 * r + 0.7152 * g + 0.0722 * b


def contrast(a: str, b: str) -> float:
    """WCAG contrast ratio, 1 (none) to 21 (black on white)."""
    high, low = sorted((luminance(a), luminance(b)), reverse=True)
    return (high + 0.05) / (low + 0.05)


@dataclass
class Theme:
    name: str
    colors: dict[str, str] = field(default_factory=dict)

    def copy(self, name: str | None = None) -> "Theme":
        return Theme(name or self.name, dict(self.colors))


# ---- built-in themes ----------------------------------------------------------------
DARK = Theme("Dark", {
    "background": "#14181f", "text": "#e6e9ef", "muted": "#9aa3b5", "chrome": "#0e1116",
    "panel": "#1c222c", "title_bar": "#222937", "input": "#0f131a", "border": "#2c3444",
    "accent": "#5eb1ff", "selection": "#2f6fb3", "selection_text": "#ffffff",
    "hover": "#243247", "button": "#2a3240", "button_text": "#e6e9ef",
    "primary": "#2a72c4", "primary_text": "#ffffff", "danger": "#a8434b",
    "danger_text": "#ffffff", "status_on": "#5fd38d", "status_busy": "#f0c060",
    "status_error": "#ff7b84", "table_bg": "#171c25", "table_alt": "#1c222c",
    "check_border": "#66728a", "slider_handle": "#e6e9ef", "scroll_handle": "#333c4d",
})

LIGHT = Theme("Light", {
    "background": "#f4f6fa", "text": "#1d2330", "muted": "#566074", "chrome": "#e1e7f0",
    "panel": "#ffffff", "title_bar": "#dbe2ee", "input": "#ffffff", "border": "#b4bed0",
    "accent": "#0b5cad", "selection": "#1f65b5", "selection_text": "#ffffff",
    "hover": "#d3e2f6", "button": "#e2e8f1", "button_text": "#1d2330",
    "primary": "#1f65b5", "primary_text": "#ffffff", "danger": "#b3261e",
    "danger_text": "#ffffff", "status_on": "#17702f", "status_busy": "#8a5a00",
    "status_error": "#b3261e", "table_bg": "#ffffff", "table_alt": "#eef2f8",
    "check_border": "#66728a", "slider_handle": "#1d2330", "scroll_handle": "#b6bfcf",
})

# Okabe-Ito palette: blue/orange/yellow stay distinguishable with the common
# forms of colour blindness (protanopia, deuteranopia, tritanopia). The status
# is also always shown as text, never by colour alone.
COLORBLIND = Theme("Colorblind", {
    "background": "#1b1d21", "text": "#f2f2f2", "muted": "#b0b4bc", "chrome": "#121316",
    "panel": "#25282e", "title_bar": "#2e3239", "input": "#131417", "border": "#565b66",
    "accent": "#56b4e9", "selection": "#0072b2", "selection_text": "#ffffff",
    "hover": "#34495e", "button": "#383d46", "button_text": "#f2f2f2",
    "primary": "#0072b2", "primary_text": "#ffffff", "danger": "#e69f00",
    "danger_text": "#111111", "status_on": "#56b4e9", "status_busy": "#f0e442",
    "status_error": "#e69f00", "table_bg": "#1f2226", "table_alt": "#272a30",
    "check_border": "#9aa0ab", "slider_handle": "#f2f2f2", "scroll_handle": "#4a505b",
})

BUILTIN = {theme.name: theme for theme in (DARK, LIGHT, COLORBLIND)}


# ---- XML ------------------------------------------------------------------------------
def to_xml(theme: Theme) -> str:
    lines = [
        '<?xml version="1.0" encoding="UTF-8"?>',
        "<!-- QSOrder colour theme. Edit the colour values (#RRGGBB) and load the file",
        "     with Theme > Load theme from XML ... Colours you leave out are taken from",
        "     the theme named in 'base' (Dark, Light or Colorblind). -->",
        f"<{ROOT_TAG} version={quoteattr(FORMAT_VERSION)} name={quoteattr(theme.name)}"
        f" base={quoteattr(_base_of(theme))}>",
    ]
    for token, description in TOKENS.items():
        value = theme.colors.get(token, DARK.colors[token])
        lines.append(f"  <!-- {description} -->")
        lines.append(f"  <color name={quoteattr(token)} value={quoteattr(value)}/>")
    lines.append(f"</{ROOT_TAG}>")
    return "\n".join(lines) + "\n"


def _base_of(theme: Theme) -> str:
    """The built-in theme that is most similar to this one (used as fallback)."""
    best = min(BUILTIN.values(), key=lambda b: sum(
        theme.colors.get(k) != v for k, v in b.colors.items()))
    return best.name


def from_xml(text: str | bytes) -> tuple[Theme, list[str]]:
    """Parse a theme file. Returns the theme and a list of warnings."""
    raw = text.encode("utf-8") if isinstance(text, str) else text
    if b"<!DOCTYPE" in raw or b"<!ENTITY" in raw:
        raise ThemeError("DOCTYPE/ENTITY declarations are not allowed in theme files")
    try:
        root = ET.fromstring(raw)
    except ET.ParseError as exc:
        raise ThemeError(f"not valid XML: {exc}") from exc
    if root.tag != ROOT_TAG:
        raise ThemeError(f"not a QSOrder theme (root element is <{root.tag}>)")

    warnings: list[str] = []
    base_name = root.get("base", "Dark")
    base = BUILTIN.get(base_name)
    if base is None:
        warnings.append(f"unknown base theme {base_name!r}, using Dark")
        base = DARK
    theme = base.copy(root.get("name", "Custom").strip() or "Custom")

    for element in root.iter("color"):
        name = element.get("name", "")
        if name not in TOKENS:
            warnings.append(f"unknown colour name {name!r} ignored")
            continue
        try:
            theme.colors[name] = normalize_color(element.get("value", ""))
        except ThemeError as exc:
            raise ThemeError(f"colour {name!r}: {exc}") from exc
    return theme, warnings


# ---- style sheet ----------------------------------------------------------------------
def derived(colors: dict[str, str]) -> dict[str, str]:
    """All values used by the style sheet: the theme colours plus derived ones."""
    c = dict(colors)
    bg = c["background"]
    c["button_hover"] = mix(c["button"], c["text"], 0.10)
    c["button_pressed"] = mix(c["button"], bg, 0.35)
    c["button_disabled"] = mix(c["button"], bg, 0.55)
    c["disabled_text"] = mix(c["text"], bg, 0.62)
    c["primary_hover"] = mix(c["primary"], c["primary_text"], 0.16)
    c["primary_disabled"] = mix(c["primary"], bg, 0.6)
    c["primary_disabled_text"] = mix(c["primary_text"], bg, 0.55)
    c["danger_disabled"] = mix(c["danger"], bg, 0.6)
    c["danger_disabled_text"] = mix(c["danger_text"], bg, 0.55)
    c["check_mark"] = mix(c["primary"], "#ffffff", 0.75)
    c["check_disabled"] = mix(c["check_border"], bg, 0.6)
    c["muted_on_panel"] = c["muted"]
    return c


STYLE_TEMPLATE = Template("""
QWidget { background: ${background}; color: ${text}; font-size: 10pt; }
QLabel, QCheckBox { background: transparent; }
QMainWindow::separator { background: ${chrome}; width: 5px; height: 5px; }
QMenuBar, QStatusBar { background: ${chrome}; }
QMenuBar::item { background: transparent; padding: 4px 10px; }
QMenuBar::item:selected, QMenu::item:selected { background: ${hover}; }
QMenu { background: ${panel}; border: 1px solid ${border}; }
QMenu::item:disabled { color: ${disabled_text}; }
QDockWidget { font-weight: bold; color: ${accent}; }
QDockWidget::title { background: ${title_bar}; padding: 6px 10px; }
QScrollArea, QScrollArea > QWidget > QWidget { background: transparent; }
QToolTip { background: ${panel}; color: ${text}; border: 1px solid ${border}; }
QLabel#title { font-size: 17pt; font-weight: bold; }
QLabel#muted { color: ${muted}; }
QFrame#card { background: ${panel}; border-radius: 10px; }
QFrame#card QSlider { background: transparent; }
QCheckBox::indicator { width: 15px; height: 15px; border: 1px solid ${check_border};
                       border-radius: 4px; background: ${input}; }
QCheckBox::indicator:checked { background: ${primary}; border: 3px solid ${check_mark}; }
QCheckBox::indicator:disabled { border-color: ${check_disabled}; }
QTableView::item { padding: 0 8px; }
QLabel#tileValue { font-size: 19pt; font-weight: bold; color: ${accent}; }
QGroupBox { background: ${panel}; border-radius: 10px; margin-top: 22px; padding: 12px; }
QGroupBox::title { subcontrol-origin: margin; left: 4px; top: 2px; color: ${accent};
                   font-weight: bold; }
QGroupBox QLabel, QGroupBox QCheckBox { background: transparent; }
QLineEdit, QComboBox, QSpinBox, QDateEdit, QPlainTextEdit {
    background: ${input}; border: 1px solid ${border}; border-radius: 6px; padding: 5px 8px;
    selection-background-color: ${selection}; selection-color: ${selection_text}; }
QLineEdit:focus, QComboBox:focus, QSpinBox:focus, QDateEdit:focus { border-color: ${accent}; }
QComboBox QAbstractItemView { background: ${panel}; selection-background-color: ${selection};
                              selection-color: ${selection_text}; }
QPushButton { background: ${button}; color: ${button_text}; border: none; border-radius: 6px;
              padding: 8px 14px; }
QPushButton:hover { background: ${button_hover}; }
QPushButton:pressed { background: ${button_pressed}; }
QPushButton:disabled { background: ${button_disabled}; color: ${disabled_text}; }
QPushButton#primary { background: ${primary}; color: ${primary_text}; font-weight: bold; }
QPushButton#primary:hover { background: ${primary_hover}; }
QPushButton#primary:disabled { background: ${primary_disabled}; color: ${primary_disabled_text}; }
QPushButton#danger { background: ${danger}; color: ${danger_text}; font-weight: bold; }
QPushButton#danger:disabled { background: ${danger_disabled}; color: ${danger_disabled_text}; }
QLabel#status { background: ${panel}; border-radius: 13px; padding: 5px 14px; }
QLabel#status[state="on"] { color: ${status_on}; }
QLabel#status[state="busy"] { color: ${status_busy}; }
QLabel#status[state="error"] { color: ${status_error}; }
QLabel#status[state="off"] { color: ${muted}; }
QTableView { background: ${table_bg}; alternate-background-color: ${table_alt};
             border-radius: 8px; border: 1px solid ${border};
             selection-background-color: ${selection}; selection-color: ${selection_text}; }
QHeaderView::section { background: ${title_bar}; color: ${muted}; border: none; padding: 7px; }
QSlider::groove:horizontal { height: 6px; background: ${border}; border-radius: 3px; }
QSlider::sub-page:horizontal { background: ${primary}; border-radius: 3px; }
QSlider::handle:horizontal { background: ${slider_handle}; width: 14px; margin: -4px 0;
                             border-radius: 7px; }
QScrollBar:vertical { background: transparent; width: 10px; }
QScrollBar::handle:vertical { background: ${scroll_handle}; border-radius: 5px;
                              min-height: 30px; }
QScrollBar::add-line:vertical, QScrollBar::sub-line:vertical { height: 0; }
QDialog, QColorDialog { background: ${background}; }
QTextEdit { background: ${input}; border: 1px solid ${border}; border-radius: 6px;
            padding: 5px 8px; selection-background-color: ${selection};
            selection-color: ${selection_text}; }
QProgressBar { background: ${input}; border: 1px solid ${border}; border-radius: 5px; }
QProgressBar::chunk { background: ${primary}; border-radius: 4px; }
""")


def build_stylesheet(colors: dict[str, str]) -> str:
    return STYLE_TEMPLATE.substitute(derived(colors))
