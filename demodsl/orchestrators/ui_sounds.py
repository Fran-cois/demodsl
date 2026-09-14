"""Synthesized, royalty-free mouse-click and keystroke sounds used as a subtle
default UI sound bed under click/type steps. Self-contained (no plugin
dependency) so the core narration pipeline can always mix them in.
"""

from __future__ import annotations

import numpy as np

_SR = 44100


def _sine(freq: float, dur: float, amp: float, sr: int = _SR) -> np.ndarray:
    t = np.linspace(0, dur, int(sr * dur), endpoint=False)
    return amp * np.sin(2 * np.pi * freq * t)


def _noise(dur: float, amp: float, sr: int = _SR) -> np.ndarray:
    return amp * np.random.uniform(-1, 1, int(sr * dur))


def _attack_decay(samples: np.ndarray, attack: float, decay: float, sr: int = _SR) -> np.ndarray:
    envelope = np.ones(len(samples))
    attack_n = max(1, int(attack * sr))
    decay_n = max(1, min(len(samples), int(decay * sr)))
    envelope[:attack_n] = np.linspace(0, 1, attack_n)
    envelope[-decay_n:] = np.linspace(1, 0, decay_n)
    return samples * envelope


def _to_segment(samples: np.ndarray, sr: int = _SR):
    from pydub import AudioSegment

    pcm16 = (np.clip(samples, -1, 1) * 32767).astype(np.int16)
    return AudioSegment(pcm16.tobytes(), frame_rate=sr, sample_width=2, channels=1)


def click_sound():
    """A short mouse-click tap (~30ms)."""
    samples = _attack_decay(_sine(3000, 0.03, 0.25) + _noise(0.03, 0.06), attack=0.001, decay=0.02)
    return _to_segment(samples)


def keystroke_sound():
    """A short single key-press tick (~25ms)."""
    samples = _attack_decay(
        _sine(4200, 0.025, 0.12) + _noise(0.025, 0.08), attack=0.001, decay=0.0175
    )
    return _to_segment(samples)
