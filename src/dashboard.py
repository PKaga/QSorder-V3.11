"""Dashboard page: search, filter and play the recordings."""

from __future__ import annotations

from pathlib import Path

from PyQt5.QtCore import (QAbstractTableModel, QDate, QModelIndex, QSortFilterProxyModel, Qt,
                          QThread, QTimer, QUrl, pyqtSignal)
from PyQt5.QtGui import QDesktopServices, QKeySequence
from PyQt5.QtMultimedia import QMediaContent, QMediaPlayer
from PyQt5.QtWidgets import (QAbstractItemView, QCheckBox, QComboBox, QDateEdit, QFileDialog,
                             QFrame, QHBoxLayout, QHeaderView, QLabel, QLineEdit, QPushButton,
                             QShortcut, QSlider, QStyle, QTableView, QVBoxLayout, QWidget)

import recordings
from recordings import Recording

COLUMNS = ("Time (UTC)", "Callsign", "My call", "Contest", "Mode", "Band (MHz)",
           "Type", "Size")


def format_size(size: float) -> str:
    for unit in ("B", "KB", "MB"):
        if size < 1024:
            return f"{size:.0f} {unit}" if unit != "MB" else f"{size:.1f} MB"
        size /= 1024
    return f"{size:.2f} GB"


def format_ms(ms: int) -> str:
    seconds = max(ms, 0) // 1000
    hours, rest = divmod(seconds, 3600)
    minutes, seconds = divmod(rest, 60)
    return f"{hours}:{minutes:02}:{seconds:02}" if hours else f"{minutes:02}:{seconds:02}"


def band_key(band: str) -> float:
    try:
        return float(band.replace(",", "."))
    except ValueError:
        return -1.0


class ScanThread(QThread):
    """Scanning thousands of files must not freeze the window."""
    done = pyqtSignal(str, list)

    def __init__(self, root: str, parent=None):
        super().__init__(parent)
        self.root = root

    def run(self):
        self.done.emit(self.root, recordings.scan(self.root))


class RecordingModel(QAbstractTableModel):
    def __init__(self):
        super().__init__()
        self.items: list[Recording] = []

    def set_items(self, items: list[Recording]):
        self.beginResetModel()
        self.items = items
        self.endResetModel()

    def rowCount(self, parent=QModelIndex()):
        return 0 if parent.isValid() else len(self.items)

    def columnCount(self, parent=QModelIndex()):
        return 0 if parent.isValid() else len(COLUMNS)

    def headerData(self, section, orientation, role=Qt.DisplayRole):
        if orientation == Qt.Horizontal and role == Qt.DisplayRole:
            return COLUMNS[section]
        return None

    def data(self, index, role=Qt.DisplayRole):
        if not index.isValid():
            return None
        item, column = self.items[index.row()], index.column()
        if role == Qt.DisplayRole:
            return (f"{item.time:%Y-%m-%d  %H:%M:%S}", item.call, item.mycall, item.contest,
                    item.mode, item.band, item.kind, format_size(item.size))[column]
        if role == Qt.UserRole:  # sort values
            return (item.time.isoformat(), item.call, item.mycall, item.contest, item.mode,
                    band_key(item.band), item.kind, item.size)[column]
        if role == Qt.ToolTipRole:
            return str(item.path)
        if role == Qt.TextAlignmentRole and column in (5, 7):
            return int(Qt.AlignRight | Qt.AlignVCenter)
        return None


class FilterModel(QSortFilterProxyModel):
    def __init__(self):
        super().__init__()
        self.terms: list[str] = []
        self.exact: dict[str, str] = {}
        self.date_range = None
        self.setSortRole(Qt.UserRole)

    def filterAcceptsRow(self, row, parent):
        item = self.sourceModel().items[row]
        if any(getattr(item, name) != value for name, value in self.exact.items()):
            return False
        if self.date_range and not self.date_range[0] <= item.time.date() <= self.date_range[1]:
            return False
        text = item.search_text
        return all(term in text for term in self.terms)

    def visible(self) -> list[Recording]:
        source = self.sourceModel()
        return [source.items[self.mapToSource(self.index(r, 0)).row()]
                for r in range(self.rowCount())]


class SeekSlider(QSlider):
    """A slider that jumps to the clicked position."""

    def mousePressEvent(self, event):
        if event.button() == Qt.LeftButton and self.maximum() > 0:
            value = QStyle.sliderValueFromPosition(
                self.minimum(), self.maximum(), event.x(), self.width())
            self.setValue(value)
            self.sliderMoved.emit(value)
        super().mousePressEvent(event)


