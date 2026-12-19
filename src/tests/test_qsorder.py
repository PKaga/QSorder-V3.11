"""Tests without sound card:  python -m pytest tests"""
import array
import json
import os
import shutil
import socket
import subprocess
import sys
import time
import wave
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
FAKE = ROOT / "tests" / "fake"
sys.path.insert(0, str(ROOT))

import qsorder  # noqa: E402
import recordings  # noqa: E402

HAS_LAME = shutil.which("lame") is not None
ENV = dict(os.environ, PYTHONPATH=str(FAKE))


def free_port():
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as sock:
        sock.bind(("", 0))
        return sock.getsockname()[1]


def packet(call="UT0UM/P", offset=0, station=0, radio=1, band="14"):
    stamp = datetime.now(timezone.utc) + timedelta(seconds=offset)
    return (f"<?xml version='1.0'?><contactinfo><contestname>OKOMDX_DX</contestname>"
            f"<timestamp>{stamp:%Y-%m-%d %H:%M:%S}</timestamp><mycall>K3IT</mycall>"
            f"<band>{band}</band><mode>CW</mode><call>{call}</call><radionr>{radio}</radionr>"
            f"<NetworkedCompNr>{station}</NetworkedCompNr></contactinfo>").encode()


class Running:
    def __init__(self, folder, *args, wait=True):
        self.port = free_port()
        self.process = subprocess.Popen(
            [sys.executable, "-u", str(ROOT / "qsorder.py"), "-p", str(folder),
             "-P", str(self.port), "--control-stdin", *args],
            stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
            env=ENV, bufsize=0)
        self.lines = []
        if wait:
            while True:
                line = self.process.stdout.readline().decode()
                assert line, "recorder ended early:\n" + "".join(self.lines)
                self.lines.append(line)
                if line.startswith("----") and any("Listening" in x for x in self.lines):
                    break
            time.sleep(0.8)  # fill the audio buffer

    def send(self, data):
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as sock:
            sock.sendto(data, ("127.0.0.1", self.port))

    def command(self, text):
        self.process.stdin.write(text.encode() + b"\n")

    def stop(self):
        self.command("stop")
        out = self.process.communicate(timeout=60)[0].decode()
        return "".join(self.lines) + out


def decode(path):
    """Decode an mp3 with lame and return (channels, rate, samples)."""
    target = path.with_suffix(".decoded.wav")
    subprocess.run(["lame", "--quiet", "--decode", str(path), str(target)], check=True)
    with wave.open(str(target)) as wav:
        result = (wav.getnchannels(), wav.getframerate(),
                  array.array("h", wav.readframes(wav.getnframes())))
    target.unlink()
    return result


def test_help_and_query():
    for args, expected in ((["-h"], "show this help message"), (["-q"], "Fake Line In")):
        done = subprocess.run([sys.executable, str(ROOT / "qsorder.py"), *args], env=ENV,
                              capture_output=True, text=True)
        assert done.returncode == 0 and expected in done.stdout
    done = subprocess.run([sys.executable, str(ROOT / "qsorder.py"), "-q", "--json"],
                          env=ENV, capture_output=True, text=True)
    assert [d["index"] for d in json.loads(done.stdout)] == [0]


@pytest.mark.skipif(not HAS_LAME, reason="lame not installed")
def test_qso_saved_as_mp3_with_audio(tmp_path):
    rec = Running(tmp_path, "-d", "1", "-i", "0")
    data = packet()
    rec.send(data)
    rec.send(data)  # duplicate
    time.sleep(2.5)
    out = rec.stop()
    assert rec.process.returncode == 0, out
    files = list(tmp_path.rglob("*.mp3"))
    assert len(files) == 1, out
    assert not list(tmp_path.rglob("*.wav"))
    channels, rate, samples = decode(files[0])
    assert channels == 2 and rate == 11025
    assert len(samples) > 11025 and max(samples) > 5000, "recording is empty or silent"
    item = recordings.scan(tmp_path)[0]
    assert (item.call, item.mycall, item.contest, item.mode, item.band) == \
        ("UT0UM/P", "K3IT", "OKOMDX_DX", "CW", "14")
    assert "ReplayGain" in out


