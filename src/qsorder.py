#!/usr/bin/env python3
"""qsorder - a contest QSO recorder (port for Python 3.11 / 3.12).

Original author: Vasiliy Gokoyev, K3IT  (https://github.com/k3it/qsorder), v2.15
Port to current Python and bug fixes: 2026, see CHANGES.md

qsorder is free software: you can redistribute it and/or modify it under the
terms of the GNU General Public License as published by the Free Software
Foundation, either version 3 of the License, or (at your option) any later
version. It is distributed WITHOUT ANY WARRANTY; see the LICENSE file.
"""

from __future__ import annotations

import argparse
import json
import logging
import os
import queue
import re
import shutil
import socket
import subprocess
import sys
import threading
import wave
import zlib
from collections import deque
from datetime import datetime, timezone
from pathlib import Path
from xml.dom.minidom import parseString

from dateutil import parser as dateparser

VERSION = "3.0.0"
CHUNK = 1024
FORMAT = "int16"
CHANNELS = 2
SAMPLE_WIDTH = 2  # bytes per sample for int16
DEBUG_FILE = "qsorder-debug-log.txt"
EXIT_MAGIC = b"qsorder_exit_loop_DEADBEEF"
LOW_DISK_MB = 100

# Suppress console windows for lame.exe on Windows (0 on other systems)
NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)

sd = None  # sounddevice, imported on demand so that --help works without PortAudio


class QsorderError(Exception):
    """Fatal error with a message meant for the user."""


def load_sounddevice():
    global sd
    if sd is None:
        try:
            import sounddevice
        except (ImportError, OSError) as exc:
            raise QsorderError(f"Cannot load the sounddevice module: {exc}") from exc
        sd = sounddevice
    return sd


def utcnow() -> datetime:
    """Current UTC time as a naive datetime (N1MM timestamps are naive UTC)."""
    return datetime.now(timezone.utc).replace(tzinfo=None)


def safe_name(text: str) -> str:
    """Make a string usable as part of a file name on Windows and Unix."""
    cleaned = re.sub(r'[<>:"/\\|?*\x00-\x1f]', "-", str(text)).strip(" .")
    return cleaned[:120] or "unknown"


def free_space_mb(folder) -> float:
    return shutil.disk_usage(folder).free / 1024 / 1024


def find_lame(explicit: str | None = None) -> str | None:
    """Explicit path, then lame(.exe) next to this program, then the system PATH."""
    if explicit:
        found = shutil.which(explicit)
        return os.path.abspath(found) if found else None
    name = "lame.exe" if os.name == "nt" else "lame"
    folders = [Path(sys.executable).resolve().parent] if getattr(sys, "frozen", False) \
        else [Path(__file__).resolve().parent]
    if getattr(sys, "_MEIPASS", None):  # lame packed into the single exe
        folders.append(Path(sys._MEIPASS))
    for folder in folders:
        if (folder / name).is_file():
            return str(folder / name)
    return shutil.which("lame")


def unique_stem(directory: Path, stem: str) -> str:
    """Never overwrite an existing recording: append _2, _3, ... if necessary."""
    candidate, number = stem, 1
    while any((directory / f"{candidate}{ext}").exists() for ext in (".wav", ".mp3")):
        number += 1
        candidate = f"{stem}_{number}"
    return candidate


def list_input_devices() -> list[dict]:
    sounddevice = load_sounddevice()
    result = []
    for index, dev in enumerate(sounddevice.query_devices()):
        if dev["max_input_channels"] <= 0:
            continue
        try:
            sounddevice.check_input_settings(device=index, channels=CHANNELS, dtype=FORMAT)
        except Exception:  # PortAudio raises several exception types here
            continue
        api = sounddevice.query_hostapis(dev["hostapi"])["name"]
        result.append({"index": index, "name": dev["name"], "hostapi": api})
    return result


