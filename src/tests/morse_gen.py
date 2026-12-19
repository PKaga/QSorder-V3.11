"""Synthetic CW audio for tests."""
import math
import random

from cwdecoder import MORSE

CODE = {v: k for k, v in MORSE.items()}


def keying(text: str, wpm: float):
    """List of (key_down, dots) for a text, PARIS timing."""
    out = []
    for word_index, word in enumerate(text.split(" ")):
        if word_index:
            out.append((False, 7))
        for char_index, char in enumerate(word):
            if char_index:
                out.append((False, 3))
            for i, mark in enumerate(CODE[char]):
                if i:
                    out.append((False, 1))
                out.append((True, 1 if mark == "." else 3))
    return out


def synth(segments, rate=11025, tone=700.0, amp=0.3, noise=0.0, lead=0.5, tail=1.0, seed=1,
          phase_start=0.0):
    """segments: list of (text, wpm). Returns int16 samples (list)."""
    rnd = random.Random(seed)
    out = []
    phase = phase_start
    step = 2 * math.pi * tone / rate
    ramp = int(0.004 * rate)

    def add(seconds, on):
        nonlocal phase
        n = int(round(seconds * rate))
        for i in range(n):
            env = 0.0
            if on:
                env = 1.0
                if i < ramp:
                    env = 0.5 - 0.5 * math.cos(math.pi * i / ramp)
                elif n - i <= ramp:
                    env = 0.5 - 0.5 * math.cos(math.pi * (n - i) / ramp)
            value = amp * env * math.sin(phase) + (rnd.gauss(0, noise) if noise else 0.0)
            phase += step
            out.append(max(-32768, min(32767, int(value * 32767))))

    add(lead, False)
    for index, (text, wpm) in enumerate(segments):
        dot = 1.2 / wpm
        if index:  # a word gap at the speed of the previous segment (the operator changes speed)
            add(1.2 / segments[index - 1][1] * 7, False)
        for down, dots in keying(text, wpm):
            add(dots * dot, down)
    add(tail, False)
    return out
