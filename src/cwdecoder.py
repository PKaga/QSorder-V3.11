"""CW (Morse) decoder. Pure Python, no numpy, no Qt.

Pipeline:   samples -> Goertzel filter at the CW tone (5 ms blocks) -> envelope
            -> adaptive key detector (on/off) -> debounce -> Morse timing -> text

* ``decode_file`` / ``decode_samples``: offline decoding of a recording. Tone and speed are
  measured first, so even the first character is decoded correctly. Every character
  gets the time at which it ended, so a GUI can show the text in step with playback.
* ``CwDecoder``: streaming decoder for live audio (tone and speed adapt continuously).
"""

from __future__ import annotations

import array
import itertools
import math
import os
import subprocess
import sys
import tempfile
import wave
from pathlib import Path

NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)

MORSE = {
    ".-": "A", "-...": "B", "-.-.": "C", "-..": "D", ".": "E", "..-.": "F", "--.": "G",
    "....": "H", "..": "I", ".---": "J", "-.-": "K", ".-..": "L", "--": "M", "-.": "N",
    "---": "O", ".--.": "P", "--.-": "Q", ".-.": "R", "...": "S", "-": "T", "..-": "U",
    "...-": "V", ".--": "W", "-..-": "X", "-.--": "Y", "--..": "Z",
    "-----": "0", ".----": "1", "..---": "2", "...--": "3", "....-": "4", ".....": "5",
    "-....": "6", "--...": "7", "---..": "8", "----.": "9",
    ".-.-.-": ".", "--..--": ",", "..--..": "?", "-..-.": "/", "-...-": "=", "-....-": "-",
    "-.--.": "(", "-.--.-": ")", ".-.-.": "+", "---...": ":", ".----.": "'", ".-..-.": '"',
    ".--.-.": "@", ".-...": "&", "-.-.--": "!", "...-.-": "<SK>",
}
UNKNOWN = "*"

MAX_RATE = 8000          # audio is decimated to about this rate or lower
BLOCK_SECONDS = 0.005    # envelope resolution
TONE_LOW, TONE_HIGH, TONE_STEP = 300, 1500, 25
DEFAULT_TONE = 700
MIN_PEAK = 0.002         # about -54 dBFS: weaker than this is treated as silence
MIN_RATIO = 4.0          # peak / noise floor needed to accept a signal
MAX_OFFLINE_SECONDS = 300


# ---- helpers ------------------------------------------------------------------------
def decimate(samples, factor: int) -> list[float]:
    """Average groups of ``factor`` samples (a crude low-pass plus rate reduction)."""
    if factor <= 1:
        return list(samples)
    groups = zip(*[iter(samples)] * factor)
    return [sum(group) / factor for group in groups]


def goertzel_power(block, coeff: float) -> float:
    s1 = s2 = 0.0
    for x in block:
        s1, s2 = x + coeff * s1 - s2, s1
    return s1 * s1 + s2 * s2 - coeff * s1 * s2


def pick_channel(data, channels: int, channel: str = "mix") -> list[int]:
    """Mono signal from interleaved samples. channel: 'mix', 'left' or 'right'."""
    if channels <= 1:
        return list(data)
    left, right = data[0::channels], data[1::channels]
    if channel == "left":
        return list(left)
    if channel == "right":
        return list(right)
    return [(a + b) >> 1 for a, b in zip(left, right)]