def parse_contact(packet: bytes, now: datetime) -> dict:
    """Extract the fields of an N1MM / TR4W contact packet.

    Raises an exception for anything that is not a complete contact packet.
    """
    if b"<!DOCTYPE" in packet:
        raise ValueError("DTD in packet rejected")
    dom = parseString(packet)

    def field(tag: str) -> str:
        return dom.getElementsByTagName(tag)[0].firstChild.nodeValue.strip()

    info = {
        key: field(tag)
        for key, tag in (
            ("call", "call"), ("mycall", "mycall"), ("mode", "mode"),
            ("band", "band"), ("contest", "contestname"),
            ("station", "NetworkedCompNr"), ("timestamp", "timestamp"),
            ("radio", "radionr"),
        )
    }

    def to_utc(dayfirst: bool) -> datetime:
        value = dateparser.parse(info["timestamp"], dayfirst=dayfirst)
        if value.tzinfo:
            value = value.astimezone(timezone.utc).replace(tzinfo=None)
        return value

    stamp = to_utc(False)
    # if the month does not match, give the DD-MM-YY format precedence
    if stamp.month != now.month:
        stamp = to_utc(True)
    info["timestamp"] = stamp
    return info


class ContinuousRecorder(threading.Thread):
    """Writes an uninterrupted mp3 stream, starting a new file every hour."""

    def __init__(self, lame: str, rate: int, base: Path, maxchunks: int):
        super().__init__(daemon=True)
        self.lame, self.rate, self.base = lame, rate, base
        self.chunks: queue.Queue[bytes] = queue.Queue(maxsize=maxchunks)
        self.stop_event = threading.Event()
        self.process: subprocess.Popen | None = None
        self.filename: Path | None = None

    def feed(self, data: bytes) -> None:
        try:
            self.chunks.put_nowait(data)
        except queue.Full:
            pass  # the encoder cannot keep up; never block the audio callback

    def _open(self, now: datetime) -> None:
        folder = self.base / f"AUDIO_{now.year}"
        folder.mkdir(parents=True, exist_ok=True)
        stem = unique_stem(folder, f"CONTEST_AUDIO_{now:%Y%m%d_%H%M}Z")
        self.filename = folder / f"{stem}.mp3"
        command = [
            self.lame, "-r", "--signed", "--bitwidth", "16", "--little-endian",
            "-s", str(self.rate / 1000), "-h", "--flush", "--quiet",
            "--tt", "Qsorder Contest Recording", "--ty", str(now.year),
            "--tc", self.filename.name, "-", str(self.filename),
        ]
        self.process = subprocess.Popen(
            command, stdin=subprocess.PIPE, stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL, creationflags=NO_WINDOW,
        )
        print(f"CTL: {now:%H:%M}Z started new .mp3 file: {self.filename}")
        self._report_space()

    def _report_space(self) -> None:
        free = free_space_mb(self.base)
        print(f"CTL: Disk free space: {free / 1024:.2f} GB")
        if free < LOW_DISK_MB:
            print("CTL: WARNING: Low Disk space")

    def _close(self) -> None:
        if self.process is None:
            return
        try:
            self.process.stdin.close()  # EOF lets lame finish the file properly
            self.process.wait(timeout=10)
        except (OSError, subprocess.TimeoutExpired):
            self.process.kill()
        self.process = None

    def run(self) -> None:
        try:
            now = utcnow()
            self._open(now)
            hour, minute = now.hour, now.minute
            while not (self.stop_event.is_set() and self.chunks.empty()):
                now = utcnow()
                if now.hour != hour:  # new file at the top of each hour
                    self._close()
                    self._open(now)
                    hour = now.hour
                if now.minute != minute and now.minute % 10 == 0 and now.minute != 0:
                    print(f"CTL: {now:%H:%M}Z ...recording: {self.filename}")
                    self._report_space()
                    minute = now.minute
                try:
                    data = self.chunks.get(timeout=0.2)
                except queue.Empty:
                    continue
                self.process.stdin.write(data)
        except OSError as exc:
            print(f"CTL: ERROR: continuous recording stopped: {exc}")
        finally:
            self._close()

    def stop(self) -> None:
        self.stop_event.set()
        self.join(timeout=15)


