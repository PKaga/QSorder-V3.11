"""Theme editor: change colours with live preview, load and save theme XML files."""

from __future__ import annotations

from pathlib import Path

from PyQt5.QtCore import Qt, pyqtSignal
from PyQt5.QtGui import QColor
from PyQt5.QtWidgets import (QColorDialog, QDialog, QFileDialog, QFrame, QGridLayout, QHBoxLayout,
                             QLabel, QLineEdit, QMessageBox, QPushButton, QScrollArea,
                             QVBoxLayout, QWidget)

import theme as themes


def load_file(parent: QWidget, path: str) -> themes.Theme | None:
    """Read a theme file; shows an error message and returns None on failure."""
    try:
        loaded, warnings = themes.from_xml(Path(path).read_bytes())
    except (OSError, themes.ThemeError) as exc:
        QMessageBox.warning(parent, "Theme", f"Could not load the theme:\n{exc}")
        return None
    if warnings:
        QMessageBox.information(parent, "Theme", "Loaded with notes:\n- " + "\n- ".join(warnings))
    return loaded


def save_file(parent: QWidget, current: themes.Theme) -> bool:
    start = str(Path.home() / f"{current.name.replace(' ', '_')}.xml")
    path, _ = QFileDialog.getSaveFileName(parent, "Save theme as XML", start, "Theme (*.xml)")
    if not path:
        return False
    try:
        Path(path).write_text(themes.to_xml(current), encoding="utf-8")
    except OSError as exc:
        QMessageBox.warning(parent, "Theme", f"Could not save the theme:\n{exc}")
        return False
    return True


class ThemeEditor(QDialog):
    """Edits a copy of the current theme; every change is applied immediately."""
    changed = pyqtSignal(object)  # Theme

    def __init__(self, current: themes.Theme, parent: QWidget | None = None):
        super().__init__(parent)
        self.setWindowTitle("Edit theme")
        self.resize(560, 700)
        self.theme = current.copy()
        self.swatches: dict[str, QPushButton] = {}
        self.fields: dict[str, QLineEdit] = {}

        layout = QVBoxLayout(self)
        name_row = QHBoxLayout()
        name_row.addWidget(QLabel("Name"))
        self.name = QLineEdit(self.theme.name)
        self.name.textChanged.connect(self._name_changed)
        name_row.addWidget(self.name, 1)
        layout.addLayout(name_row)

        grid_widget = QWidget()
        grid = QGridLayout(grid_widget)
        grid.setColumnStretch(0, 1)
        for row, (token, description) in enumerate(themes.TOKENS.items()):
            label = QLabel(f"{token}\n")
            label.setText(f"<b>{token}</b><br><span style='color:gray'>{description}</span>")
            swatch = QPushButton()
            swatch.setFixedSize(46, 28)
            swatch.clicked.connect(lambda _=False, t=token: self._pick(t))
            field = QLineEdit()
            field.setFixedWidth(90)
            field.setMaxLength(7)
            field.editingFinished.connect(lambda t=token: self._typed(t))
            grid.addWidget(label, row, 0)
            grid.addWidget(swatch, row, 1)
            grid.addWidget(field, row, 2)
            self.swatches[token], self.fields[token] = swatch, field
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QFrame.NoFrame)
        scroll.setWidget(grid_widget)
        layout.addWidget(scroll, 1)

        buttons = QHBoxLayout()
        for text, slot in (("Load XML …", self._load), ("Save XML …", self._save)):
            button = QPushButton(text)
            button.clicked.connect(slot)
            buttons.addWidget(button)
        for name in themes.BUILTIN:
            button = QPushButton(f"Reset to {name}")
            button.clicked.connect(lambda _=False, n=name: self._reset(n))
            buttons.addWidget(button)
        buttons.addStretch(1)
        close = QPushButton("Close")
        close.setObjectName("primary")
        close.clicked.connect(self.accept)
        buttons.addWidget(close)
        layout.addLayout(buttons)
        self._refresh()

    # ---- helpers ------------------------------------------------------------
    def _refresh(self):
        self.name.blockSignals(True)
        self.name.setText(self.theme.name)
        self.name.blockSignals(False)
        for token in themes.TOKENS:
            value = self.theme.colors[token]
            self.fields[token].setText(value)
            # swatch colours are fixed on purpose: they must not follow the theme
            self.swatches[token].setStyleSheet(
                f"QPushButton {{ background: {value}; border: 1px solid #888; "
                f"border-radius: 4px; }}")

    def _emit(self):
        self.changed.emit(self.theme.copy())

    def _name_changed(self, text: str):
        self.theme.name = text.strip() or "Custom"
        self._emit()

    def _set(self, token: str, value: str):
        self.theme.colors[token] = value
        self._refresh()
        self._emit()

    def _pick(self, token: str):
        chosen = QColorDialog.getColor(QColor(self.theme.colors[token]), self, token)
        if chosen.isValid():
            self._set(token, chosen.name())

    def _typed(self, token: str):
        text = self.fields[token].text()
        if text == self.theme.colors[token]:
            return
        try:
            self._set(token, themes.normalize_color(text))
        except themes.ThemeError as exc:
            self.fields[token].setText(self.theme.colors[token])
            QMessageBox.warning(self, "Theme", str(exc))

    def _reset(self, builtin: str):
        self.theme = themes.BUILTIN[builtin].copy(self.theme.name)
        self._refresh()
        self._emit()

    def _load(self):
        path, _ = QFileDialog.getOpenFileName(self, "Load theme", str(Path.home()),
                                              "Theme (*.xml)")
        if path and (loaded := load_file(self, path)):
            self.theme = loaded
            self._refresh()
            self._emit()

    def _save(self):
        save_file(self, self.theme)
