"""Easing curves + keyframe sampling (pure functions)."""

from __future__ import annotations

import math
from typing import Any

from demodsl.models.timeline import Keyframe, PropertyTrack, TimeRemap


def _ease(t: float, kind: str) -> float:
    """Apply an easing curve, ``t`` ∈ [0,1] → [0,1] (or slight overshoot)."""
    t = max(0.0, min(1.0, t))
    if kind == "linear":
        return t
    if kind == "hold":
        return 0.0
    if kind == "ease":
        # CSS "ease" approximation
        return 0.25 + 0.75 * (1 - (1 - t) ** 3) if t > 0.25 else 4 * t * t * t
    if kind == "ease-in":
        return t * t * t
    if kind == "ease-out":
        return 1 - (1 - t) ** 3
    if kind == "ease-in-out":
        return 4 * t * t * t if t < 0.5 else 1 - ((-2 * t + 2) ** 3) / 2
    if kind == "spring":
        # Snappy spring with light overshoot (no real physics).
        if t == 0.0 or t == 1.0:
            return t
        c = 2 * math.pi / 0.6
        return 2 ** (-10 * t) * math.sin((t * 10 - 0.75) * c) + 1
    if kind == "bounce":
        # Classic four-arc bounce (lands hard, then two smaller rebounds).
        n, d = 7.5625, 2.75
        if t < 1 / d:
            return n * t * t
        if t < 2 / d:
            t -= 1.5 / d
            return n * t * t + 0.75
        if t < 2.5 / d:
            t -= 2.25 / d
            return n * t * t + 0.9375
        t -= 2.625 / d
        return n * t * t + 0.984375
    if kind == "gravity":
        # Free fall: constant acceleration, no rebound.
        return t * t
    if kind == "elastic":
        if t == 0.0 or t == 1.0:
            return t
        c = 2 * math.pi / 3
        return 2 ** (-10 * t) * math.sin((10 * t - 0.75) * c) + 1
    return t


def _interp_scalar(a: float, b: float, t: float) -> float:
    return a + (b - a) * t


def _interp_value(a: Any, b: Any, t: float) -> Any:
    if isinstance(a, list) and isinstance(b, list):
        return [_interp_scalar(x, y, t) for x, y in zip(a, b)]
    return _interp_scalar(float(a), float(b), t)


def _apply_time_remap(remap: TimeRemap, t_out: float) -> float:
    """Piecewise-linear remap of layer-local output time → internal time.
    Values outside the first/last keyframe are clamped (freeze frames)."""
    kfs = remap.keyframes
    if t_out <= kfs[0][0]:
        return float(kfs[0][1])
    if t_out >= kfs[-1][0]:
        return float(kfs[-1][1])
    for i in range(len(kfs) - 1):
        a_out, a_in = kfs[i]
        b_out, b_in = kfs[i + 1]
        if a_out <= t_out <= b_out:
            span = b_out - a_out
            if span <= 0:
                return float(b_in)
            r = (t_out - a_out) / span
            return float(a_in) + (float(b_in) - float(a_in)) * r
    return float(kfs[-1][1])


def _follow_through_offset(track: PropertyTrack, time: float) -> Any:
    """Damped oscillation added after the most recent keyframe arrival.

    Scaled by the size of the move that just landed, so a big travel rebounds
    more than a small one, and a track that never moves never wobbles.
    """
    ft = track.follow_through
    kfs = track.keyframes
    if ft is None or len(kfs) < 2:
        return None
    landed = None
    for i in range(1, len(kfs)):
        if kfs[i].t <= time:
            landed = i
        else:
            break
    if landed is None:
        return None
    dt = time - kfs[landed].t
    envelope = ft.amplitude * math.exp(-ft.decay * dt) * math.sin(math.tau * ft.frequency * dt)
    if abs(envelope) < 1e-6:
        return None
    prev, cur = kfs[landed - 1].v, kfs[landed].v
    if isinstance(cur, list) and isinstance(prev, list):
        return [(float(c) - float(p)) * envelope for p, c in zip(prev, cur)]
    return (float(cur) - float(prev)) * envelope


