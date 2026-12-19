"""CW decoder tests with synthetic audio (no sound card, no Qt)."""
import array
import random
import shutil
import subprocess
import sys
import wave
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tests"))

import cwdecoder as cw  # noqa: E402
from morse_gen import synth  # noqa: E402

MESSAGE = "CQ TEST DE K3IT K3IT K"
HAS_LAME = shutil.which("lame") is not None


def text(events):
    return cw.text_of(events).strip()


def distance(a, b):
    previous = list(range(len(b) + 1))
    for i, x in enumerate(a, 1):
        row = [i]
        for j, y in enumerate(b, 1):
            row.append(min(previous[j] + 1, row[-1] + 1, previous[j - 1] + (x != y)))
        previous = row
    return previous[-1]


@pytest.mark.parametrize("wpm", [10, 15, 20, 28, 35])
@pytest.mark.parametrize("tone", [550, 700, 905])
def test_clean_signal_exact(wpm, tone):
    events, info = cw.decode_samples(synth([(MESSAGE, wpm)], tone=tone), 11025)
    assert text(events) == MESSAGE
    assert abs(info["tone"] - tone) <= 25
    assert abs(info["wpm"] - wpm) <= max(2.0, wpm * 0.12)


def test_punctuation_and_numbers():
    message = "UT0UM/P 599 0042 ? 73 AR"
    events, _ = cw.decode_samples(synth([(message.replace("AR", "="), 22)]), 11025)
    assert text(events) == message.replace("AR", "=")


def test_moderate_noise_exact_and_heavy_noise_mostly_right():
    events, _ = cw.decode_samples(synth([(MESSAGE, 20)], noise=0.04, seed=3), 11025)
    assert text(events) == MESSAGE
    events, _ = cw.decode_samples(synth([(MESSAGE, 20)], noise=0.12, seed=4), 11025)
    assert distance(text(events), MESSAGE) <= 4


def test_speed_change_inside_one_recording():
    events, _ = cw.decode_samples(synth([("CQ DE K3IT", 14), ("599 TU 73", 26)]), 11025)
    assert text(events) == "CQ DE K3IT 599 TU 73"


def test_noise_only_and_silence_give_nothing():
    rnd = random.Random(5)
    noise = [int(rnd.gauss(0, 3000)) for _ in range(11025 * 6)]
    assert text(cw.decode_samples(noise, 11025)[0]) == ""
    assert cw.decode_samples([0] * 11025 * 3, 11025)[0] == []
    assert cw.decode_samples([], 11025)[0] == []


def test_event_times_follow_the_audio():
    samples = synth([("EE", 20)], lead=1.0, tail=0.5)
    events, info = cw.decode_samples(samples, 11025)
    chars = [(t, s) for t, s in events if s != " "]
    assert [s for _, s in chars] == ["E", "E"]
    # first E: key down from 1.00 s to 1.06 s; second E two dots + 2 gaps later
    assert 1.0 <= chars[0][0] <= 1.15 and chars[1][0] > chars[0][0] + 0.15
    assert all(a[0] <= b[0] for a, b in zip(events, events[1:]))
    assert abs(info["duration"] - len(samples) / 11025) < 0.01


@pytest.mark.parametrize("rate", [8000, 11025, 22050, 44100, 48000])
def test_other_sample_rates(rate):
    events, _ = cw.decode_samples(synth([(MESSAGE, 20)], rate=rate), rate)
    assert text(events) == MESSAGE


def test_fixed_tone_and_fixed_speed():
    samples = synth([(MESSAGE, 18)], tone=800)
    assert text(cw.decode_samples(samples, 11025, tone=800, wpm=18)[0]) == MESSAGE


def test_streaming_decoder_in_odd_chunks():
    one = synth([(MESSAGE, 20)], lead=0.3, tail=0.8)
    samples = one * 3  # the tone and speed are found while it plays
    decoder = cw.CwDecoder(11025)
    rnd = random.Random(7)
    events, i = [], 0
    while i < len(samples):
        n = rnd.choice([100, 513, 1024, 2047, 3000])
        events += decoder.feed(samples[i:i + n])
        i += n
    events += decoder.flush()
    result = text(events)
    assert result.endswith(MESSAGE), result
    assert abs(decoder.tone - 700) <= 25 and abs(decoder.wpm - 20) <= 3
    assert 0.0 <= decoder.level <= 1.0


