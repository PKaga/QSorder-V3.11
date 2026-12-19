"""CW decoder dock: decodes the dashboard's file (in step with playback) or a sound card."""

from __future__ import annotations

import array
import html
import queue
import sys
from bisect import bisect_right
from pathlib import Path

from PyQt5.QtCore import QThread, Qt, pyqtSignal
from PyQt5.QtGui import QFontDatabase, QTextCursor
from PyQt5.QtWidgets import (QApplication, QCheckBox, QComboBox, QHBoxLayout, QLabel,
                             QProgressBar, QPushButton, QSpinBox, QStackedWidget, QTextEdit,
                             QVBoxLayout, QWidget)

import cwdecoder

SOURCE_FILE, SOURCE_LIVE = 0, 1
CHANNELS = (("Mix", "mix"), ("Left", "left"), ("Right", "right"))
MAX_LIVE_CHARS = 20_000


class FileDecodeThread(QThread):
    done = pyqtSignal(int, object, object)   # token, events, info
    failed = pyqtSignal(int, str)

    def __init__(self, token: int, path: Path, channel: str, tone, lame, parent=None):
        super().__init__(parent)
        self.token, self.path, self.channel, self.tone, self.lame = token, path, channel, tone, lame
        self.cancelled = False

    def run(self):
        try:
            events, info = cwdecoder.decode_file(
                self.path, self.channel, self.tone, None, self.lame, lambda: self.cancelled)
        except Exception as exc:  # unreadable file, missing lame, ...
            self.failed.emit(self.token, str(exc) or exc.__class__.__name__)
            return
        if not self.cancelled:
            self.done.emit(self.token, events, info)


