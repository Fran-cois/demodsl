"""Vector path toolkit — SVG path parsing, parametric shapes, path operators.

Everything here is pure geometry on lists of ``[x, y]`` points, so it is
shared by ``ShapeLayer`` (``shape: path`` / ``polygon`` / ``star``),
``PolylineLayer`` (Zig Zag, Wiggle Paths, dashes, trim offset) and
``MotionPath`` (position + auto-orient along a bezier).
"""

from __future__ import annotations

import math
import re

import numpy as np

Point = tuple[float, float]

__all__ = [
    "parse_svg_path",
    "polygon_points",
    "star_points",
    "apply_zigzag",
    "apply_wiggle",
    "dash_ranges",
    "intersect_ranges",
    "trim_windows",
    "cumulative_lengths",
    "find_perspective_coeffs",
    "point_at",
    "fit_points",
]


def find_perspective_coeffs(dest: list[Point], src: list[Point]) -> list[float]:
    """Solve the 8 coefficients of ``Image.transform(..., Image.PERSPECTIVE)``
    that map each ``dest`` point to the corresponding ``src`` point (PIL's
    perspective transform is expressed as the dest -> src inverse mapping).
    """
    matrix = []
    for (x, y), (sx, sy) in zip(dest, src):
        matrix.append([x, y, 1, 0, 0, 0, -sx * x, -sx * y])
        matrix.append([0, 0, 0, x, y, 1, -sy * x, -sy * y])
    a = np.array(matrix, dtype=np.float64)
    b = np.array([c for p in src for c in p], dtype=np.float64)
    return np.linalg.solve(a, b).tolist()


_TOKEN = re.compile(r"[MmLlHhVvCcSsQqTtAaZz]|-?\d*\.?\d+(?:[eE][-+]?\d+)?")

# Curve flattening resolution — 24 segments reads as smooth at 1080p.
_CURVE_STEPS = 24


def _cubic(p0: Point, p1: Point, p2: Point, p3: Point, steps: int = _CURVE_STEPS) -> list[Point]:
    out: list[Point] = []
    for i in range(1, steps + 1):
        u = i / steps
        m = 1.0 - u
        x = m**3 * p0[0] + 3 * m * m * u * p1[0] + 3 * m * u * u * p2[0] + u**3 * p3[0]
        y = m**3 * p0[1] + 3 * m * m * u * p1[1] + 3 * m * u * u * p2[1] + u**3 * p3[1]
        out.append((x, y))
    return out


def _quad(p0: Point, p1: Point, p2: Point, steps: int = _CURVE_STEPS) -> list[Point]:
    out: list[Point] = []
    for i in range(1, steps + 1):
        u = i / steps
        m = 1.0 - u
        x = m * m * p0[0] + 2 * m * u * p1[0] + u * u * p2[0]
        y = m * m * p0[1] + 2 * m * u * p1[1] + u * u * p2[1]
        out.append((x, y))
    return out


def parse_svg_path(d: str) -> list[tuple[list[Point], bool]]:
    """Flatten SVG path data into subpaths of points.

    Returns a list of ``(points, closed)``. Supported commands: ``M L H V
    C S Q T Z`` in both absolute and relative form. Elliptical arcs (``A``)
    are not supported — approximate them with cubics.
    """
    tokens = _TOKEN.findall(d or "")
    subpaths: list[tuple[list[Point], bool]] = []
    cur: list[Point] = []
    pos: Point = (0.0, 0.0)
    start: Point = (0.0, 0.0)
    last_ctrl: Point | None = None
    cmd = ""
    i = 0

    def flush(closed: bool) -> None:
        nonlocal cur
        if len(cur) >= 2:
            subpaths.append((cur, closed))
        cur = []

    def num() -> float:
        nonlocal i
        if i >= len(tokens):
            raise ValueError(f"Truncated SVG path near command '{cmd}'.")
        v = tokens[i]
        i += 1
        return float(v)

    while i < len(tokens):
        tok = tokens[i]
        if tok.isalpha():
            cmd = tok
            i += 1
        elif not cmd:
            raise ValueError("SVG path must start with a command (M/m).")
        rel = cmd.islower()
        c = cmd.upper()
        ox, oy = pos if rel else (0.0, 0.0)
        if c == "M":
            flush(False)
            pos = (num() + ox, num() + oy)
            start = pos
            cur = [pos]
            cmd = "l" if rel else "L"  # implicit lineto for extra pairs
            last_ctrl = None
        elif c == "L":
            pos = (num() + ox, num() + oy)
            cur.append(pos)
            last_ctrl = None
        elif c == "H":
            pos = (num() + ox, pos[1])
            cur.append(pos)
            last_ctrl = None
        elif c == "V":
            pos = (pos[0], num() + oy)
            cur.append(pos)
            last_ctrl = None
        elif c in ("C", "S"):
            if c == "C":
                p1 = (num() + ox, num() + oy)
            else:
                p1 = (2 * pos[0] - last_ctrl[0], 2 * pos[1] - last_ctrl[1]) if last_ctrl else pos
            p2 = (num() + ox, num() + oy)
            p3 = (num() + ox, num() + oy)
            cur.extend(_cubic(pos, p1, p2, p3))
            last_ctrl, pos = p2, p3
        elif c in ("Q", "T"):
            if c == "Q":
                p1 = (num() + ox, num() + oy)
            else:
                p1 = (2 * pos[0] - last_ctrl[0], 2 * pos[1] - last_ctrl[1]) if last_ctrl else pos
            p2 = (num() + ox, num() + oy)
            cur.extend(_quad(pos, p1, p2))
            last_ctrl, pos = p1, p2
        elif c == "Z":
            flush(True)
            pos = start
            cur = [pos]
            last_ctrl = None
        else:
            raise ValueError(
                f"Unsupported SVG path command '{cmd}' (elliptical arcs are not supported)."
            )
    flush(False)
    return subpaths


