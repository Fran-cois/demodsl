"""Beat detection — turn a music track into a beat grid usable from YAML.

Pure numpy + the ffmpeg binary DemoDSL already depends on: a spectral-flux
onset envelope, an autocorrelation tempo estimate and a phase-locked grid.
No librosa, no extra wheel to install.

The grid (not the raw onsets) is what layers snap to: music is regular, and a
regular grid is what makes overlays feel *on the beat* rather than merely
*on a transient*.
"""

from __future__ import annotations

import logging
import math
import shutil
import subprocess
import wave
from pathlib import Path

import numpy as np

logger = logging.getLogger(__name__)

__all__ = ["detect_beats", "beat_grid", "onset_envelope", "estimate_tempo"]

_SAMPLE_RATE = 22050
_HOP = 512
_N_FFT = 1024

#: (path, mtime, sample_rate) -> decoded mono samples. Analysis is pure, so a
#: config that snaps 30 layers to the beat still decodes the track once.
_DECODE_CACHE: dict[tuple[str, float, int], np.ndarray] = {}
_GRID_CACHE: dict[tuple[str, float, float, int, float], list[float]] = {}


def _decode_mono(path: Path, sample_rate: int = _SAMPLE_RATE) -> np.ndarray:
    """Decode any audio file to mono float32 in [-1, 1]."""
    key = (str(path), path.stat().st_mtime, sample_rate)
    cached = _DECODE_CACHE.get(key)
    if cached is not None:
        return cached
    if path.suffix.lower() == ".wav":
        samples = _decode_wav(path, sample_rate)
    else:
        samples = _decode_ffmpeg(path, sample_rate)
    _DECODE_CACHE[key] = samples
    return samples


def _decode_wav(path: Path, sample_rate: int) -> np.ndarray:
    """Fast path for PCM WAV — avoids spawning ffmpeg."""
    with wave.open(str(path), "rb") as wf:
        if wf.getsampwidth() != 2:
            return _decode_ffmpeg(path, sample_rate)
        raw = wf.readframes(wf.getnframes())
        data = np.frombuffer(raw, dtype="<i2").astype(np.float32) / 32768.0
        if wf.getnchannels() > 1:
            data = data.reshape(-1, wf.getnchannels()).mean(axis=1)
        src_rate = wf.getframerate()
    if src_rate != sample_rate and data.size:
        n = int(round(data.size * sample_rate / src_rate))
        data = np.interp(np.linspace(0.0, data.size - 1, n), np.arange(data.size), data).astype(
            np.float32
        )
    return data


def _decode_ffmpeg(path: Path, sample_rate: int) -> np.ndarray:
    ffmpeg = shutil.which("ffmpeg") or "ffmpeg"
    proc = subprocess.run(
        [
            ffmpeg,
            "-v",
            "error",
            "-i",
            str(path),
            "-ac",
            "1",
            "-ar",
            str(sample_rate),
            "-f",
            "f32le",
            "-",
        ],
        capture_output=True,
        check=False,
    )
    if proc.returncode != 0 or not proc.stdout:
        raise ValueError(
            f"Could not decode audio for beat detection: {path} "
            f"({proc.stderr.decode(errors='replace').strip()[:200]})"
        )
    return np.frombuffer(proc.stdout, dtype=np.float32)


def onset_envelope(
    samples: np.ndarray,
    sample_rate: int = _SAMPLE_RATE,
) -> tuple[np.ndarray, float]:
    """Spectral-flux onset strength. Returns ``(envelope, frames_per_second)``."""
    fps = sample_rate / _HOP
    if samples.size < _N_FFT * 2:
        return np.zeros(0, dtype=np.float32), fps
    n_frames = 1 + (samples.size - _N_FFT) // _HOP
    window = np.hanning(_N_FFT).astype(np.float32)
    idx = np.arange(_N_FFT)[None, :] + _HOP * np.arange(n_frames)[:, None]
    mag = np.abs(np.fft.rfft(samples[idx] * window, axis=1))
    # Log compression keeps quiet percussive hits competitive with loud pads.
    mag = np.log1p(mag * 10.0)
    flux = np.maximum(0.0, np.diff(mag, axis=0)).sum(axis=1)
    if flux.size and flux.max() > 0:
        flux = flux / flux.max()
    return flux.astype(np.float32), fps


def estimate_tempo(
    envelope: np.ndarray,
    fps: float,
    bpm_range: tuple[float, float] = (60.0, 190.0),
) -> float:
    """Dominant tempo (BPM) from the autocorrelation of the onset envelope."""
    if envelope.size < 16:
        return 120.0
    env = envelope - envelope.mean()
    corr = np.correlate(env, env, mode="full")[env.size - 1 :]
    lo = max(1, int(round(fps * 60.0 / bpm_range[1])))
    hi = min(corr.size - 1, int(round(fps * 60.0 / bpm_range[0])))
    if hi <= lo:
        return 120.0
    lag = lo + int(np.argmax(corr[lo : hi + 1]))
    # The lag grid is only ~23 ms wide, which is a >1 BPM quantisation error at
    # typical tempos — interpolate the peak parabolically to recover precision.
    if lo < lag < corr.size - 1:
        left, peak, right = corr[lag - 1], corr[lag], corr[lag + 1]
        denom = left - 2.0 * peak + right
        if abs(denom) > 1e-9:
            lag += float(0.5 * (left - right) / denom)
    return float(60.0 * fps / max(lag, 1e-6))


