#!/usr/bin/env python3
"""PyQt5 front end for qsorder: parameters, recorder control and dashboard."""

from __future__ import annotations

import json
import os
import socket
import subprocess
import sys
from datetime import datetime, timezone
from pathlib import Path
from xml.sax.saxutils import escape

from PyQt5.QtCore import QObject, QProcess, QSettings, Qt, QTimer, pyqtSignal
from PyQt5.QtGui import QFont, QFontDatabase, QIcon, QPainter, QTextCursor
from PyQt5.QtWidgets import (QApplication, QCheckBox, QComboBox, QDockWidget, QFileDialog,
                             QFormLayout, QFrame, QGroupBox, QHBoxLayout, QLabel, QLineEdit,
                             QMainWindow, QMessageBox, QPlainTextEdit, QPushButton, QScrollArea,
                             QSpinBox, QVBoxLayout, QWidget)
from PyQt5.QtWidgets import QActionGroup

import theme as themes
import theme_dialog
from cw_dock import CwWidget
from dashboard import Dashboard

APP_DIR = Path(__file__).resolve().parent
SCRIPT = APP_DIR / "qsorder.py"
SAMPLE_RATES = (8000, 11025, 16000, 22050, 44100, 48000)


RECORDER_FLAG = "--recorder"


def attach_std_handles() -> None:
    """A windowed Windows exe has no sys.stdin/stdout; take the handles the GUI passed."""
    if sys.platform != "win32" or sys.stdout is not None:
        return
    try:
        import ctypes
        import msvcrt
        kernel = ctypes.windll.kernel32
        kernel.GetStdHandle.restype = ctypes.c_void_p
        for std, flags, name, mode in ((-10, os.O_RDONLY, "stdin", "r"),
                                       (-11, os.O_WRONLY, "stdout", "w"),
                                       (-12, os.O_WRONLY, "stderr", "w")):
            handle = kernel.GetStdHandle(std)
            if handle in (None, 0, ctypes.c_void_p(-1).value):
                continue
            fd = msvcrt.open_osfhandle(handle, flags)
            setattr(sys, name, os.fdopen(fd, mode, encoding="utf-8", errors="replace"))
    except Exception:  # without handles the recorder just has no output
        pass


def run_recorder_if_requested() -> None:
    if RECORDER_FLAG in sys.argv[1:]:
        sys.argv.remove(RECORDER_FLAG)
        attach_std_handles()
        import qsorder
        sys.exit(qsorder.main(sys.argv[1:]))


def recorder_command() -> list[str]:
    """How to start the recorder: the qsorder program of a build, otherwise the script."""
    exe = Path(sys.executable)
    if getattr(sys, "frozen", False):  # single exe: it starts itself as the recorder
        return [str(exe), RECORDER_FLAG]
    # the recorder needs a python with stdout, so avoid pythonw.exe
    if exe.name.lower() == "pythonw.exe" and exe.with_name("python.exe").is_file():
        exe = exe.with_name("python.exe")
    return [str(exe), "-u", str(SCRIPT)]


def default_folder() -> str:
    n1mm = Path.home() / "Documents" / "N1MM Logger+"
    return str(n1mm / "QsoRecording" if n1mm.is_dir() else Path.home() / "QSOrder")


class PathEdit(QWidget):
    def __init__(self, title: str, directory: bool, placeholder: str = ""):
        super().__init__()
        self.title, self.directory = title, directory
        self.edit = QLineEdit()
        self.edit.setPlaceholderText(placeholder)
        button = QPushButton("…")
        button.setFixedWidth(40)
        button.clicked.connect(self.browse)
        layout = QHBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.addWidget(self.edit, 1)
        layout.addWidget(button)

    def browse(self):
        if self.directory:
            path = QFileDialog.getExistingDirectory(self, self.title, self.text())
        else:
            path, _ = QFileDialog.getOpenFileName(self, self.title, self.text())
        if path:
            self.edit.setText(path)
            self.edit.editingFinished.emit()

    def text(self) -> str:
        return self.edit.text().strip()


def spin(low: int, high: int, value: int, suffix: str = "", special: str = "") -> QSpinBox:
    box = QSpinBox()
    box.setRange(low, high)
    box.setValue(value)
    box.setSuffix(suffix)
    box.setButtonSymbols(QSpinBox.NoButtons)  # type a value or use the mouse wheel
    if special:
        box.setSpecialValueText(special)  # shown for the minimum value
    return box