def fit_points(
    subpaths: list[tuple[list[Point], bool]],
    width: float,
    height: float,
) -> list[tuple[list[Point], bool]]:
    """Uniformly scale + centre parsed subpaths inside a ``width × height`` box."""
    xs = [p[0] for sp, _ in subpaths for p in sp]
    ys = [p[1] for sp, _ in subpaths for p in sp]
    if not xs:
        return subpaths
    min_x, max_x = min(xs), max(xs)
    min_y, max_y = min(ys), max(ys)
    span_x = max(max_x - min_x, 1e-6)
    span_y = max(max_y - min_y, 1e-6)
    k = min(width / span_x, height / span_y)
    dx = (width - span_x * k) / 2.0
    dy = (height - span_y * k) / 2.0
    return [
        ([((x - min_x) * k + dx, (y - min_y) * k + dy) for x, y in sp], closed)
        for sp, closed in subpaths
    ]


def polygon_points(
    cx: float, cy: float, rx: float, ry: float, sides: int, rotation: float = -90.0
) -> list[Point]:
    """Regular polygon inscribed in the ``rx × ry`` ellipse (flat top by default)."""
    phi = math.radians(rotation)
    return [
        (
            cx + rx * math.cos(phi + 2 * math.pi * i / sides),
            cy + ry * math.sin(phi + 2 * math.pi * i / sides),
        )
        for i in range(sides)
    ]


def star_points(
    cx: float,
    cy: float,
    rx: float,
    ry: float,
    points: int,
    inner_ratio: float,
    rotation: float = -90.0,
) -> list[Point]:
    """Star alternating between the outer radius and ``inner_ratio × radius``."""
    phi = math.radians(rotation)
    out: list[Point] = []
    for i in range(points * 2):
        k = 1.0 if i % 2 == 0 else max(1e-3, inner_ratio)
        a = phi + math.pi * i / points
        out.append((cx + rx * k * math.cos(a), cy + ry * k * math.sin(a)))
    return out


# ── Path operators ───────────────────────────────────────────────────────────


def _resample(pts: list[list[float]], closed: bool, step: float) -> list[Point]:
    """Insert points so no segment is longer than ``step`` pixels."""
    seq = list(pts) + ([pts[0]] if closed and len(pts) > 1 else [])
    out: list[Point] = [(float(seq[0][0]), float(seq[0][1]))]
    for i in range(len(seq) - 1):
        ax, ay = float(seq[i][0]), float(seq[i][1])
        bx, by = float(seq[i + 1][0]), float(seq[i + 1][1])
        seg = math.hypot(bx - ax, by - ay)
        n = max(1, int(math.ceil(seg / max(step, 1e-3))))
        for k in range(1, n + 1):
            u = k / n
            out.append((ax + (bx - ax) * u, ay + (by - ay) * u))
    return out


def _normals(pts: list[Point]) -> list[Point]:
    """Unit normal at each point (perpendicular to the local tangent)."""
    n = len(pts)
    out: list[Point] = []
    for i in range(n):
        a = pts[max(0, i - 1)]
        b = pts[min(n - 1, i + 1)]
        tx, ty = b[0] - a[0], b[1] - a[1]
        norm = math.hypot(tx, ty) or 1.0
        out.append((-ty / norm, tx / norm))
    return out


def apply_zigzag(
    pts: list[list[float]],
    closed: bool,
    amplitude: float,
    wavelength: float,
    smooth: bool,
) -> list[list[float]]:
    """Displace the path perpendicular to itself with a periodic wave."""
    if amplitude <= 0.0:
        return pts
    half = max(wavelength, 1e-3) / 2.0
    dense = _resample(pts, closed, half if not smooth else half / 6.0)
    norms = _normals(dense)
    out: list[list[float]] = []
    travelled = 0.0
    prev = dense[0]
    for (x, y), (nx, ny) in zip(dense, norms):
        travelled += math.hypot(x - prev[0], y - prev[1])
        prev = (x, y)
        u = travelled / max(wavelength, 1e-3)
        if smooth:
            wave = math.sin(2 * math.pi * u)
        else:
            # Triangle wave: sharp ridges, the classic AE Zig Zag look.
            frac = (u % 1.0) * 4.0
            wave = frac - 1.0 if frac < 2.0 else 3.0 - frac
        out.append([x + nx * amplitude * wave, y + ny * amplitude * wave])
    return out


