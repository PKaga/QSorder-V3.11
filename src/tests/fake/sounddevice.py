"""Stand-in for sounddevice in tests: a 700 Hz tone, delivered in a REUSED buffer
(PortAudio behaves like that)."""
import array
import math
import os
import threading
import wave
import time

_DEVICES = [
    {"name": "Fake Line In", "hostapi": 0, "max_input_channels": 2,
     "default_samplerate": 11025.0},
    {"name": "Fake Speakers", "hostapi": 0, "max_input_channels": 0},
]


def _wav_source():
    path = os.environ.get("FAKE_AUDIO_WAV")
    if not path:
        return None
    with wave.open(path) as wav:
        data = array.array("h")
        data.frombytes(wav.readframes(wav.getnframes()))
        return data[0::wav.getnchannels()]


def query_devices(device=None, kind=None):
    if kind is None and device is None:
        return _DEVICES
    index = 0 if device is None else device
    if not 0 <= index < len(_DEVICES) or not _DEVICES[index]["max_input_channels"]:
        raise ValueError(f"no input device {index}")
    return _DEVICES[index]


def query_hostapis(index):
    return {"name": "Fake API"}


def check_input_settings(**kwargs):
    pass


class RawInputStream:
    def __init__(self, samplerate, blocksize, callback, **kwargs):
        self.rate, self.blocksize, self.callback = samplerate, blocksize, callback
        self.active = False
        self._thread = None

    def _run(self):
        buffer = bytearray(self.blocksize * 4)
        sample = 0
        source = _wav_source()  # FAKE_AUDIO_WAV: loop a (mono) wav file instead of the tone
        while self.active:
            data = array.array("h")
            for _ in range(self.blocksize):
                if source:
                    value = source[sample % len(source)]
                    data.extend((value, value))
                else:
                    value = int(9000 * math.sin(2 * math.pi * 700 * sample / self.rate))
                    data.extend((value, value // 2))
                sample += 1
            buffer[:] = data.tobytes()
            self.callback(buffer, self.blocksize, None, None)
            buffer[:] = bytes(len(buffer))  # invalidated after the callback
            time.sleep(self.blocksize / self.rate)

    def start(self):
        self.active = True
        self._thread = threading.Thread(target=self._run, daemon=True)
        self._thread.start()

    def close(self):
        self.active = False
        if self._thread:
            self._thread.join()