def test_filters_and_garbage(tmp_path):
    rec = Running(tmp_path, "-d", "5", "-s", "0", "-r", "2")
    rec.send(b"garbage")
    rec.send(packet(station=3, radio=2))
    rec.send(packet(station=0, radio=1))
    rec.send(packet(offset=-3600, radio=2))
    rec.send(packet(offset=3600, radio=2))
    time.sleep(1)
    out = rec.stop()
    assert "ignoring from stn 3" in out
    assert "ignoring from radio/VFO 1" in out
    assert "old QSO" in out and "'future'" in out
    assert not list(tmp_path.rglob("*.*"))


def test_stop_saves_pending_and_manual_dump_without_lame(tmp_path):
    rec = Running(tmp_path, "-d", "200", "-l", "300", "--lame", "does-not-exist")
    rec.send(packet(band="3,5"))
    time.sleep(0.5)
    rec.command("dump")
    time.sleep(0.5)
    started = time.time()
    out = rec.stop()
    assert time.time() - started < 15, out
    kinds = sorted(i.kind for i in recordings.scan(tmp_path))
    assert kinds == ["Hotkey", "QSO"], out
    for path in tmp_path.rglob("*.wav"):
        with wave.open(str(path)) as wav:
            assert wav.getnframes() > 1000


def test_eof_on_stdin_stops(tmp_path):
    rec = Running(tmp_path)
    rec.process.stdin.close()
    assert rec.process.wait(timeout=10) == 0


@pytest.mark.skipif(not HAS_LAME, reason="lame not installed")
@pytest.mark.parametrize("radio,loud", [(1, 8000), (2, 4000)])
def test_so2r_picks_channel(tmp_path, radio, loud):
    rec = Running(tmp_path, "-d", "1", "-S")
    rec.send(packet(radio=radio))
    time.sleep(2.3)
    rec.stop()
    channels, _, samples = decode(next(tmp_path.rglob("*.mp3")))
    assert channels == 1
    assert loud < max(samples) < loud + 2500  # left 9000, right 4500


@pytest.mark.skipif(not HAS_LAME, reason="lame not installed")
def test_continuous(tmp_path):
    rec = Running(tmp_path, "-C")
    time.sleep(2)
    out = rec.stop()
    assert "started new .mp3 file" in out and "Disk free space" in out
    path = next(tmp_path.rglob("CONTEST_AUDIO*.mp3"))
    channels, rate, samples = decode(path)
    assert channels == 2 and rate == 11025
    assert len(samples) / 2 / rate > 2 and max(samples) > 5000


def test_port_error_and_bad_arguments(tmp_path):
    rec = Running(tmp_path, "-i", "7", wait=False)
    out = rec.process.communicate(timeout=20)[0].decode()
    assert rec.process.returncode == 1 and "Invalid or missing input device" in out
    with pytest.raises(SystemExit):
        qsorder.main(["-k", "AB"])


def test_parsing_helpers(tmp_path):
    assert "/" not in qsorder.safe_name("../a/b") and qsorder.safe_name("..") == "unknown"
    with pytest.raises(ValueError):
        qsorder.parse_contact(b"<!DOCTYPE x><x/>", qsorder.utcnow())
    old = recordings.parse_recording(
        Path("W1AW_de_K3IT_CQ-WW-CW_CW_20161126_235959Z_3.5MHz.mp3"))
    assert (old.contest, old.band, old.time.second) == ("CQ-WW-CW", "3.5", 59)
    cont = recordings.parse_recording(Path("CONTEST_AUDIO_20261128_1900Z.mp3"))
    assert cont.kind == recordings.CONTINUOUS
    assert recordings.parse_recording(Path("music.mp3")).kind == recordings.OTHER


def test_gui_starts_the_script_when_not_frozen():
    gui = pytest.importorskip("qsorder_gui", exc_type=ImportError)
    assert gui.recorder_command()[1:] == ["-u", str(ROOT / "qsorder.py")]


def test_single_exe_command(monkeypatch, tmp_path):
    gui = pytest.importorskip("qsorder_gui", exc_type=ImportError)
    monkeypatch.setattr(sys, "frozen", True, raising=False)
    monkeypatch.setattr(sys, "executable", str(tmp_path / "QSOrder.exe"))
    assert gui.recorder_command() == [str(tmp_path / "QSOrder.exe"), "--recorder"]