def _loop_time(track: PropertyTrack, time: float) -> tuple[float, Any]:
    """Fold ``time`` back into the keyframe range, plus an ``offset`` bonus.

    Returns ``(remapped_time, value_offset)``; the offset is non-zero only for
    ``mode: offset``, where each completed cycle adds the track's full travel.
    """
    lp = track.loop
    kfs = track.keyframes
    if lp is None or len(kfs) < 2:
        return time, None
    t0, t1 = kfs[0].t, kfs[-1].t
    span = t1 - t0
    if span <= 0:
        return time, None
    if time > t1 and lp.after:
        cycles = int((time - t0) // span)
    elif time < t0 and lp.before:
        cycles = -int((t0 - time) // span) - 1
    else:
        return time, None
    if lp.cycles and abs(cycles) > lp.cycles:
        cycles = lp.cycles if cycles > 0 else -lp.cycles
        held = _scaled_travel(track, cycles) if lp.mode == "offset" else None
        return (t1 if cycles > 0 else t0), held
    local = (time - t0) % span
    if lp.mode == "pingpong" and cycles % 2 != 0:
        local = span - local
    offset = _scaled_travel(track, cycles) if lp.mode == "offset" else None
    return t0 + local, offset


def _scaled_travel(track: PropertyTrack, cycles: int) -> Any:
    first, last = track.keyframes[0].v, track.keyframes[-1].v
    if isinstance(first, list) and isinstance(last, list):
        return [(float(b) - float(a)) * cycles for a, b in zip(first, last)]
    return (float(last) - float(first)) * cycles


def _catmull_rom(p0: Any, p1: Any, p2: Any, p3: Any, u: float) -> list[float]:
    """Smooth spline through p1→p2, shaped by the neighbouring keyframes."""
    out: list[float] = []
    for i in range(len(p1)):
        a, b = float(p0[i]), float(p1[i])
        c, d = float(p2[i]), float(p3[i])
        out.append(
            0.5
            * (
                (2 * b)
                + (-a + c) * u
                + (2 * a - 5 * b + 4 * c - d) * u * u
                + (-a + 3 * b - 3 * c + d) * u * u * u
            )
        )
    return out


def _add_values(value: Any, offset: Any) -> Any:
    if offset is None:
        return value
    if isinstance(value, list) and isinstance(offset, list):
        return [v + o for v, o in zip(value, offset)]
    if isinstance(value, list) or isinstance(offset, list):
        return value
    return value + offset


def sample_track(track: PropertyTrack, time: float) -> Any:
    """Sample a keyframed track at ``time`` (seconds, layer-local)."""
    looped_time, loop_offset = _loop_time(track, time)
    value = _add_values(_sample_track_raw(track, looped_time), loop_offset)
    return _add_values(value, _follow_through_offset(track, looped_time))


def _sample_track_raw(track: PropertyTrack, time: float) -> Any:
    kfs = track.keyframes
    if time <= kfs[0].t:
        return kfs[0].v
    if time >= kfs[-1].t:
        return kfs[-1].v
    for i in range(len(kfs) - 1):
        a, b = kfs[i], kfs[i + 1]
        if a.t <= time <= b.t:
            span = b.t - a.t
            if span <= 0:
                return b.v
            raw = (time - a.t) / span
            eased = _ease(raw, a.ease)
            if (
                track.spatial == "smooth"
                and isinstance(a.v, list)
                and isinstance(b.v, list)
                and len(a.v) == len(b.v)
            ):
                prev = kfs[i - 1].v if i > 0 else a.v
                nxt = kfs[i + 2].v if i + 2 < len(kfs) else b.v
                if isinstance(prev, list) and isinstance(nxt, list):
                    return _catmull_rom(prev, a.v, b.v, nxt, eased)
            return _interp_value(a.v, b.v, eased)
    return kfs[-1].v


def _sample_kfs(kfs: list[Keyframe] | None, time: float, default: float) -> float:
    """Sample a bare list of keyframes (no PropertyTrack wrapper)."""
    if not kfs:
        return default
    if time <= kfs[0].t:
        return float(kfs[0].v)
    if time >= kfs[-1].t:
        return float(kfs[-1].v)
    for i in range(len(kfs) - 1):
        a, b = kfs[i], kfs[i + 1]
        if a.t <= time <= b.t:
            span = b.t - a.t
            if span <= 0:
                return float(b.v)
            raw = (time - a.t) / span
            return float(_interp_value(a.v, b.v, _ease(raw, a.ease)))
    return float(kfs[-1].v)