def test_streaming_with_fixed_tone_and_retune():
    decoder = cw.CwDecoder(11025, tone=700)
    events = decoder.feed(synth([(MESSAGE, 20)], tone=700))
    assert text(events + decoder.flush()).endswith("K")
    decoder.set_tone(None)
    assert decoder.auto and decoder.finder is not None
    decoder.set_tone(900)
    assert decoder.tone == 900 and decoder.finder is None


def _write_wav(path, samples, rate=11025, channels=1, other=None):
    data = array.array("h")
    if channels == 1:
        data.extend(samples)
    else:
        for a, b in zip(samples, other or [0] * len(samples)):
            data.extend((a, b))
    with wave.open(str(path), "wb") as wav:
        wav.setnchannels(channels)
        wav.setsampwidth(2)
        wav.setframerate(11025)
        wav.writeframes(data.tobytes())


def test_channel_selection(tmp_path):
    samples = synth([(MESSAGE, 20)])
    path = tmp_path / "stereo.wav"
    _write_wav(path, [0] * len(samples), channels=2, other=samples)  # only the right channel
    assert text(cw.decode_file(path, "right")[0]) == MESSAGE
    assert text(cw.decode_file(path, "mix")[0]) == MESSAGE
    assert text(cw.decode_file(path, "left")[0]) == ""


@pytest.mark.skipif(not HAS_LAME, reason="lame not installed")
def test_mp3_file_through_lame(tmp_path):
    wav_path, mp3_path = tmp_path / "x.wav", tmp_path / "x.mp3"
    _write_wav(wav_path, synth([(MESSAGE, 20)], noise=0.02))
    subprocess.run(["lame", "--quiet", "-h", str(wav_path), str(mp3_path)], check=True)
    events, info = cw.decode_file(mp3_path, lame=shutil.which("lame"))
    assert text(events) == MESSAGE
    with pytest.raises(RuntimeError, match="lame"):
        cw.decode_file(mp3_path, lame=None)


def test_long_file_uses_streaming_path(tmp_path, monkeypatch):
    monkeypatch.setattr(cw, "MAX_OFFLINE_SECONDS", 5)
    path = tmp_path / "long.wav"
    _write_wav(path, synth([(MESSAGE, 20)], lead=0.3, tail=0.5) * 4)
    events, info = cw.decode_file(path)
    assert text(events).endswith(MESSAGE) and info["signal"]


def test_unreadable_files(tmp_path):
    bad = tmp_path / "bad.wav"
    bad.write_bytes(b"not a wav")
    with pytest.raises((wave.Error, EOFError, RuntimeError)):
        cw.decode_file(bad)


# ---- QSB (fading) ----------------------------------------------------------------------------
def _fade(samples, period, depth, rate=11025):
    import math
    return [int(v * (1 - depth * 0.5 * (1 + math.sin(2 * math.pi * i / rate / period))))
            for i, v in enumerate(samples)]


def _errors(a, b):
    prev = list(range(len(b) + 1))
    for i, x in enumerate(a, 1):
        row = [i]
        for j, y in enumerate(b, 1):
            row.append(min(prev[j] + 1, row[-1] + 1, prev[j - 1] + (x != y)))
        prev = row
    return prev[-1]


@pytest.mark.parametrize("period,depth", [(12, 0.6), (6, 0.6), (3, 0.6), (6, 0.8)])
def test_moderate_fading_offline(period, depth):
    audio = _fade(synth([(MESSAGE + " " + MESSAGE, 20)], noise=0.02), period, depth)
    events, _ = cw.decode_samples(audio, 11025)
    assert _errors(text(events), MESSAGE + " " + MESSAGE) <= 3


@pytest.mark.parametrize("period,depth", [(6, 0.6), (3, 0.6)])
def test_moderate_fading_streaming(period, depth):
    audio = _fade(synth([(MESSAGE + " " + MESSAGE, 20)], noise=0.02), period, depth)
    decoder, events = cw.CwDecoder(11025), []
    for i in range(0, len(audio), 700):
        events += decoder.feed(audio[i:i + 700])
    events += decoder.flush()
    assert _errors(text(events), MESSAGE + " " + MESSAGE) <= 3


def test_noise_pause_after_signal_stays_silent():
    rnd = random.Random(9)
    quiet = [int(rnd.gauss(0, 0.08) * 32767) for _ in range(11025 * 15)]
    audio = synth([("CQ TEST", 20)], noise=0.08, tail=0) + quiet \
        + synth([("CQ TEST", 20)], noise=0.08, lead=0)
    decoder, events = cw.CwDecoder(11025), []
    for i in range(0, len(audio), 1000):
        events += decoder.feed(audio[i:i + 1000])
    events += decoder.flush()
    assert text(events) == "CQ TEST CQ TEST"