class LiveWorker(QThread):
    """Decodes audio chunks from the sound card callback."""
    decoded = pyqtSignal(str)
    status = pyqtSignal(float, float, float)   # tone Hz, wpm, level 0..1

    def __init__(self, rate: int, channels: int, channel: str, tone, parent=None):
        super().__init__(parent)
        self.chunks: queue.Queue[bytes] = queue.Queue()
        self.channels, self.channel = channels, channel
        self.decoder = cwdecoder.CwDecoder(rate, tone)
        self.running = True
        self.new_tone = None

    def set_tone(self, tone):
        self.new_tone = (tone,)  # applied by the worker thread itself

    def push(self, data: bytes):
        if self.chunks.qsize() < 200:  # drop audio rather than fall behind
            self.chunks.put(data)

    def run(self):
        while self.running:
            try:
                raw = self.chunks.get(timeout=0.2)
            except queue.Empty:
                continue
            if self.new_tone:
                self.decoder.set_tone(self.new_tone[0])
                self.new_tone = None
            samples = array.array("h")
            samples.frombytes(raw[:len(raw) // 2 * 2])
            if sys.byteorder == "big":
                samples.byteswap()
            events = self.decoder.feed(cwdecoder.pick_channel(samples, self.channels, self.channel))
            if events:
                self.decoded.emit("".join(text for _, text in events))
            self.status.emit(self.decoder.tone, self.decoder.wpm, self.decoder.level)

    def stop(self):
        self.running = False
        self.wait(3000)


class CwWidget(QWidget):
    def __init__(self, dashboard, recorder, settings):
        super().__init__()
        self.dashboard, self.recorder, self.settings = dashboard, recorder, settings
        self.events: list[tuple[float, str]] = []
        self.times: list[float] = []
        self.file_path: Path | None = None
        self.cache_key = None
        self.token = 0
        self.thread: FileDecodeThread | None = None
        self.worker: LiveWorker | None = None
        self.stream = None
        self.shown = -1
        self.colors = {"text": "#e6e9ef", "muted": "#8b94a7"}
        self.live_chars = 0
        self.file_info = "Tone – · Speed –"
        self._build()
        self._load_settings()
        dashboard.file_started.connect(self.on_file_started)
        dashboard.player.positionChanged.connect(self.on_position)
        self.refresh_devices()

    # ---- layout ------------------------------------------------------------
    def _build(self):
        layout = QVBoxLayout(self)
        layout.setContentsMargins(10, 10, 10, 10)
        layout.setSpacing(8)

        top = QHBoxLayout()
        top.addWidget(QLabel("Source"))
        self.source = QComboBox()
        self.source.addItems(["Dashboard file", "Sound card"])
        self.source.currentIndexChanged.connect(self._source_changed)
        top.addWidget(self.source)
        top.addSpacing(10)
        top.addWidget(QLabel("Channel"))
        self.channel = QComboBox()
        for label, value in CHANNELS:
            self.channel.addItem(label, value)
        self.channel.setToolTip("Which stereo channel to decode (SO2R: left = radio 1, "
                                "right = radio 2)")
        self.channel.currentIndexChanged.connect(self._params_changed)
        top.addWidget(self.channel)
        top.addSpacing(10)
        self.auto_tone = QCheckBox("Auto tone")
        self.auto_tone.setChecked(True)
        self.auto_tone.toggled.connect(self._params_changed)
        top.addWidget(self.auto_tone)
        self.tone = QSpinBox()
        self.tone.setRange(300, 1500)
        self.tone.setValue(700)
        self.tone.setSuffix(" Hz")
        self.tone.setButtonSymbols(QSpinBox.NoButtons)
        self.tone.setFixedWidth(80)
        self.tone.editingFinished.connect(self._params_changed)
        top.addWidget(self.tone)
        top.addStretch(1)
        layout.addLayout(top)

        self.pages = QStackedWidget()
        file_page = QWidget()
        row = QHBoxLayout(file_page)
        row.setContentsMargins(0, 0, 0, 0)
        self.file_label = QLabel("Play a recording in the dashboard to decode it")
        self.file_label.setObjectName("muted")
        self.decode_button = QPushButton("Decode selected file")
        self.decode_button.clicked.connect(self.decode_selected)
        self.follow = QCheckBox("Follow playback")
        self.follow.setChecked(True)
        self.follow.setToolTip("Reveal the text as it is heard; off shows everything at once")
        self.follow.toggled.connect(lambda _: self._render())
        row.addWidget(self.file_label, 1)
        row.addWidget(self.follow)
        row.addWidget(self.decode_button)
        live_page = QWidget()
        row = QHBoxLayout(live_page)
        row.setContentsMargins(0, 0, 0, 0)
        self.device = QComboBox()
        self.device.setMinimumContentsLength(10)
        self.device.setSizeAdjustPolicy(QComboBox.AdjustToMinimumContentsLengthWithIcon)
        refresh = QPushButton("⟳")
        refresh.setFixedWidth(40)
        refresh.setToolTip("Reload the device list")
        refresh.clicked.connect(self.refresh_devices)
        self.listen_button = QPushButton("▶  Start listening")
        self.listen_button.clicked.connect(self.toggle_listening)
        row.addWidget(self.device, 1)
        row.addWidget(refresh)
        row.addWidget(self.listen_button)
        self.pages.addWidget(file_page)
        self.pages.addWidget(live_page)
        layout.addWidget(self.pages)

        info = QHBoxLayout()
        self.info = QLabel("Tone – · Speed –")
        self.level = QProgressBar()
        self.level.setRange(0, 100)
        self.level.setTextVisible(False)
        self.level.setFixedWidth(120)
        self.level.setFixedHeight(10)
        info.addWidget(self.info, 1)
        info.addWidget(QLabel("Signal"))
        info.addWidget(self.level)
        layout.addLayout(info)

        self.view = QTextEdit()
        self.view.setReadOnly(True)
        self.view.setFont(QFontDatabase.systemFont(QFontDatabase.FixedFont))
        self.view.setPlaceholderText("Decoded text appears here")
        layout.addWidget(self.view, 1)

        bottom = QHBoxLayout()
        clear = QPushButton("Clear")
        clear.clicked.connect(self.clear)
        copy = QPushButton("Copy text")
        copy.clicked.connect(lambda: QApplication.clipboard().setText(self.view.toPlainText()))
        bottom.addStretch(1)
        bottom.addWidget(clear)
        bottom.addWidget(copy)
        layout.addLayout(bottom)
        self._source_changed()

    # ---- settings ------------------------------------------------------------
    def _load_settings(self):
        s = self.settings
        self.source.setCurrentIndex(s.value("cw_source", 0, int))
        self.channel.setCurrentIndex(max(0, self.channel.findData(s.value("cw_channel", "mix", str))))
        self.auto_tone.setChecked(s.value("cw_auto", True, bool))
        self.tone.setValue(s.value("cw_tone", 700, int))
        self.follow.setChecked(s.value("cw_follow", True, bool))
        self.tone.setEnabled(not self.auto_tone.isChecked())

    def save_settings(self):
        s = self.settings
        s.setValue("cw_source", self.source.currentIndex())
        s.setValue("cw_channel", self.channel.currentData())
        s.setValue("cw_auto", self.auto_tone.isChecked())
        s.setValue("cw_tone", self.tone.value())
        s.setValue("cw_follow", self.follow.isChecked())

    def apply_colors(self, colors: dict):
        self.colors = {"text": colors["text"], "muted": colors["muted"]}
        self.shown = -1
        self._render()

    # ---- parameters ------------------------------------------------------------
    def _tone(self):
        return None if self.auto_tone.isChecked() else float(self.tone.value())

    def _params_changed(self, *_):
        self.tone.setEnabled(not self.auto_tone.isChecked())
        self.cache_key = None
        if self.source.currentIndex() == SOURCE_FILE:
            if self.file_path:
                self.start_decoding(self.file_path)
        elif self.worker:  # live: switch the tone or the channel without restarting
            self.worker.channel = self.channel.currentData()
            self.worker.set_tone(self._tone())

    def _source_changed(self, *_):
        live = self.source.currentIndex() == SOURCE_LIVE
        self.pages.setCurrentIndex(self.source.currentIndex())
        if not live:
            self.stop_listening()
            self.info.setText(self.file_info)
            self.shown = -1
            self._render()
        else:
            self._cancel_decoding()
            self.clear()

    # ---- file mode ----------------------------------------------------------------
    def on_file_started(self, path):
        self.file_path = Path(path)
        self.file_label.setText(self.file_path.name)
        self.file_label.setToolTip(str(self.file_path))
        if self.source.currentIndex() == SOURCE_FILE:
            self.start_decoding(self.file_path)

    def decode_selected(self):
        item = self.dashboard.selected()
        if item is None:
            self.info.setText("Select a recording in the dashboard first")
            return
        self.on_file_started(item.path)

    def _cancel_decoding(self):
        self.token += 1
        if self.thread:
            self.thread.cancelled = True
            self.thread = None

    def start_decoding(self, path: Path):
        try:
            stamp = path.stat().st_mtime
        except OSError:
            self.info.setText(f"File not found: {path.name}")
            return
        key = (str(path), stamp, self.channel.currentData(), self._tone())
        if key == self.cache_key:  # same file again: reuse the result
            self.shown = -1
            self._render()
            return
        self._cancel_decoding()
        self.events, self.times, self.shown = [], [], -1
        self.view.clear()
        self.info.setText("Decoding …")
        self.cache_key = None
        self._pending_key = key
        lame = cwdecoder.find_lame(self.recorder.lame.text() or None)
        thread = FileDecodeThread(self.token, path, self.channel.currentData(), self._tone(),
                                  lame, self)
        thread.done.connect(self._file_done)
        thread.failed.connect(self._file_failed)
        thread.finished.connect(thread.deleteLater)
        self.thread = thread
        thread.start()

    def _file_done(self, token, events, info):
        if token != self.token:
            return
        self.thread = None
        self.events = events
        self.times = [t for t, _ in events]
        self.cache_key = self._pending_key
        if info.get("signal") and events:
            self.info.setText(f"Tone {info['tone']:.0f} Hz · Speed {info['wpm']:.0f} WPM · "
                              f"{info['duration']:.0f} s")
        else:
            self.info.setText("No CW signal found in this file")
        self.file_info = self.info.text()
        self.shown = -1
        self._render()

    def _file_failed(self, token, message):
        if token == self.token:
            self.thread = None
            self.info.setText(f"Could not decode: {message}")
            self.file_info = self.info.text()

    def on_position(self, ms: int):
        if self.source.currentIndex() == SOURCE_FILE and self.events and self.follow.isChecked():
            self._render()

    def _render(self):
        if self.source.currentIndex() != SOURCE_FILE or not self.events:
            return
        if self.follow.isChecked():
            count = bisect_right(self.times, self.dashboard.player.position() / 1000.0)
        else:
            count = len(self.events)
        if count == self.shown:
            return
        self.shown = count
        seen = "".join(t for _, t in self.events[:count])
        rest = "".join(t for _, t in self.events[count:])
        self.view.setHtml(
            f'<div style="white-space: pre-wrap; color:{self.colors["text"]}">'
            f'{html.escape(seen)}<span style="color:{self.colors["muted"]}">'
            f'{html.escape(rest)}</span></div>')
        cursor = self.view.textCursor()
        cursor.setPosition(min(len(seen), max(self.view.document().characterCount() - 1, 0)))
        self.view.setTextCursor(cursor)
        self.view.ensureCursorVisible()

    # ---- sound card mode ---------------------------------------------------------------
    def refresh_devices(self):
        wanted = self.device.currentData()
        if wanted is None and self.recorder.device.currentData():
            wanted = self.recorder.device.currentData()["index"]
        self.device.clear()
        self.device.addItem("Default input device", None)
        try:
            import qsorder
            devices = qsorder.list_input_devices()
        except Exception as exc:  # no PortAudio, no devices, ...
            self.info.setText(f"Sound devices unavailable: {exc}")
            devices = []
        for dev in devices:
            self.device.addItem(f"{dev['index']}: {dev['name']} – {dev['hostapi']}", dev["index"])
            if dev["index"] == wanted:
                self.device.setCurrentIndex(self.device.count() - 1)

    def toggle_listening(self):
        if self.worker:
            self.stop_listening()
        else:
            self.start_listening()

    def _open_stream(self, sd, index):
        """Open the device (11025 Hz first, then its default rate; stereo, then mono)."""
        info = sd.query_devices(device=index, kind="input")
        last_error = None
        for rate in dict.fromkeys((11025, int(info["default_samplerate"]))):
            for channels in (2, 1):
                worker = LiveWorker(rate, channels, self.channel.currentData(), self._tone(), self)
                try:
                    stream = sd.RawInputStream(
                        samplerate=rate, blocksize=1024, device=index, channels=channels,
                        dtype="int16", callback=lambda data, *_, w=worker: w.push(bytes(data)))
                    stream.start()
                    return stream, worker
                except Exception as exc:
                    last_error = exc
                    worker.deleteLater()
        raise RuntimeError(last_error or "no usable audio format")

    def start_listening(self):
        try:
            import qsorder
            stream, worker = self._open_stream(qsorder.load_sounddevice(), self.device.currentData())
        except Exception as exc:
            self.info.setText(f"Cannot listen: {exc} (is another program using the device?)")
            return
        self.stream, self.worker = stream, worker
        worker.decoded.connect(self.append_live)
        worker.status.connect(self._live_status)
        worker.start()
        self.listen_button.setText("■  Stop listening")
        self.device.setEnabled(False)
        self.info.setText("Listening …")

    def stop_listening(self):
        if self.stream:
            try:
                self.stream.stop()
                self.stream.close()
            except Exception:
                pass
            self.stream = None
        if self.worker:
            self.worker.stop()
            self.worker.deleteLater()
            self.worker = None
        self.listen_button.setText("▶  Start listening")
        self.device.setEnabled(True)
        self.level.setValue(0)

    def append_live(self, text: str):
        self.live_chars += len(text)
        cursor = self.view.textCursor()
        cursor.movePosition(QTextCursor.End)
        cursor.insertText(text)
        if self.live_chars > MAX_LIVE_CHARS:  # keep the document small
            cursor.setPosition(0)
            cursor.setPosition(MAX_LIVE_CHARS // 4, QTextCursor.KeepAnchor)
            cursor.removeSelectedText()
            self.live_chars -= MAX_LIVE_CHARS // 4
        self.view.moveCursor(QTextCursor.End)

    def _live_status(self, tone: float, wpm: float, level: float):
        self.info.setText(f"Listening · Tone {tone:.0f} Hz · Speed {wpm:.0f} WPM")
        self.level.setValue(int(level * 100))

    def clear(self):
        self.view.clear()
        self.live_chars = 0
        self.shown = -1
        if self.source.currentIndex() == SOURCE_FILE:
            self._render()

    def shutdown(self):
        self._cancel_decoding()
        self.stop_listening()