def _flux_index(times: np.ndarray, fps: float, size: int) -> np.ndarray:
    """Map wall-clock times to flux indices, undoing the analysis latency.

    ``flux[i]`` compares STFT frames ``i`` and ``i+1``, and a frame's energy is
    centred half a window after its start — so a transient at time ``t`` peaks
    at ``t * fps - 1 - n_fft / (2 * hop)``. Ignoring this reads the beat grid a
    full 46 ms early, which is audible against music.
    """
    latency = 1.0 + _N_FFT / (2.0 * _HOP)
    return np.clip(np.rint(times * fps - latency).astype(int), 0, size - 1)


def _comb_score(envelope: np.ndarray, fps: float, bpm: float, phase: float) -> float:
    """How much onset energy a beat grid at ``(bpm, phase)`` lands on."""
    period = 60.0 / max(bpm, 1e-3)
    positions = np.arange(phase, envelope.size / fps, period)
    if positions.size == 0:
        return 0.0
    return float(envelope[_flux_index(positions, fps, envelope.size)].sum() / positions.size)


def _best_phase(envelope: np.ndarray, fps: float, bpm: float) -> tuple[float, float]:
    """Best ``(phase, score)`` for a given tempo — phase in seconds."""
    period = 60.0 / max(bpm, 1e-3)
    if envelope.size == 0:
        return 0.0, 0.0
    # Score against the strongest frame in a ±1 frame window: a beat rarely
    # lands exactly on a 23 ms analysis frame boundary.
    padded = np.maximum(
        np.maximum(envelope, np.roll(envelope, 1)),
        np.roll(envelope, -1),
    )
    best_score, best_phase = -1.0, 0.0
    steps = 96
    for step in range(steps):
        phase = period * step / steps
        score = _comb_score(padded, fps, bpm, phase)
        if score > best_score:
            best_score, best_phase = score, phase
    return best_phase, best_score


def _refine_tempo(envelope: np.ndarray, fps: float, coarse_bpm: float) -> tuple[float, float]:
    """Joint tempo/phase search around the autocorrelation estimate.

    The autocorrelation peak is broad and asymmetric, so on its own it lands
    within ~1 BPM — enough to drift a full beat over a 30 s clip. Scoring an
    actual beat grid against the onsets pins it down.
    """
    best = (coarse_bpm, 0.0, -1.0)
    for bpm in np.linspace(coarse_bpm * 0.94, coarse_bpm * 1.06, 61):
        phase, score = _best_phase(envelope, fps, float(bpm))
        if score > best[2]:
            best = (float(bpm), phase, score)
    return best[0], best[1]


def beat_grid(
    bpm: float,
    duration: float,
    offset: float = 0.0,
    subdivision: int = 1,
) -> list[float]:
    """Regular grid of beat times, optionally subdivided (2 = eighth notes)."""
    step = 60.0 / max(bpm, 1e-3) / max(subdivision, 1)
    count = int(math.floor(max(0.0, duration - offset) / step)) + 1
    return [offset + i * step for i in range(max(count, 1))]


def detect_beats(
    path: Path,
    *,
    bpm: float | None = None,
    offset: float | None = None,
    subdivision: int = 1,
    max_duration: float = 600.0,
) -> list[float]:
    """Beat times (seconds) for ``path``.

    ``bpm`` skips tempo estimation (and, with ``offset``, the decode entirely);
    otherwise the tempo and the downbeat phase are estimated from the audio.
    """
    if bpm is not None and offset is not None:
        return beat_grid(bpm, max_duration, offset, subdivision)
    key = (str(path), path.stat().st_mtime, bpm or 0.0, subdivision, offset or -1.0)
    cached = _GRID_CACHE.get(key)
    if cached is not None:
        return cached
    samples = _decode_mono(path)
    duration = samples.size / _SAMPLE_RATE
    envelope, fps = onset_envelope(samples)
    if bpm is None:
        tempo, detected_phase = _refine_tempo(envelope, fps, estimate_tempo(envelope, fps))
    else:
        tempo, detected_phase = bpm, _best_phase(envelope, fps, bpm)[0]
    phase = detected_phase if offset is None else offset
    grid = beat_grid(tempo, duration, phase, subdivision)
    logger.info(
        "Beat sync: %s → %.1f BPM, first beat at %.3fs, %d beats",
        path.name,
        tempo,
        phase,
        len(grid),
    )
    _GRID_CACHE[key] = grid
    return grid