class Recorder(QObject):
    """Controls the recorder process and owns the three dock contents:
    ``qsorder_widget`` (logger/output), ``radio_widget`` (audio/radio), ``recorder_widget``."""
    running_changed = pyqtSignal(bool)
    recording_saved = pyqtSignal()
    folder_changed = pyqtSignal(str)

    def __init__(self, settings: QSettings):
        super().__init__()
        self.settings = settings
        self.process: QProcess | None = None
        self.partial = b""
        self.stopping = False
        self.kill_timer = QTimer(self, singleShot=True, interval=150_000)
        self.kill_timer.timeout.connect(lambda: self.process and self.process.kill())
        self._build()
        self.load_settings()
        self.refresh_devices()
        self.update_preview()
        self._set_running(False)

    # ---- layout ------------------------------------------------------------
    @staticmethod
    def _scrolling(content: QWidget) -> QScrollArea:
        scroll = QScrollArea()
        scroll.setWidget(content)
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QFrame.NoFrame)
        scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        return scroll

    @staticmethod
    def _group(parent_layout: QVBoxLayout, title: str) -> QFormLayout:
        box = QGroupBox(title)
        layout = QFormLayout(box)
        layout.setVerticalSpacing(6)
        layout.setFieldGrowthPolicy(QFormLayout.AllNonFixedFieldsGrow)
        parent_layout.addWidget(box)
        return layout

    def _build(self):
        # ---- dock "QSOrder": logger connection and output ----
        qso_content = QWidget()
        qso_column = QVBoxLayout(qso_content)
        qso_column.setContentsMargins(10, 10, 10, 10)

        network = self._group(qso_column, "Logger / Network")
        self.port = spin(1, 65535, 12060)
        network.addRow("UDP port (-P)", self.port)
        self.station = spin(-1, 999, -1, special="All")
        network.addRow("Station number (-s)", self.station)

        output = self._group(qso_column, "Output")
        self.folder = PathEdit("Recording folder", True)
        output.addRow("Folder (-p)", self.folder)
        self.lame = PathEdit("lame encoder", False, "auto-detect")
        output.addRow("lame (--lame)", self.lame)
        self.hotkey = QLineEdit("O")
        self.hotkey.setMaxLength(1)
        output.addRow("Hotkey Ctrl+Alt+ (-k)", self.hotkey)
        self.debug = QCheckBox("Write debug log (-D)")
        output.addRow(self.debug)
        qso_column.addStretch(1)
        self.qsorder_widget = self._scrolling(qso_content)
        self.qsorder_widget.setMinimumWidth(390)

        # ---- dock "Radio": audio input and radio selection ----
        radio_content = QWidget()
        radio_column = QVBoxLayout(radio_content)
        radio_column.setContentsMargins(10, 10, 10, 10)

        audio = self._group(radio_column, "Audio input")
        self.device = QComboBox()
        self.device.setMinimumContentsLength(8)
        self.device.setSizeAdjustPolicy(QComboBox.AdjustToMinimumContentsLengthWithIcon)
        reload_button = QPushButton("⟳")
        reload_button.setFixedWidth(40)
        reload_button.setToolTip("Reload the device list (-q)")
        reload_button.clicked.connect(self.refresh_devices)
        row = QHBoxLayout()
        row.addWidget(self.device, 1)
        row.addWidget(reload_button)
        audio.addRow("Input device (-i)", row)
        self.rate = QComboBox()
        self.rate.setEditable(True)
        self.rate.addItems([str(r) for r in SAMPLE_RATES])
        self.rate.setCurrentText("11025")
        audio.addRow("Sample rate, Hz (-R)", self.rate)
        self.buffer = spin(1, 600, 45, " s")
        audio.addRow("Buffer length (-l)", self.buffer)
        self.delay = spin(0, 300, 20, " s")
        audio.addRow("Post-roll after QSO (-d)", self.delay)

        radio = self._group(radio_column, "Radio")
        self.radio = spin(-1, 99, -1, special="All")
        radio.addRow("Radio number (-r)", self.radio)
        self.so2r = QCheckBox("SO2R: left = radio 1, right = radio 2 (-S)")
        radio.addRow(self.so2r)
        self.continuous = QCheckBox("Also record continuously (-C)")
        radio.addRow(self.continuous)
        radio_column.addStretch(1)
        self.radio_widget = self._scrolling(radio_content)
        self.radio_widget.setMinimumWidth(390)

        # the settings can only be changed while the recorder is stopped
        self.settings_widgets = (qso_content, radio_content)

        # ---- dock "Recorder": controls, command line and log ----
        self.recorder_widget = QWidget()
        right = QVBoxLayout(self.recorder_widget)
        right.setContentsMargins(10, 10, 10, 10)
        right.setSpacing(10)

        buttons = QHBoxLayout()
        self.start_button = QPushButton("▶  Start recording")
        self.start_button.setObjectName("primary")
        self.start_button.clicked.connect(self.start)
        self.stop_button = QPushButton("■  Stop")
        self.stop_button.setObjectName("danger")
        self.stop_button.clicked.connect(self.stop)
        self.dump_button = QPushButton("Save buffer now")
        self.dump_button.clicked.connect(lambda: self.send_command(b"dump"))
        self.test_button = QPushButton("Send test QSO")
        self.test_button.setToolTip("Sends a test packet to the local UDP port")
        self.test_button.clicked.connect(self.send_test_qso)
        for button in (self.start_button, self.stop_button, self.dump_button, self.test_button):
            buttons.addWidget(button)
        buttons.addStretch(1)
        self.status = QLabel()
        self.status.setObjectName("status")
        buttons.addWidget(self.status)
        right.addLayout(buttons)

        mono = QFontDatabase.systemFont(QFontDatabase.FixedFont)
        right.addWidget(QLabel("Command line passed to the recorder"))
        self.preview = QLineEdit()
        self.preview.setReadOnly(True)
        self.preview.setFont(mono)
        right.addWidget(self.preview)
        right.addWidget(QLabel("Log"))
        self.log = QPlainTextEdit()
        self.log.setReadOnly(True)
        self.log.setMaximumBlockCount(5000)
        self.log.setFont(mono)
        right.addWidget(self.log, 1)

        for widget in (self.buffer, self.delay, self.port, self.station, self.radio):
            widget.valueChanged.connect(self.update_preview)
        for widget in (self.so2r, self.continuous, self.debug):
            widget.toggled.connect(self.update_preview)
        for widget in (self.folder.edit, self.lame.edit, self.hotkey):
            widget.textChanged.connect(self.update_preview)
        self.rate.currentTextChanged.connect(self.update_preview)
        self.device.currentIndexChanged.connect(self.update_preview)
        self.folder.edit.editingFinished.connect(
            lambda: self.folder_changed.emit(self.output_folder()))

    # ---- parameters ------------------------------------------------------
    def output_folder(self) -> str:
        return str(Path(self.folder.text() or default_folder()).expanduser().resolve())

    def arguments(self) -> list[str]:
        """The command line parameters for qsorder.py."""
        args = ["-p", self.output_folder(),
                "-R", self.rate.currentText().strip(),
                "-l", str(self.buffer.value()),
                "-d", str(self.delay.value()),
                "-P", str(self.port.value()),
                "-k", self.hotkey.text().strip() or "O"]
        device = self.device.currentData()
        if device:
            args += ["-i", str(device["index"])]
        if self.station.value() >= 0:
            args += ["-s", str(self.station.value())]
        if self.radio.value() >= 0:
            args += ["-r", str(self.radio.value())]
        if self.lame.text():
            args += ["--lame", self.lame.text()]
        for box, flag in ((self.so2r, "-S"), (self.continuous, "-C"), (self.debug, "-D")):
            if box.isChecked():
                args.append(flag)
        return args

    def update_preview(self, *_):
        name = "qsorder" if getattr(sys, "frozen", False) else Path(recorder_command()[-1]).name
        self.preview.setText(subprocess.list2cmdline([name, *self.arguments()]))
        self.preview.setCursorPosition(0)

    def refresh_devices(self):
        """Ask the script in a new process, so newly plugged devices are found."""
        wanted = self.device.currentData()
        wanted_key = f"{wanted['name']}|{wanted['hostapi']}" if wanted \
            else self.settings.value("device", "", str)
        try:
            done = subprocess.run(
                [*recorder_command(), "-q", "--json"], capture_output=True,
                encoding="utf-8", errors="replace", timeout=20,
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
            if done.returncode:
                raise RuntimeError((done.stdout + done.stderr).strip())
            devices = json.loads(done.stdout.strip().splitlines()[-1])
        except (OSError, subprocess.SubprocessError, RuntimeError, ValueError, IndexError) as exc:
            devices = []
            self.append_log(f"Could not read the device list: {exc}")
        self.device.blockSignals(True)
        self.device.clear()
        self.device.addItem("Default input device", None)
        for dev in devices:
            self.device.addItem(f"{dev['index']}: {dev['name']} – {dev['hostapi']}", dev)
            if f"{dev['name']}|{dev['hostapi']}" == wanted_key:
                self.device.setCurrentIndex(self.device.count() - 1)
        self.device.blockSignals(False)
        if wanted_key and not self.device.currentData():
            self.append_log("Note: the saved input device is missing, using the default device.")
        self.update_preview()

    def _fields(self):
        return {"buffer": self.buffer, "delay": self.delay, "port": self.port,
                "station": self.station, "radio": self.radio, "so2r": self.so2r,
                "continuous": self.continuous, "debug": self.debug,
                "folder": self.folder.edit, "lame": self.lame.edit, "hotkey": self.hotkey}

    def load_settings(self):
        self.folder.edit.setText(default_folder())
        for key, widget in self._fields().items():
            if not self.settings.contains(key):
                continue
            if isinstance(widget, QSpinBox):
                widget.setValue(self.settings.value(key, type=int))
            elif isinstance(widget, QCheckBox):
                widget.setChecked(self.settings.value(key, type=bool))
            else:
                widget.setText(self.settings.value(key, type=str))
        self.rate.setCurrentText(self.settings.value("rate", "11025", str))

    def save_settings(self):
        for key, widget in self._fields().items():
            if isinstance(widget, QSpinBox):
                self.settings.setValue(key, widget.value())
            elif isinstance(widget, QCheckBox):
                self.settings.setValue(key, widget.isChecked())
            else:
                self.settings.setValue(key, widget.text())
        self.settings.setValue("rate", self.rate.currentText())
        dev = self.device.currentData()
        self.settings.setValue("device", f"{dev['name']}|{dev['hostapi']}" if dev else "")

    # ---- process -----------------------------------------------------------
    def is_running(self) -> bool:
        return self.process is not None

    def _set_running(self, running: bool, text: str = ""):
        for widget in self.settings_widgets:
            widget.setEnabled(not running)
        self.start_button.setEnabled(not running)
        self.stop_button.setEnabled(running)
        self.dump_button.setEnabled(False)
        self.set_status(text or ("Starting …" if running else "Stopped"),
                        "busy" if running else "off")
        self.running_changed.emit(running)

    def set_status(self, text: str, state: str):
        self.status.setText(f"●  {text}")
        self.status.setProperty("state", state)
        self.status.style().unpolish(self.status)
        self.status.style().polish(self.status)

    def start(self):
        if self.process:
            return
        rate = self.rate.currentText().strip()
        if not rate.isdigit() or int(rate) <= 0:
            QMessageBox.warning(self.recorder_widget, "QSOrder",
                                "The sample rate must be a positive number.")
            return
        self.save_settings()
        self.folder_changed.emit(self.output_folder())
        self.partial, self.stopping = b"", False
        self.process = QProcess(self)
        self.process.setProcessChannelMode(QProcess.MergedChannels)
        self.process.readyReadStandardOutput.connect(self._read_output)
        self.process.finished.connect(self._finished)
        self.process.errorOccurred.connect(self._process_error)
        self._set_running(True)
        program, *prefix = recorder_command()
        self.process.start(program, [*prefix, *self.arguments(), "--control-stdin"])

    def send_command(self, command: bytes):
        if self.process:
            self.process.write(command + b"\n")

    def stop(self):
        if self.process and not self.stopping:
            self.stopping = True
            self.stop_button.setEnabled(False)
            self.dump_button.setEnabled(False)
            self.set_status("Stopping …", "busy")
            self.send_command(b"stop")
            self.kill_timer.start()

    def _read_output(self):
        data = self.partial + bytes(self.process.readAllStandardOutput())
        *lines, self.partial = data.split(b"\n")
        for raw in lines:
            self._handle_line(raw.decode("utf-8", "replace").rstrip("\r"))

    def _handle_line(self, line: str):
        self.append_log(line)
        if line.startswith("| Listening on UDP port") and not self.stopping:
            self.set_status(f"Recording (port {self.port.value()})", "on")
            self.dump_button.setEnabled(True)
        if line.startswith(("WAV:", "CTL:")):
            self.recording_saved.emit()

    def _finished(self, code, status):
        if self.process is None:
            return
        self._read_output()
        if self.partial:
            self._handle_line(self.partial.decode("utf-8", "replace"))
        failed = not self.stopping and (code != 0 or status != QProcess.NormalExit)
        self._cleanup()
        self._set_running(False, "Exited with an error (see log)" if failed else "")
        if failed:
            self.set_status("Exited with an error (see log)", "error")
        self.recording_saved.emit()

    def _process_error(self, error):
        if error == QProcess.FailedToStart and self.process:
            self.append_log(f"Failed to start: {self.process.errorString()}")
            self._cleanup()
            self._set_running(False)
            self.set_status("Start failed", "error")

    def _cleanup(self):
        self.kill_timer.stop()
        self.process.deleteLater()
        self.process = None

    def shutdown(self):
        """Stop synchronously when the window is closed."""
        process = self.process
        if process:
            self.stop()
            if not process.waitForFinished(30_000):
                process.kill()
                process.waitForFinished(3000)

    def send_test_qso(self):
        now = datetime.now(timezone.utc)
        fields = {
            "contestname": "TEST", "timestamp": f"{now:%Y-%m-%d %H:%M:%S}", "mycall": "MYCALL",
            "band": "14", "mode": "CW", "call": "TEST",
            "radionr": self.radio.value() if self.radio.value() >= 0 else 1,
            "NetworkedCompNr": max(self.station.value(), 0),
        }
        body = "".join(f"<{k}>{escape(str(v))}</{k}>" for k, v in fields.items())
        packet = f'<?xml version="1.0" encoding="utf-8"?><contactinfo>{body}</contactinfo>'
        try:
            with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as sock:
                sock.sendto(packet.encode(), ("127.0.0.1", self.port.value()))
        except OSError as exc:
            self.append_log(f"Could not send the test packet: {exc}")
            return
        note = f"Test QSO sent to port {self.port.value()}."
        if not self.process:
            note += " The recorder in this window is not running."
        self.append_log(note)

    def append_log(self, line: str):
        self.log.appendPlainText(line)
        self.log.moveCursor(QTextCursor.End)


INFO_HTML = """
<style>a {{ color: {link}; }}</style>
<p>Thanks Vasiliy K3IT for QSorder V2.x Sourcecode.<br>
Based on his version I/Claude created the dashboard for<br>
QSorder using Python V3.12 and PyQT5. Added a CW decoder<br>
and ...<br>
Please remember to upload your recorded contest<br>
qsos to <a href="https://qsorder.hamradiomap.com">https://qsorder.hamradiomap.com</a>.<br>
It could be done via dropbox or new via Telegram.<br>
Any support for Vasiliy is appreciated!</p>
<p>Thanks de Peter DF1LX - <a href="mailto:DF1LX@darc.de">DF1LX@darc.de</a><br>
(a small gui to start "old" QSorder is within my<br>
N1MM_toolbox - download link see <a href="https://df1lx.darc.de">df1lx.darc.de</a>)</p>
"""


class InfoBox(QMessageBox):
    """About box with the large application icon as a faint background image."""

    def __init__(self, parent, link_color: str):
        super().__init__(parent)
        self.setWindowTitle("Info")
        self.setIcon(QMessageBox.NoIcon)
        self.setTextFormat(Qt.RichText)
        self.setTextInteractionFlags(Qt.TextBrowserInteraction)
        self.setText(INFO_HTML.format(link=link_color))
        self.setStandardButtons(QMessageBox.Ok)
        self.setStyleSheet("QLabel { min-width: 480px; }")
        icon = QIcon(str(APP_DIR / "qsorder.ico"))
        sizes = icon.availableSizes()
        self._pixmap = icon.pixmap(max(sizes, key=lambda s: s.width())) if sizes else None

    def paintEvent(self, event):
        super().paintEvent(event)  # box background first
        if not self._pixmap or self._pixmap.isNull():
            return
        # drawn on top, but so faint that the text stays readable
        side = int(min(self.width(), self.height()) * 0.9)
        painter = QPainter(self)
        painter.setOpacity(0.13)
        painter.setRenderHint(QPainter.SmoothPixmapTransform)
        painter.drawPixmap((self.width() - side) // 2, (self.height() - side) // 2,
                           side, side, self._pixmap)


class MainWindow(QMainWindow):
    LAYOUT_VERSION = 2

    def __init__(self, settings: QSettings | None = None):
        super().__init__()
        self.settings = settings or QSettings("qsorder", "qsorder-gui")
        self.setWindowTitle("QSOrder – Contest QSO Recorder")
        self.setWindowIcon(QIcon(str(APP_DIR / "qsorder.ico")))
        self.resize(1400, 900)
        self.setDockOptions(QMainWindow.AllowNestedDocks | QMainWindow.AllowTabbedDocks
                            | QMainWindow.AnimatedDocks)

        # the side docks use the full height, the recorder dock only spans the dashboard
        self.setCorner(Qt.BottomLeftCorner, Qt.LeftDockWidgetArea)
        self.setCorner(Qt.BottomRightCorner, Qt.RightDockWidgetArea)

        self.recorder = Recorder(self.settings)
        self.dashboard = Dashboard(self.recorder.output_folder())
        self.setCentralWidget(self.dashboard)

        self.cw = CwWidget(self.dashboard, self.recorder, self.settings)

        self.docks = {}
        for title, widget in (("QSOrder", self.recorder.qsorder_widget),
                              ("Radio", self.recorder.radio_widget),
                              ("Recorder", self.recorder.recorder_widget),
                              ("CW Decoder", self.cw)):
            dock = QDockWidget(title, self)
            dock.setObjectName(f"dock{title}")  # needed to save and restore the layout
            dock.setWidget(widget)
            dock.setFeatures(QDockWidget.DockWidgetMovable | QDockWidget.DockWidgetFloatable
                             | QDockWidget.DockWidgetClosable)
            self.docks[title] = dock

        view = self.menuBar().addMenu("&View")
        for dock in self.docks.values():
            view.addAction(dock.toggleViewAction())
        view.addSeparator()
        view.addAction("&Reset layout", self.reset_layout)

        self._build_theme_menu()
        self.menuBar().addAction("&Info", self.show_info)

        self.side_status = QLabel("○  Not recording")
        self.statusBar().addPermanentWidget(self.side_status)

        self.reset_layout()
        state = self.settings.value("window_state")
        geometry = self.settings.value("window_geometry")
        if self.settings.value("layout_version", 0, int) == self.LAYOUT_VERSION:
            if geometry:
                self.restoreGeometry(geometry)
            if state:
                self.restoreState(state)

        self.recorder.running_changed.connect(
            lambda on: self.side_status.setText("●  Recorder active" if on else "○  Not recording"))
        self.recorder.recording_saved.connect(self.dashboard.schedule_refresh)
        self.recorder.folder_changed.connect(self.dashboard.set_folder)
        self.dashboard.folder_changed.connect(self._dashboard_folder)
        self.dashboard.refresh()

    # ---- themes ------------------------------------------------------------
    def _build_theme_menu(self):
        menu = self.menuBar().addMenu("&Theme")
        self.theme_group = QActionGroup(self)
        self.theme_actions = {}
        for name in themes.BUILTIN:
            action = menu.addAction(name)
            action.setCheckable(True)
            action.triggered.connect(lambda _=False, n=name: self.set_theme(themes.BUILTIN[n]))
            self.theme_group.addAction(action)
            self.theme_actions[name] = action
        self.custom_action = menu.addAction("")
        self.custom_action.setCheckable(True)
        self.custom_action.setVisible(False)
        self.theme_group.addAction(self.custom_action)
        menu.addSeparator()
        menu.addAction("&Edit theme …", self.edit_theme)
        menu.addAction("&Load theme from XML …", self.load_theme)
        menu.addAction("&Save theme as XML …", lambda: theme_dialog.save_file(self, self.theme))
        self.theme = self._saved_theme()
        self.set_theme(self.theme)

    def _saved_theme(self) -> themes.Theme:
        text = self.settings.value("theme_xml", "", str)
        if text:
            try:
                return themes.from_xml(text)[0]
            except themes.ThemeError:
                pass  # damaged settings: fall back to the default
        return themes.DARK.copy()

    def set_theme(self, theme: themes.Theme):
        self.theme = theme.copy()
        QApplication.instance().setStyleSheet(themes.build_stylesheet(self.theme.colors))
        builtin = themes.BUILTIN.get(self.theme.name)
        is_builtin = builtin is not None and builtin.colors == self.theme.colors
        for name, action in self.theme_actions.items():
            action.setChecked(is_builtin and name == self.theme.name)
        self.custom_action.setVisible(not is_builtin)
        self.custom_action.setText(f"Custom: {self.theme.name}")
        self.custom_action.setChecked(not is_builtin)
        self.settings.setValue("theme_xml", themes.to_xml(self.theme))
        if hasattr(self, "cw"):
            self.cw.apply_colors(self.theme.colors)

    def show_info(self):
        InfoBox(self, self.theme.colors.get("accent", "#4da3ff")).exec_()

    def edit_theme(self):
        editor = theme_dialog.ThemeEditor(self.theme, self)
        editor.changed.connect(self.set_theme)
        editor.exec_()

    def load_theme(self):
        path, _ = QFileDialog.getOpenFileName(self, "Load theme", str(Path.home()),
                                              "Theme (*.xml)")
        if path and (loaded := theme_dialog.load_file(self, path)):
            self.set_theme(loaded)

    def reset_layout(self):
        """QSOrder and Radio stacked on the left, Recorder and CW Decoder below the dashboard."""
        for dock in self.docks.values():
            dock.setFloating(False)
            self.removeDockWidget(dock)
        qsorder, radio, recorder, decoder = (
            self.docks[n] for n in ("QSOrder", "Radio", "Recorder", "CW Decoder"))
        self.addDockWidget(Qt.LeftDockWidgetArea, qsorder)
        self.addDockWidget(Qt.LeftDockWidgetArea, radio)
        self.splitDockWidget(qsorder, radio, Qt.Vertical)
        self.addDockWidget(Qt.BottomDockWidgetArea, recorder)
        self.splitDockWidget(recorder, decoder, Qt.Horizontal)
        for dock in self.docks.values():
            dock.show()
        self.resizeDocks([qsorder, radio], [400, 430], Qt.Vertical)
        self.resizeDocks([recorder], [270], Qt.Vertical)
        self.resizeDocks([recorder, decoder], [620, 480], Qt.Horizontal)

    def _dashboard_folder(self, folder: str):
        # while recording, the running recorder keeps its own folder
        if not self.recorder.is_running():
            self.recorder.folder.edit.setText(folder)

    def closeEvent(self, event):
        if self.recorder.is_running():
            answer = QMessageBox.question(
                self, "QSOrder", "Recording is still running. Stop and quit?")
            if answer != QMessageBox.Yes:
                event.ignore()
                return
        self.recorder.save_settings()
        self.cw.save_settings()
        self.settings.setValue("window_geometry", self.saveGeometry())
        self.settings.setValue("window_state", self.saveState())
        self.settings.setValue("layout_version", self.LAYOUT_VERSION)
        self.recorder.shutdown()
        self.cw.shutdown()
        self.dashboard.player.stop()
        if self.dashboard.scanner:
            self.dashboard.scanner.wait(10_000)
        event.accept()


def main() -> int:
    run_recorder_if_requested()
    QApplication.setAttribute(Qt.AA_EnableHighDpiScaling, True)
    QApplication.setAttribute(Qt.AA_UseHighDpiPixmaps, True)
    app = QApplication(sys.argv)
    app.setStyle("Fusion")
    if sys.platform == "win32":
        app.setFont(QFont("Segoe UI", 10))
    window = MainWindow()
    window.show()
    return app.exec_()


if __name__ == "__main__":
    sys.exit(main())