# ---- tone finder ----------------------------------------------------------------------
class ToneFinder:
    """Finds the strongest steady tone between 300 and 1500 Hz."""

    def __init__(self, rate: float, decay: float = 0.97):
        self.rate = rate
        self.freqs = list(range(TONE_LOW, TONE_HIGH + 1, TONE_STEP))
        self.coeffs = [2 * math.cos(2 * math.pi * f / rate) for f in self.freqs]
        self.window = int(rate * 0.04)
        self.hop = self.window * 4  # looking at a quarter of the audio is enough
        self.decay = decay
        self.energy = [0.0] * len(self.freqs)
        self.buf: list[float] = []
        self.pos = 0
        self.windows = 0

    def add(self, samples) -> "ToneFinder":
        self.buf.extend(samples)
        while len(self.buf) - self.pos >= self.hop:
            block = self.buf[self.pos:self.pos + self.window]
            self.pos += self.hop
            self.windows += 1
            self.energy = [e * self.decay + goertzel_power(block, c)
                           for e, c in zip(self.energy, self.coeffs)]
        if self.pos:
            del self.buf[:self.pos]
            self.pos = 0
        return self

    def best(self) -> float | None:
        """Frequency of the strongest tone, or None if nothing stands out."""
        if not self.windows:
            return None
        ranked = sorted(self.energy)
        median = ranked[len(ranked) // 2]
        top = max(range(len(self.energy)), key=self.energy.__getitem__)
        if self.energy[top] < 3.0 * max(median, 1e-9):
            return None
        return float(self.freqs[top])

    def energy_at(self, tone: float) -> float:
        index = min(range(len(self.freqs)), key=lambda i: abs(self.freqs[i] - tone))
        return self.energy[index]


# ---- envelope and key detector -------------------------------------------------------------
class Envelope:
    """Magnitude of the CW tone in consecutive 5 ms blocks (Goertzel)."""

    def __init__(self, rate: float, tone: float):
        self.rate = rate
        self.block = max(8, round(rate * BLOCK_SECONDS))
        self.block_seconds = self.block / rate
        self.carry: list[float] = []
        self.set_tone(tone)

    def set_tone(self, tone: float) -> None:
        self.tone = tone
        self.coeff = 2 * math.cos(2 * math.pi * tone / self.rate)

    def feed(self, samples) -> list[float]:
        data = self.carry + list(samples) if self.carry else samples
        n, coeff = self.block, self.coeff
        full = (len(data) // n) * n
        out = []
        for i in range(0, full, n):
            s1 = s2 = 0.0
            for x in data[i:i + n]:
                s1, s2 = x + coeff * s1 - s2, s1
            power = s1 * s1 + s2 * s2 - coeff * s1 * s2
            out.append(math.sqrt(power) / n / 32768 if power > 0 else 0.0)
        self.carry = list(data[full:])
        return out


class KeyDetector:
    """Turns envelope values into key down / key up with adaptive levels.

    Two peak trackers follow the signal: a slow one (the strongest signal heard lately)
    and a fast one (the last second or so). The threshold uses the fast one, so it follows
    QSB fading, but never drops below a share of the slow one and never below a few noise
    deviations over the noise floor, so pauses do not turn the noise into characters.
    """

    FAST_DECAY = 0.985       # per 5 ms block: time constant about 0.33 s
    SLOW_DECAY = 0.9995      # about 10 s
    MIN_SHARE = 0.12         # the fast peak is never below this share of the slow span
    IDLE_BLOCKS = 300        # after this long without a signal ...
    IDLE_SIGMAS = 6.0        # ... the noise margin is wider (no stray characters in pauses)
    NOISE_SIGMAS = 2.5       # threshold at least this many noise deviations over the floor

    def __init__(self):
        self.floor: float | None = None
        self.peak = 0.0          # slow peak
        self.fast = 0.0
        self.dev = 0.0           # mean absolute deviation of the noise
        self.on = False
        self.idle = 0            # blocks since the key was last down

    def prime(self, floor: float, peak: float) -> None:
        self.floor, self.peak, self.fast = floor, peak, peak
        self.dev = 0.25 * floor

    @property
    def valid(self) -> bool:
        return self.floor is not None and self.peak > MIN_PEAK \
            and self.peak > MIN_RATIO * max(self.floor, 1e-9)

    def _local_peak(self) -> float:
        return max(self.fast, self.floor + self.MIN_SHARE * (self.peak - self.floor))

    def update(self, m: float) -> bool:
        if self.floor is None:
            self.floor, self.peak, self.fast = m, m, m
            self.dev = 0.25 * m
        if m > self.peak:
            self.peak += (m - self.peak) * 0.3
        else:
            self.peak = self.floor + (self.peak - self.floor) * self.SLOW_DECAY
        if m > self.fast:
            self.fast += (m - self.fast) * 0.3
        else:
            self.fast = self.floor + (self.fast - self.floor) * self.FAST_DECAY
        if not self.on:  # the noise floor is the average level while the key is up
            self.dev += (min(abs(m - self.floor), 6 * self.dev + 1e-9) - self.dev) * 0.01
            self.floor += (m - self.floor) * 0.01
        if not self.valid:
            self.on = False
            return False
        span = self._local_peak() - self.floor
        sigmas = self.IDLE_SIGMAS if self.idle > self.IDLE_BLOCKS else self.NOISE_SIGMAS
        noise = sigmas * self.dev
        high = max(0.50 * span, noise)
        low = max(0.30 * span, 0.7 * noise)
        self.on = m > self.floor + (low if self.on else high)
        # only a clear signal ends the idle period, not noise that happens to cross the threshold
        strong = m > self.floor + max(0.5 * span, self.IDLE_SIGMAS * self.dev)
        self.idle = 0 if strong else self.idle + 1
        return self.on

    def level(self, m: float) -> float:
        """0..1 for a level meter."""
        if not self.valid:
            return 0.0
        return max(0.0, min(1.0, (m - self.floor) / max(self._local_peak() - self.floor, 1e-9)))


# ---- Morse timing --------------------------------------------------------------------------
class MorseDecoder:
    """On/off per block -> characters, with an adaptive dot length."""

    DEBOUNCE = 2         # a change must last this many blocks to count
    CHAR_GAP = 2.0       # off longer than this many dots ends a character
    WORD_GAP = 5.0       # ... and this many dots ends a word

    def __init__(self, block_seconds: float, dot_seconds: float = 0.06):
        self.bs = block_seconds
        self.dot = dot_seconds / block_seconds       # in blocks
        self.min_dot = 1.2 / 60 / block_seconds
        self.max_dot = 1.2 / 5 / block_seconds
        self.state = False
        self.run = 0
        self.pending = 0
        self.n = 0
        self.pattern = ""
        self.last_on_end = 0
        self.char_done = True
        self.word_done = True
        self.started = False

    @property
    def wpm(self) -> float:
        return 1.2 / (self.dot * self.bs)

    def _emit_char(self, out: list) -> None:
        text = MORSE.get(self.pattern, UNKNOWN)
        out.append((self.last_on_end * self.bs, text))
        self.pattern = ""
        self.started = True

    def _finish_on(self, run: int) -> None:
        if run > 9 * self.dot:  # carrier / interference, not a signal element
            self.pattern = ""
            return
        if run < 2.0 * self.dot:
            self.pattern += "."
            self.dot = 0.7 * self.dot + 0.3 * run
        else:
            self.pattern += "-"
            self.dot = 0.7 * self.dot + 0.3 * run / 3
        self.dot = min(max(self.dot, self.min_dot), self.max_dot)
        self.char_done = self.word_done = False

    def feed(self, key_down: bool) -> list[tuple[float, str]]:
        out: list[tuple[float, str]] = []
        self.n += 1
        if key_down == self.state:
            self.run += self.pending + 1
            self.pending = 0
        else:
            self.pending += 1
            if self.pending >= self.DEBOUNCE:
                if self.state:
                    self.last_on_end = self.n - self.pending
                    self._finish_on(self.run)
                self.state, self.run, self.pending = key_down, self.pending, 0
        if not self.state:
            if self.pattern and not self.char_done and self.run >= self.CHAR_GAP * self.dot:
                self._emit_char(out)
                self.char_done = True
            if self.started and not self.word_done and self.char_done \
                    and self.run >= self.WORD_GAP * self.dot:
                out.append((self.last_on_end * self.bs, " "))
                self.word_done = True
        return out

    def flush(self) -> list[tuple[float, str]]:
        out: list[tuple[float, str]] = []
        if self.state:
            self.last_on_end = self.n - self.pending
            self._finish_on(self.run)
        if self.pattern:
            self._emit_char(out)
        self.state, self.run, self.pending = False, 0, 0
        return out


def estimate_dot(key: list[bool], block_seconds: float) -> float | None:
    """Dot length in seconds from the key-down durations of a whole recording."""
    runs, length = [], 0
    for value in key:
        if value:
            length += 1
        elif length:
            runs.append(length)
            length = 0
    if length:
        runs.append(length)
    runs = [r for r in runs if r >= MorseDecoder.DEBOUNCE]
    if len(runs) < 3:
        return None
    ranked = sorted(runs)
    quick = ranked[len(ranked) // 4]
    dots = [r for r in ranked if r < 2 * quick] or [quick]
    dot = dots[len(dots) // 2]
    dashes = [r for r in ranked if r >= 2 * dot]
    if dashes:
        ratio = dashes[len(dashes) // 2] / dot
        if not 2.0 <= ratio <= 4.5:
            dot = ranked[len(ranked) // 2] / 2  # unusual dash length: split the middle
    return dot * block_seconds


# ---- streaming decoder ---------------------------------------------------------------------
class CwDecoder:
    """Live decoder. Feed mono int16 samples; returns finished (time, text) events."""

    def __init__(self, rate: int, tone: float | None = None, wpm: float = 20.0):
        self.factor = max(1, rate // MAX_RATE)
        self.rate = rate / self.factor
        self.auto = tone is None
        self.envelope = Envelope(self.rate, tone or DEFAULT_TONE)
        self.finder = ToneFinder(self.rate) if self.auto else None
        self.detector = KeyDetector()
        self.morse = MorseDecoder(self.envelope.block_seconds, 1.2 / wpm)
        self._carry: list[int] = []
        self._since_retune = 0.0
        self.key_down = False
        self.level = 0.0

    @property
    def tone(self) -> float:
        return self.envelope.tone

    @property
    def wpm(self) -> float:
        return self.morse.wpm

    def set_tone(self, tone: float | None) -> None:
        """A fixed tone in Hz, or None for automatic tracking."""
        self.auto = tone is None
        if tone is not None:
            self.envelope.set_tone(tone)
            self.finder = None
        elif self.finder is None:
            self.finder = ToneFinder(self.rate)

    def feed(self, samples) -> list[tuple[float, str]]:
        if self.factor > 1:
            data = self._carry + list(samples)
            usable = len(data) // self.factor * self.factor
            self._carry = data[usable:]
            samples = decimate(data[:usable], self.factor)
        if self.finder is not None:
            self.finder.add(samples)
            self._since_retune += len(samples) / self.rate
            if self._since_retune >= 1.0:
                self._since_retune = 0.0
                self._retune()
        events = []
        for m in self.envelope.feed(samples):
            self.key_down = self.detector.update(m)
            self.level = self.detector.level(m)
            events += self.morse.feed(self.key_down)
        return events

    def _retune(self) -> None:
        best = self.finder.best()
        if best is None or abs(best - self.tone) < TONE_STEP * 1.5:
            return
        if self.finder.energy_at(best) > 1.5 * self.finder.energy_at(self.tone):
            self.envelope.set_tone(best)

    def flush(self) -> list[tuple[float, str]]:
        return self.morse.flush()


# ---- offline decoding --------------------------------------------------------------------------
def decode_samples(samples, rate: int, tone: float | None = None,
                   wpm: float | None = None) -> tuple[list[tuple[float, str]], dict]:
    """Decode a whole recording. Returns (events, info); info has tone, wpm, duration."""
    factor = max(1, rate // MAX_RATE)
    data = decimate(samples, factor)
    eff = rate / factor
    info = {"tone": tone, "wpm": wpm, "duration": len(data) / eff, "signal": False}
    if tone is None:
        tone = ToneFinder(eff).add(data).best()
        if tone is None:
            return [], info
    info["tone"] = tone
    envelope = Envelope(eff, tone)
    mags = envelope.feed(data)
    if len(mags) < 20:
        return [], info
    ranked = sorted(mags)
    floor, peak = ranked[int(len(ranked) * 0.30)], ranked[int(len(ranked) * 0.95)]
    detector = KeyDetector()
    detector.prime(floor, peak)
    if not detector.valid:
        return [], info
    key = [detector.update(m) for m in mags]
    dot = 1.2 / wpm if wpm else estimate_dot(key, envelope.block_seconds) or 0.06
    decoder = MorseDecoder(envelope.block_seconds, dot)
    events: list[tuple[float, str]] = []
    for value in key:
        events += decoder.feed(value)
    events += decoder.flush()
    info.update(signal=True, wpm=decoder.wpm if not wpm else wpm)
    return events, info


def _lame_decode(lame: str, source: Path, target: Path) -> None:
    done = subprocess.run(
        [lame, "--quiet", "--decode", str(source), str(target)], stdin=subprocess.DEVNULL,
        stdout=subprocess.PIPE, stderr=subprocess.STDOUT, timeout=300, creationflags=NO_WINDOW)
    if done.returncode or not target.is_file():
        raise RuntimeError("lame could not decode the file: "
                           + done.stdout.decode(errors="replace").strip()[-200:])


def decode_file(path, channel: str = "mix", tone: float | None = None,
                wpm: float | None = None, lame: str | None = None,
                cancel=lambda: False) -> tuple[list[tuple[float, str]], dict]:
    """Decode a .wav or .mp3 file (mp3 needs the lame encoder to convert it)."""
    path = Path(path)
    with tempfile.TemporaryDirectory(prefix="qsorder-cw-") as temp:
        wav_path = path
        if path.suffix.lower() != ".wav":
            if not lame:
                raise RuntimeError("The lame encoder is needed to read mp3 files")
            wav_path = Path(temp) / "audio.wav"
            _lame_decode(lame, path, wav_path)
        with wave.open(str(wav_path)) as wav:
            channels, rate, width = wav.getnchannels(), wav.getframerate(), wav.getsampwidth()
            if width != 2:
                raise RuntimeError("Only 16-bit audio files are supported")
            seconds = wav.getnframes() / rate
            if seconds <= MAX_OFFLINE_SECONDS:
                data = array.array("h")
                data.frombytes(wav.readframes(wav.getnframes()))
                if sys.byteorder == "big":
                    data.byteswap()
                return decode_samples(pick_channel(data, channels, channel), rate, tone, wpm)
            return _decode_long(wav, channels, rate, channel, tone, wpm, cancel)


def _decode_long(wav, channels, rate, channel, tone, wpm, cancel):
    """Long recordings are decoded like live audio, in small pieces (little memory)."""
    decoder = CwDecoder(rate, tone, wpm or 20.0)
    events: list[tuple[float, str]] = []
    chunk = rate * 5
    while not cancel():
        raw = wav.readframes(chunk)
        if not raw:
            break
        data = array.array("h")
        data.frombytes(raw)
        if sys.byteorder == "big":
            data.byteswap()
        events += decoder.feed(pick_channel(data, channels, channel))  # times run from the start
    events += decoder.flush()
    info = {"tone": decoder.tone, "wpm": decoder.wpm, "duration": wav.getnframes() / rate,
            "signal": bool(events)}
    return events, info


def text_of(events) -> str:
    return "".join(text for _, text in events)


def find_lame(explicit: str | None = None) -> str | None:
    try:
        import qsorder
        return qsorder.find_lame(explicit or None)
    except Exception:
        return None