class Recorder:
    def __init__(self, options: argparse.Namespace):
        self.options = options
        self.rate = options.sample_rate
        self.base = Path.cwd()
        self.lame = find_lame(options.lame)
        self.frames: deque[bytes] = deque(maxlen=int(options.buffer_length * self.rate / CHUNK) + 1)
        self.frames_lock = threading.Lock()
        self.dump_lock = threading.Lock()
        self.jobs_lock = threading.Lock()
        self.pending: dict[int, tuple[threading.Timer, tuple]] = {}
        self.timers: list[threading.Timer] = []
        self.job_counter = 0
        self.stop_event = threading.Event()
        self.continuous: ContinuousRecorder | None = None

    # ---- audio -----------------------------------------------------------
    def callback(self, in_data, frame_count, time_info, status) -> None:
        data = bytes(in_data)  # PortAudio reuses the buffer, so we must copy it
        with self.frames_lock:
            self.frames.append(data)
        if self.continuous:
            self.continuous.feed(data)

    def dump_audio(self, call, contest, mode, band, qso_time, radio_nr) -> Path | None:
        """Save the current audio buffer as WAV and convert it to mp3."""
        with self.frames_lock:
            audio = b"".join(self.frames)
        if not audio:
            print("WAV: audio buffer is empty, nothing saved")
            return None

        name = safe_name(f"{call}_{contest}_{mode}")
        with self.dump_lock:
            try:
                folder = self.base / f"{safe_name(contest)}_{qso_time.year}"
                folder.mkdir(parents=True, exist_ok=True)
                stem = unique_stem(
                    folder, f"{name}_{qso_time:%Y%m%d_%H%M%S}Z_{safe_name(band)}MHz")
                wav_path = folder / f"{stem}.wav"
                with wave.open(str(wav_path), "wb") as wav:
                    wav.setnchannels(CHANNELS)
                    wav.setsampwidth(SAMPLE_WIDTH)
                    wav.setframerate(self.rate)
                    wav.writeframes(audio)
            except (OSError, wave.Error) as exc:
                print(f"WAV: ERROR: unable to write WAV file: {exc}")
                return None
            return self._encode(wav_path, name, band, qso_time, radio_nr)

    def _encode(self, wav_path: Path, name, band, qso_time, radio_nr) -> Path:
        stamp = f"{utcnow():%m-%d %H:%M:%S}"
        if not self.lame:
            print(f"WAV: {stamp} saved {wav_path.name} (lame not found, keeping WAV)")
            return wav_path
        mp3_path = wav_path.with_suffix(".mp3")
        command = [self.lame, "--tt", wav_path.stem, "--ta", "QSO Audio",
                   "--ty", str(qso_time.year), "-h"]
        if self.options.so2r and str(radio_nr) in ("1", "2"):
            command += ["-m", "l" if str(radio_nr) == "1" else "r"]
        command += [str(wav_path), str(mp3_path)]
        logging.debug("running %s", command)
        try:
            done = subprocess.run(
                command, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT, timeout=120, check=True, creationflags=NO_WINDOW)
        except (OSError, subprocess.SubprocessError) as exc:
            print(f"WAV: could not convert wav to mp3, keeping {wav_path}: {exc}")
            mp3_path.unlink(missing_ok=True)
            return wav_path
        gain = re.search(r"\S*Replay.+", done.stdout.decode(errors="replace"))
        wav_path.unlink(missing_ok=True)
        print(f"WAV: {stamp} {name[:20]}..{band}Mhz.mp3 {gain.group(0).strip() if gain else ''}")
        return mp3_path

    def manual_dump(self) -> None:
        print(f"QSO: {utcnow():%m-%d %H:%M:%S} HOTKEY pressed")
        self.dump_audio("HOTKEY", "AUDIO", "RF", 0, utcnow(), None)

    # ---- delayed saving --------------------------------------------------
    def schedule(self, args: tuple) -> None:
        with self.jobs_lock:
            self.job_counter += 1
            job = self.job_counter
            timer = threading.Timer(self.options.delay, self._run_job, [job])
            self.pending[job] = (timer, args)
            self.timers = [t for t in self.timers if t.is_alive()] + [timer]
            timer.start()

    def _run_job(self, job: int) -> None:
        with self.jobs_lock:
            entry = self.pending.pop(job, None)
        if entry:
            self.dump_audio(*entry[1])

    def flush_jobs(self) -> None:
        """On shutdown, save QSOs that are still waiting for their delay."""
        with self.jobs_lock:
            waiting = list(self.pending.items())
        if waiting:
            print(f"CTL: saving {len(waiting)} pending QSO(s) before exit")
        for job, (timer, _) in waiting:
            timer.cancel()
            self._run_job(job)
        for timer in self.timers:
            if timer.is_alive():
                timer.join(timeout=130)

    # ---- network ---------------------------------------------------------
    def handle_packet(self, packet: bytes, seen: set[int]) -> None:
        logging.debug("UDP packet received: %r", packet)
        checksum = zlib.crc32(packet)
        if checksum in seen:
            logging.debug("DUPE packet skipped")
            return
        seen.add(checksum)
        now = utcnow()
        try:
            qso = parse_contact(packet, now)
            stamp = f"{qso['timestamp']:%m-%d %H:%M:%S}"
            call, band = qso["call"], qso["band"]
            opts = self.options
            if opts.station_nr is not None and opts.station_nr >= 0 \
                    and opts.station_nr != int(qso["station"]):
                print(f"QSO: {stamp} {call} {band} --- ignoring from stn {qso['station']}")
                return
            if opts.radio_nr is not None and opts.radio_nr >= 0 \
                    and opts.radio_nr != int(qso["radio"]):
                print(f"QSO: {stamp} {call} {band} --- ignoring from radio/VFO {qso['radio']}")
                return
            age = (now - qso["timestamp"]).total_seconds()
            if abs(age) > opts.delay:
                kind = "sec old QSO" if age > 0 else "sec QSO in the 'future'"
                print(f"---: {stamp} {call} {band} --- ignoring {abs(age):.0f} {kind}."
                      " Check clock settings?")
                return
        except Exception:  # ignore, probably some other UDP packet
            logging.debug("Could not parse previous packet", exc_info=True)
            return
        print(f"QSO: {stamp} {call} {band}")
        self.schedule((f"{call}_de_{qso['mycall']}", qso["contest"], qso["mode"],
                       band, qso["timestamp"], qso["radio"]))

    # ---- control ---------------------------------------------------------
    def read_control(self) -> None:
        """Commands from the GUI on stdin: 'dump' and 'stop'. EOF also stops."""
        buffer = b""
        while not self.stop_event.is_set():
            try:
                data = os.read(sys.stdin.fileno(), 256)
            except (OSError, ValueError):
                data = b""
            if not data:
                break
            buffer += data
            *lines, buffer = buffer.split(b"\n")
            for line in lines:
                command = line.strip().lower()
                if command == b"dump":
                    self.manual_dump()
                elif command == b"stop":
                    self.stop_event.set()
        self.stop_event.set()

    def setup_hotkey(self) -> bool:
        try:
            import keyboard
            keyboard.add_hotkey("ctrl+alt+" + self.options.hot_key.lower(), self.manual_dump)
        except Exception:  # missing module, missing root rights on Linux, ...
            return False
        return True

    def select_device(self):
        sounddevice = load_sounddevice()
        index = self.options.device_index
        try:
            info = sounddevice.query_devices(device=index, kind="input")
            api = sounddevice.query_hostapis(info["hostapi"])["name"]
        except Exception as exc:
            raise QsorderError(f"Invalid or missing input device: {exc}") from exc
        print(f"| Input Device : {info['name']} {api}")
        return index

    def run(self) -> None:
        opts = self.options
        if opts.continuous and not self.lame:
            raise QsorderError("Continuous recording needs the lame encoder (see --lame)")

        print("-------------------------------------------------------")
        print(f"|  v{VERSION} QSO Recorder for N1MM Logger+ (orig. K3IT)")
        print("-------------------------------------------------------")
        device = self.select_device()

        sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        stream = None
        try:
            sock.setsockopt(socket.SOL_SOCKET, socket.SO_BROADCAST, 1)
            sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            try:
                sock.bind(("", opts.port))
            except OSError as exc:
                raise QsorderError(f"Cannot listen on UDP port {opts.port}: {exc}") from exc
            sock.settimeout(0.5)

            try:
                stream = sd.RawInputStream(
                    dtype=FORMAT, channels=CHANNELS, device=device, samplerate=self.rate,
                    blocksize=CHUNK, callback=self.callback)
                if opts.continuous:
                    self.continuous = ContinuousRecorder(
                        self.lame, self.rate, self.base, self.frames.maxlen * 4)
                    self.continuous.start()
                stream.start()
            except Exception as exc:
                raise QsorderError(f"Cannot open the audio stream: {exc}") from exc

            seconds = self.frames.maxlen * CHUNK / self.rate
            print(f"| {CHANNELS} ch x {seconds:.0f} secs audio buffer")
            print(f"| Delay: {opts.delay} secs")
            if opts.delay >= opts.buffer_length:
                print("| WARNING: delay is not shorter than the buffer, the QSO will be cut off")
            print(f"| Output directory {self.base}")
            print(f"| MP3 encoder: {self.lame or 'not found, saving WAV files'}")
            if self.setup_hotkey():
                print(f"| Hotkey: CTRL+ALT+{opts.hot_key.upper()}")
            else:
                print("| Hotkey functionality is disabled")
            if opts.station_nr is not None and opts.station_nr >= 0:
                print(f"| Recording only station {opts.station_nr} QSOs")
            if opts.radio_nr is not None and opts.radio_nr >= 0:
                print(f"| Recording only radio {opts.radio_nr} QSOs")
            if opts.continuous:
                print("| Full contest recording enabled.")
            print(f"| Listening on UDP port {opts.port}")
            print("-------------------------------------------------------")

            if opts.control_stdin:
                threading.Thread(target=self.read_control, daemon=True).start()

            seen: set[int] = set()
            while not self.stop_event.is_set():
                if not stream.active:
                    raise QsorderError("The audio stream stopped (device removed?)")
                try:
                    packet = sock.recv(65535)
                except TimeoutError:
                    continue
                if EXIT_MAGIC in packet:
                    print("Received magic Exit packet")
                    break
                self.handle_packet(packet, seen)
        except KeyboardInterrupt:
            print("73! K3IT")
        finally:
            sock.close()
            self.flush_jobs()
            if stream is not None:
                stream.close()
            if self.continuous:
                self.continuous.stop()
            print("CTL: recorder stopped")


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="qsorder", description="Contest QSO recorder")
    add = parser.add_argument
    add("-D", "--debug", action="store_true", help="Save debug info [default=%(default)s]")
    add("-d", "--delay", type=int, default=20,
        help="Capture x seconds after QSO log entry [default=%(default)s]")
    add("-i", "--device-index", type=int, default=None,
        help="Index of the recording input (use -q to list) [default=%(default)s]")
    add("-k", "--hot-key", default="O",
        help="Hotkey for manual recording Ctrl-Alt-<hot_key> [default=%(default)s]")
    add("-l", "--buffer-length", type=int, default=45,
        help="Audio buffer length in secs [default=%(default)s]")
    add("-C", "--continuous", action="store_true",
        help="Record continuous audio stream in addition to individual QSOs")
    add("-P", "--port", type=int, default=12060, help="UDP Port [default=%(default)s]")
    add("-p", "--path", default=None, help="Base directory for audio files")
    add("-q", "--query-inputs", action="store_true", help="Query and print input devices")
    add("-S", "--so2r", action="store_true",
        help="SO2R mode, downmix to mono: Left Ch - Radio1 QSOs, Right Ch - Radio2 QSOs")
    add("-s", "--station-nr", type=int, default=None, help="Network Station Number")
    add("-r", "--radio-nr", type=int, default=None, help="Radio Number")
    add("-R", "--sample-rate", type=int, default=11025,
        help="Audio sampling rate [default=%(default)s]")
    add("--lame", default=None, help="Path of the lame encoder")
    add("--json", action="store_true", help=argparse.SUPPRESS)
    add("--control-stdin", action="store_true", help=argparse.SUPPRESS)
    return parser