def card() -> QFrame:
    frame = QFrame()
    frame.setObjectName("card")
    return frame


class Dashboard(QWidget):
    folder_changed = pyqtSignal(str)
    file_started = pyqtSignal(object)  # Path of the recording chosen for playback

    def __init__(self, folder: str):
        super().__init__()
        self.folder = folder
        self.current: Path | None = None
        self.scanner: ScanThread | None = None
        self.rescan_wanted = False
        self.player = QMediaPlayer(self)
        self.model = RecordingModel()
        self.proxy = FilterModel()
        self.proxy.setSourceModel(self.model)
        self.refresh_timer = QTimer(self, singleShot=True, interval=700)
        self.refresh_timer.timeout.connect(self.refresh)
        self._build()
        self._connect_player()

    # ---- layout ------------------------------------------------------------
    def _build(self):
        layout = QVBoxLayout(self)
        layout.setContentsMargins(24, 20, 24, 20)
        layout.setSpacing(14)

        head = QHBoxLayout()
        title = QLabel("Recordings")
        title.setObjectName("title")
        self.folder_label = QLabel(self.folder)
        self.folder_label.setObjectName("muted")
        choose = QPushButton("Choose folder …")
        choose.clicked.connect(self.choose_folder)
        reload_button = QPushButton("Refresh")
        reload_button.clicked.connect(self.refresh)
        head.addWidget(title)
        head.addSpacing(12)
        head.addWidget(self.folder_label, 1)
        head.addWidget(choose)
        head.addWidget(reload_button)
        layout.addLayout(head)

        tiles = QHBoxLayout()
        self.tiles: list[QLabel] = []
        for caption in ("Recordings", "Unique callsigns", "Contests", "Disk space"):
            frame = card()
            box = QVBoxLayout(frame)
            value = QLabel("0")
            value.setObjectName("tileValue")
            label = QLabel(caption)
            label.setObjectName("muted")
            box.addWidget(value)
            box.addWidget(label)
            tiles.addWidget(frame)
            self.tiles.append(value)
        layout.addLayout(tiles)

        self.search = QLineEdit()
        self.search.setPlaceholderText(
            "Search: callsign, contest, date …  (multiple terms allowed)")
        self.search.setClearButtonEnabled(True)
        self.search.textChanged.connect(self.apply_filter)
        layout.addWidget(self.search)

        filters = QHBoxLayout()
        self.combos: dict[str, QComboBox] = {}
        for name, caption in (("contest", "Contest"), ("band", "Band"), ("mode", "Mode"),
                              ("kind", "Type")):
            combo = QComboBox()
            combo.setMinimumWidth(110)
            combo.addItem("All", "")
            combo.currentIndexChanged.connect(self.apply_filter)
            filters.addWidget(QLabel(caption))
            filters.addWidget(combo)
            self.combos[name] = combo
        filters.addSpacing(10)
        self.use_dates = QCheckBox("Period")
        self.date_from = QDateEdit(QDate.currentDate().addDays(-7))
        self.date_to = QDateEdit(QDate.currentDate())
        for edit in (self.date_from, self.date_to):
            edit.setCalendarPopup(True)
            edit.setDisplayFormat("dd.MM.yyyy")
            edit.setEnabled(False)
            edit.dateChanged.connect(self.apply_filter)
        self.use_dates.toggled.connect(self.date_from.setEnabled)
        self.use_dates.toggled.connect(self.date_to.setEnabled)
        self.use_dates.toggled.connect(self.apply_filter)
        filters.addWidget(self.use_dates)
        filters.addWidget(self.date_from)
        filters.addWidget(QLabel("–"))
        filters.addWidget(self.date_to)
        filters.addStretch(1)
        reset = QPushButton("Reset filters")
        reset.clicked.connect(self.reset_filter)
        filters.addWidget(reset)
        layout.addLayout(filters)

        self.table = QTableView()
        self.table.setModel(self.proxy)
        self.table.setSortingEnabled(True)
        self.table.sortByColumn(0, Qt.DescendingOrder)
        self.table.setSelectionBehavior(QAbstractItemView.SelectRows)
        self.table.setSelectionMode(QAbstractItemView.SingleSelection)
        self.table.setEditTriggers(QAbstractItemView.NoEditTriggers)
        self.table.setAlternatingRowColors(True)
        self.table.setShowGrid(False)
        self.table.verticalHeader().hide()
        header = self.table.horizontalHeader()
        header.setSectionResizeMode(QHeaderView.Interactive)
        header.setDefaultAlignment(Qt.AlignLeft | Qt.AlignVCenter)
        header.setSectionResizeMode(3, QHeaderView.Stretch)
        for column, width in enumerate((185, 125, 120, 150, 75, 110, 140, 90)):
            self.table.setColumnWidth(column, width)
        self.table.doubleClicked.connect(lambda _: self.play_selected())
        for key in (Qt.Key_Return, Qt.Key_Enter):
            QShortcut(QKeySequence(key), self.table, self.play_selected,
                      context=Qt.WidgetShortcut)
        QShortcut(QKeySequence(Qt.Key_Space), self.table, self.toggle_play,
                  context=Qt.WidgetShortcut)
        layout.addWidget(self.table, 1)

        bar = card()
        player = QVBoxLayout(bar)
        top = QHBoxLayout()
        self.now_playing = QLabel("No recording selected (double-click to play)")
        show = QPushButton("Open folder")
        show.clicked.connect(self.open_location)
        top.addWidget(self.now_playing, 1)
        top.addWidget(show)
        player.addLayout(top)

        seek = QHBoxLayout()
        self.position_label = QLabel("00:00")
        self.slider = SeekSlider(Qt.Horizontal)
        self.slider.setRange(0, 0)
        self.slider.sliderMoved.connect(self.player.setPosition)
        self.duration_label = QLabel("00:00")
        seek.addWidget(self.position_label)
        seek.addWidget(self.slider, 1)
        seek.addWidget(self.duration_label)
        player.addLayout(seek)

        controls = QHBoxLayout()

        def button(text, slot, tip):
            widget = QPushButton(text)
            widget.setToolTip(tip)
            widget.clicked.connect(slot)
            controls.addWidget(widget)
            return widget

        button("⏮", lambda: self.step(-1), "Previous recording")
        button("−5 s", lambda: self.skip(-5000), "Back 5 seconds")
        self.play_button = button("▶  Play", self.toggle_play, "Play / pause (space)")
        self.play_button.setObjectName("primary")
        self.play_button.setMinimumWidth(140)
        button("■", self.player.stop, "Stop")
        button("+5 s", lambda: self.skip(5000), "Forward 5 seconds")
        button("⏭", lambda: self.step(1), "Next recording")
        controls.addStretch(1)
        self.autoplay = QCheckBox("Auto-advance")
        self.autoplay.setToolTip("Play the next recording when this one ends")
        controls.addWidget(self.autoplay)
        controls.addSpacing(16)
        controls.addWidget(QLabel("Volume"))
        self.volume = QSlider(Qt.Horizontal)
        self.volume.setRange(0, 100)
        self.volume.setValue(80)
        self.volume.setFixedWidth(130)
        self.volume.valueChanged.connect(self.player.setVolume)
        self.player.setVolume(80)
        controls.addWidget(self.volume)
        player.addLayout(controls)
        layout.addWidget(bar)

    def _connect_player(self):
        self.player.positionChanged.connect(self._on_position)
        self.player.durationChanged.connect(self._on_duration)
        self.player.stateChanged.connect(
            lambda state: self.play_button.setText(
                "⏸  Pause" if state == QMediaPlayer.PlayingState else "▶  Play"))
        self.player.mediaStatusChanged.connect(self._on_status)
        self.player.error.connect(self._on_error)

    # ---- data ------------------------------------------------------------
    def set_folder(self, folder: str):
        if folder != self.folder:
            self.folder = folder
            self.folder_label.setText(folder)
            self.refresh()

    def choose_folder(self):
        folder = QFileDialog.getExistingDirectory(self, "Choose recording folder", self.folder)
        if folder:
            self.set_folder(folder)
            self.folder_changed.emit(folder)

    def schedule_refresh(self):
        self.refresh_timer.start()

    def refresh(self):
        if self.scanner and self.scanner.isRunning():
            self.rescan_wanted = True
            return
        self.scanner = ScanThread(self.folder, self)
        self.scanner.done.connect(self._scan_done)
        self.scanner.finished.connect(self._scan_finished)
        self.scanner.start()

    def _scan_finished(self):
        if self.rescan_wanted:
            self.rescan_wanted = False
            self.refresh()

    def _scan_done(self, root: str, items: list):
        if root != self.folder:
            self.rescan_wanted = True
            return
        selected = self.selected()
        scroll = self.table.verticalScrollBar().value()
        self.model.set_items(items)
        for name, combo in self.combos.items():
            values = {getattr(i, name) for i in items} - {""}
            ordered = sorted(values, key=band_key if name == "band" else str.lower)
            keep = combo.currentData()
            combo.blockSignals(True)
            combo.clear()
            combo.addItem("All", "")
            for value in ordered:
                combo.addItem(value, value)
            combo.setCurrentIndex(max(combo.findData(keep), 0))
            combo.blockSignals(False)
        self.apply_filter()
        if selected:
            self.select_path(selected.path, scroll_to=False)
        self.table.verticalScrollBar().setValue(scroll)

    def apply_filter(self, *_):
        self.proxy.terms = self.search.text().lower().split()
        self.proxy.exact = {name: combo.currentData()
                            for name, combo in self.combos.items() if combo.currentData()}
        self.proxy.date_range = (
            (self.date_from.date().toPyDate(), self.date_to.date().toPyDate())
            if self.use_dates.isChecked() else None)
        self.proxy.invalidateFilter()
        shown = self.proxy.visible()
        total = len(self.model.items)
        self.tiles[0].setText(str(total) if len(shown) == total else f"{len(shown)} / {total}")
        self.tiles[1].setText(str(len({i.call for i in shown if i.call})))
        self.tiles[2].setText(str(len({i.contest for i in shown if i.contest})))
        self.tiles[3].setText(format_size(sum(i.size for i in shown)))

    def reset_filter(self):
        self.search.clear()
        self.use_dates.setChecked(False)
        for combo in self.combos.values():
            combo.setCurrentIndex(0)

    # ---- selection and playback -------------------------------------------
    def selected(self) -> Recording | None:
        rows = self.table.selectionModel().selectedRows()
        return self.model.items[self.proxy.mapToSource(rows[0]).row()] if rows else None

    def select_path(self, path: Path, scroll_to=True) -> bool:
        for row, item in enumerate(self.proxy.visible()):
            if item.path == path:
                self.table.selectRow(row)
                if scroll_to:
                    self.table.scrollTo(self.proxy.index(row, 0))
                return True
        return False

    def play_selected(self):
        item = self.selected()
        if item is None:
            return
        if not item.path.is_file():
            self.now_playing.setText(f"File not found: {item.path.name}")
            self.refresh()
            return
        self.current = item.path
        label = f"{item.call}  ·  {item.contest}  ·  {item.mode}  ·  {item.band} MHz" \
            if item.call else item.kind
        self.now_playing.setText(f"{label}  ·  {item.time:%d.%m.%Y %H:%M:%S} UTC")
        self.player.setMedia(QMediaContent(QUrl.fromLocalFile(str(item.path))))
        self.player.play()
        self.file_started.emit(item.path)

    def toggle_play(self):
        if self.player.state() == QMediaPlayer.PlayingState:
            self.player.pause()
            return
        item = self.selected()
        if item and item.path != self.current:
            self.play_selected()
        elif self.current:
            self.player.play()
        else:
            if item is None and self.proxy.rowCount():
                self.table.selectRow(0)
            self.play_selected()

    def step(self, offset: int) -> bool:
        paths = [i.path for i in self.proxy.visible()]
        if not paths:
            return False
        item = self.selected()
        anchor = self.current or (item.path if item else None)
        row = paths.index(anchor) + offset if anchor in paths else 0
        if not 0 <= row < len(paths):
            return False
        self.table.selectRow(row)
        self.table.scrollTo(self.proxy.index(row, 0))
        self.play_selected()
        return True

    def skip(self, ms: int):
        end = max(self.player.duration(), 0)
        self.player.setPosition(min(max(self.player.position() + ms, 0), end))

    def open_location(self):
        item = self.selected()
        folder = item.path.parent if item else Path(self.folder)
        QDesktopServices.openUrl(QUrl.fromLocalFile(str(folder)))

    def _on_position(self, position):
        if not self.slider.isSliderDown():
            self.slider.setValue(position)
        self.position_label.setText(format_ms(position))

    def _on_duration(self, duration):
        self.slider.setRange(0, max(duration, 0))
        self.duration_label.setText(format_ms(duration))

    def _on_status(self, status):
        if status == QMediaPlayer.EndOfMedia and self.autoplay.isChecked():
            # not directly: changing the media inside this signal is unreliable
            QTimer.singleShot(0, lambda: self.step(1))

    def _on_error(self, *_):
        detail = self.player.errorString() or "format or audio backend unavailable"
        self.now_playing.setText(f"Playback failed: {detail}")