def apply_wiggle(
    pts: list[list[float]],
    closed: bool,
    amplitude: float,
    wavelength: float,
    speed: float,
    seed: int,
    detail: int,
    t: float,
) -> list[list[float]]:
    """Low-frequency pseudo-random perpendicular displacement (sketch look).

    Deterministic: the displacement is a sum of three sines whose phases come
    from ``seed``, so the same seed always yields the same squiggle.
    """
    if amplitude <= 0.0:
        return pts
    total = (
        sum(
            math.hypot(float(b[0]) - float(a[0]), float(b[1]) - float(a[1]))
            for a, b in zip(pts, pts[1:])
        )
        or 1.0
    )
    step = max(total / max(detail * max(len(pts) - 1, 1), 1), 1.0)
    dense = _resample(pts, closed, step)
    norms = _normals(dense)
    rnd = (seed * 9301 + 49297) % 233280 / 233280.0
    phases = (rnd * math.tau, (rnd * 3.7 % 1.0) * math.tau, (rnd * 7.1 % 1.0) * math.tau)
    out: list[list[float]] = []
    travelled = 0.0
    prev = dense[0]
    for (x, y), (nx, ny) in zip(dense, norms):
        travelled += math.hypot(x - prev[0], y - prev[1])
        prev = (x, y)
        u = travelled / max(wavelength, 1e-3)
        drift = speed * t
        w = (
            math.sin(math.tau * (u + drift) + phases[0])
            + 0.5 * math.sin(math.tau * (u * 2.3 + drift * 1.4) + phases[1])
            + 0.25 * math.sin(math.tau * (u * 4.7 + drift * 0.6) + phases[2])
        ) / 1.75
        out.append([x + nx * amplitude * w, y + ny * amplitude * w])
    return out


# ── Trim / dash bookkeeping (all in normalised arc-length 0..1) ───────────────


def trim_windows(start: float, end: float, offset: float) -> list[tuple[float, float]]:
    """Rotate the ``[start, end]`` window by ``offset`` turns along the path.

    Returns one window, or two when the window wraps past the path's end.
    """
    if end <= start:
        return []
    span = min(1.0, end - start)
    a = (start + offset) % 1.0
    b = a + span
    if b <= 1.0:
        return [(a, b)]
    return [(a, 1.0), (0.0, b - 1.0)]


def dash_ranges(
    total_length: float,
    pattern: list[float],
    offset: float,
) -> list[tuple[float, float]]:
    """Convert a pixel dash pattern into normalised on-ranges over the path."""
    period = sum(pattern)
    if period <= 0 or total_length <= 0:
        return [(0.0, 1.0)]
    # An odd pattern repeats inverted, exactly like SVG stroke-dasharray.
    pat = list(pattern) if len(pattern) % 2 == 0 else list(pattern) * 2
    period = sum(pat)
    ranges: list[tuple[float, float]] = []
    cursor = -(offset % period)
    guard = int(total_length / max(period, 1e-3)) + 3
    for _ in range(guard):
        on = True
        for seg in pat:
            nxt = cursor + seg
            if on and nxt > 0 and cursor < total_length:
                ranges.append(
                    (max(0.0, cursor) / total_length, min(total_length, nxt) / total_length)
                )
            cursor = nxt
            on = not on
        if cursor > total_length:
            break
    return ranges


def intersect_ranges(
    a: list[tuple[float, float]],
    b: list[tuple[float, float]],
) -> list[tuple[float, float]]:
    """Intersection of two sorted-ish sets of ``(start, end)`` ranges."""
    out: list[tuple[float, float]] = []
    for a0, a1 in a:
        for b0, b1 in b:
            lo, hi = max(a0, b0), min(a1, b1)
            if hi - lo > 1e-9:
                out.append((lo, hi))
    return out


def cumulative_lengths(pts: list[list[float]], closed: bool = False) -> tuple[list[float], float]:
    """Per-segment lengths + total perimeter."""
    seq = list(pts) + ([pts[0]] if closed and len(pts) > 1 else [])
    lens = [
        math.hypot(float(b[0]) - float(a[0]), float(b[1]) - float(a[1]))
        for a, b in zip(seq, seq[1:])
    ]
    return lens, (sum(lens) or 1e-6)


def point_at(pts: list[list[float]], u: float) -> tuple[float, float, float]:
    """Position + tangent angle (degrees) at normalised arc-length ``u``."""
    lens, total = cumulative_lengths(pts)
    target = max(0.0, min(1.0, u)) * total
    cum = 0.0
    for i, seg in enumerate(lens):
        if cum + seg >= target or i == len(lens) - 1:
            local = 0.0 if seg <= 1e-9 else (target - cum) / seg
            ax, ay = float(pts[i][0]), float(pts[i][1])
            bx, by = float(pts[i + 1][0]), float(pts[i + 1][1])
            return (
                ax + (bx - ax) * local,
                ay + (by - ay) * local,
                math.degrees(math.atan2(by - ay, bx - ax)),
            )
        cum += seg
    x, y = float(pts[-1][0]), float(pts[-1][1])
    return x, y, 0.0