def main(argslist: list[str] | None = None) -> int:
    parser = build_parser()
    options = parser.parse_args(argslist)

    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            extra = {"encoding": "utf-8"} if options.control_stdin or options.json else {}
            stream.reconfigure(line_buffering=True, errors="replace", **extra)

    if len(options.hot_key) != 1:
        parser.error("Hotkey should be a single character")
    if options.delay < 0 or options.buffer_length <= 0 or options.sample_rate <= 0:
        parser.error("delay must be >= 0, buffer length and sample rate must be > 0")
    if not 0 < options.port < 65536:
        parser.error("port must be between 1 and 65535")

    try:
        if options.query_inputs:
            devices = list_input_devices()
            if options.json:
                print(json.dumps(devices))
            else:
                print("\nDevice index Description\n------------ -----------")
                for dev in devices:
                    print(f"\t {dev['index']} \t {dev['name']}  -  {dev['hostapi']}")
            return 0

        if options.lame:  # resolve before changing the directory
            options.lame = find_lame(options.lame) or options.lame
        if options.path:
            try:
                os.makedirs(options.path, exist_ok=True)
                os.chdir(options.path)
            except OSError as exc:
                raise QsorderError(f"Cannot use output directory: {exc}") from exc
        if options.debug:
            logging.basicConfig(filename=DEBUG_FILE, level=logging.DEBUG,
                                format="%(asctime)s %(message)s", force=True)
            logging.debug("debug log started, options: %s", options)

        Recorder(options).run()
    except QsorderError as exc:
        print(f"ERROR: {exc}")
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
