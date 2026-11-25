"""Per-layer effect stack — blur, glow, wipes, colour grading, warps.

Every function takes and returns an RGBA :class:`PIL.Image.Image` of the same
size (except :func:`apply_glow`, which grows the tile to fit the halo), so the
stack composes cleanly and stays independent of the compositor internals.
"""

from __future__ import annotations

import math

import numpy as np
from PIL import Image, ImageChops, ImageDraw, ImageFilter

__all__ = [
    "apply_blur",
    "apply_pixelate",
    "apply_chromatic",
    "apply_color_grade",
    "apply_tint",
    "apply_wave",
    "apply_bulge",
    "apply_displacement",
    "apply_glow",
    "apply_levels",
    "apply_curves",
    "apply_vibrance",
    "apply_invert",
    "apply_threshold",
    "apply_posterize",
    "apply_directional_blur",
    "apply_radial_blur",
    "apply_sharpen",
    "apply_roughen_edges",
    "apply_find_edges",
    "apply_grain",
    "apply_motion_tile",
    "apply_corner_pin",
    "apply_optics_compensation",
    "apply_turbulent_displace",
    "apply_outer_stroke",
    "apply_inner_shadow",
    "apply_gradient_overlay",
    "fbm_field",
    "build_reveal_mask",
    "gradient_wipe_mask",
    "multiply_alpha_mask",
    "reveal_progress",
]


def apply_blur(img: Image.Image, radius: float) -> Image.Image:
    if radius <= 0.05:
        return img
    return img.filter(ImageFilter.GaussianBlur(float(radius)))


def apply_pixelate(img: Image.Image, block: float) -> Image.Image:
    """Mosaic: downsample to blocks then scale back with nearest neighbour."""
    if block < 2.0:
        return img
    w, h = img.size
    sw = max(1, int(w / block))
    sh = max(1, int(h / block))
    return img.resize((sw, sh), Image.BOX).resize((w, h), Image.NEAREST)


def apply_chromatic(img: Image.Image, offset: float) -> Image.Image:
    """RGB split — red pushed left, blue pushed right (glitch / impact accent)."""
    if offset < 0.5:
        return img
    d = int(round(offset))
    r, g, b, a = img.split()
    r = r.transform(img.size, Image.AFFINE, (1, 0, d, 0, 1, 0), resample=Image.BILINEAR)
    b = b.transform(img.size, Image.AFFINE, (1, 0, -d, 0, 1, 0), resample=Image.BILINEAR)
    return Image.merge("RGBA", (r, g, b, a))


def _hue_matrix(deg: float) -> np.ndarray:
    """YIQ-style hue rotation matrix (the same one CSS ``hue-rotate`` uses)."""
    a = math.radians(deg)
    cos_a, sin_a = math.cos(a), math.sin(a)
    return np.array(
        [
            [
                0.213 + cos_a * 0.787 - sin_a * 0.213,
                0.715 - cos_a * 0.715 - sin_a * 0.715,
                0.072 - cos_a * 0.072 + sin_a * 0.928,
            ],
            [
                0.213 - cos_a * 0.213 + sin_a * 0.143,
                0.715 + cos_a * 0.285 + sin_a * 0.140,
                0.072 - cos_a * 0.072 - sin_a * 0.283,
            ],
            [
                0.213 - cos_a * 0.213 - sin_a * 0.787,
                0.715 - cos_a * 0.715 + sin_a * 0.715,
                0.072 + cos_a * 0.928 + sin_a * 0.072,
            ],
        ],
        dtype=np.float32,
    )


def apply_color_grade(
    img: Image.Image,
    *,
    exposure: float = 0.0,
    contrast: float = 1.0,
    saturation: float = 1.0,
    hue_rotate: float = 0.0,
) -> Image.Image:
    """Exposure (stops) → contrast → saturation → hue rotation, alpha untouched."""
    if (
        abs(exposure) < 1e-3
        and abs(contrast - 1.0) < 1e-3
        and abs(saturation - 1.0) < 1e-3
        and abs(hue_rotate) < 1e-3
    ):
        return img
    arr = np.asarray(img, dtype=np.float32)
    rgb, alpha = arr[..., :3], arr[..., 3:]
    if abs(exposure) >= 1e-3:
        rgb = rgb * (2.0**exposure)
    if abs(contrast - 1.0) >= 1e-3:
        rgb = (rgb - 127.5) * contrast + 127.5
    if abs(saturation - 1.0) >= 1e-3:
        luma = rgb @ np.array([0.2126, 0.7152, 0.0722], dtype=np.float32)
        rgb = luma[..., None] + (rgb - luma[..., None]) * saturation
    if abs(hue_rotate) >= 1e-3:
        rgb = rgb @ _hue_matrix(hue_rotate).T
    out = np.concatenate([np.clip(rgb, 0, 255), alpha], axis=-1)
    return Image.fromarray(out.astype(np.uint8), "RGBA")


def apply_tint(
    img: Image.Image,
    black_rgb: tuple[int, int, int],
    white_rgb: tuple[int, int, int],
    mid_rgb: tuple[int, int, int] | None,
    amount: float,
) -> Image.Image:
    """Map luminance onto a 2- or 3-colour ramp, then blend back by ``amount``."""
    if amount <= 1e-3:
        return img
    arr = np.asarray(img, dtype=np.float32)
    rgb, alpha = arr[..., :3], arr[..., 3:]
    luma = (rgb @ np.array([0.2126, 0.7152, 0.0722], dtype=np.float32))[..., None] / 255.0
    lo = np.array(black_rgb, dtype=np.float32)
    hi = np.array(white_rgb, dtype=np.float32)
    if mid_rgb is None:
        mapped = lo + (hi - lo) * luma
    else:
        mid = np.array(mid_rgb, dtype=np.float32)
        lower = luma * 2.0
        upper = (luma - 0.5) * 2.0
        mapped = np.where(luma < 0.5, lo + (mid - lo) * lower, mid + (hi - mid) * upper)
    blended = rgb + (mapped - rgb) * float(amount)
    out = np.concatenate([np.clip(blended, 0, 255), alpha], axis=-1)
    return Image.fromarray(out.astype(np.uint8), "RGBA")


def _remap(img: Image.Image, dx: np.ndarray, dy: np.ndarray) -> Image.Image:
    """Sample ``img`` at (x + dx, y + dy) with nearest-neighbour + clamping."""
    w, h = img.size
    ys, xs = np.meshgrid(np.arange(h), np.arange(w), indexing="ij")
    sx = np.clip(np.rint(xs + dx).astype(np.int32), 0, w - 1)
    sy = np.clip(np.rint(ys + dy).astype(np.int32), 0, h - 1)
    arr = np.asarray(img)
    return Image.fromarray(arr[sy, sx], "RGBA")


def apply_wave(
    img: Image.Image,
    amplitude: float,
    wavelength: float,
    speed: float,
    direction: str,
    t: float,
) -> Image.Image:
    """Travelling sinusoid: rows slide sideways (or columns up/down)."""
    if amplitude <= 0.05:
        return img
    w, h = img.size
    phase = 2.0 * math.pi * speed * t
    k = 2.0 * math.pi / max(wavelength, 1e-3)
    if direction == "horizontal":
        shift = amplitude * np.sin(k * np.arange(h, dtype=np.float32) + phase)
        dx = np.repeat(shift[:, None], w, axis=1)
        dy = np.zeros((h, w), dtype=np.float32)
    else:
        shift = amplitude * np.sin(k * np.arange(w, dtype=np.float32) + phase)
        dy = np.repeat(shift[None, :], h, axis=0)
        dx = np.zeros((h, w), dtype=np.float32)
    return _remap(img, dx, dy)


def apply_bulge(
    img: Image.Image,
    center: tuple[float, float],
    radius: float,
    strength: float,
) -> Image.Image:
    """Radial magnifier: pixels inside ``radius`` are pulled toward the centre."""
    if abs(strength) < 1e-3 or radius <= 1.0:
        return img
    w, h = img.size
    cx, cy = center[0] * w, center[1] * h
    ys, xs = np.meshgrid(
        np.arange(h, dtype=np.float32), np.arange(w, dtype=np.float32), indexing="ij"
    )
    vx, vy = xs - cx, ys - cy
    dist = np.hypot(vx, vy)
    norm = np.clip(dist / radius, 0.0, 1.0)
    # Smooth falloff: full effect at the centre, none at the rim.
    factor = 1.0 - strength * (1.0 - norm) ** 2
    dx = vx * factor - vx
    dy = vy * factor - vy
    inside = dist < radius
    return _remap(img, np.where(inside, dx, 0.0), np.where(inside, dy, 0.0))


def apply_displacement(
    img: Image.Image,
    map_img: Image.Image,
    amount_x: float,
    amount_y: float,
) -> Image.Image:
    """Displace pixels by the luminance of ``map_img`` (AE Displacement Map)."""
    if abs(amount_x) < 0.05 and abs(amount_y) < 0.05:
        return img
    if map_img.size != img.size:
        map_img = map_img.resize(img.size, Image.BILINEAR)
    lum = np.asarray(map_img.convert("L"), dtype=np.float32) / 255.0 - 0.5
    return _remap(img, lum * amount_x * 2.0, lum * amount_y * 2.0)


def apply_glow(
    img: Image.Image,
    color_rgb: tuple[int, int, int],
    radius: float,
    intensity: float,
    use_layer_color: bool,
) -> tuple[Image.Image, int]:
    """Composite an outer glow behind the sprite.

    Returns ``(tile, pad)`` — the tile is ``2 × pad`` larger on each axis, so
    the caller must offset the paste position by ``-pad``.
    """
    if intensity <= 1e-3 or radius <= 0.1:
        return img, 0
    pad = int(math.ceil(radius * 2.0)) + 2
    w, h = img.width + pad * 2, img.height + pad * 2
    padded = Image.new("RGBA", (w, h), (0, 0, 0, 0))
    padded.paste(img, (pad, pad))
    halo = padded.filter(ImageFilter.GaussianBlur(radius))
    if not use_layer_color:
        alpha = halo.split()[-1]
        halo = Image.new("RGBA", (w, h), (*color_rgb, 0))
        halo.putalpha(alpha)
    # Additive stacking gives the neon "bloom" build-up for intensity > 1.
    acc = np.asarray(halo, dtype=np.float32) * float(intensity)
    base = np.asarray(padded, dtype=np.float32)
    out = np.clip(acc + base, 0, 255).astype(np.uint8)
    return Image.fromarray(out, "RGBA"), pad


# ── Wipes / reveals ──────────────────────────────────────────────────────────


def reveal_progress(from_p: float, to_p: float, eased: float) -> float:
    return max(0.0, min(1.0, from_p + (to_p - from_p) * eased))


def build_reveal_mask(
    size: tuple[int, int],
    kind: str,
    progress: float,
    *,
    angle: float = 0.0,
    feather: float = 0.0,
    center: tuple[float, float] = (0.5, 0.5),
    iris_shape: str = "ellipse",
    bars: int = 8,
    block_size: float = 48.0,
    seed: int = 7,
    invert: bool = False,
) -> Image.Image:
    """Build the 8-bit matte of a wipe at ``progress`` (0 hidden → 1 visible)."""
    w, h = size
    p = max(0.0, min(1.0, progress))
    if kind == "linear":
        mask = _linear_wipe(w, h, p, angle)
    elif kind == "radial":
        mask = _radial_wipe(w, h, p, angle, center)
    elif kind == "iris":
        mask = _iris_wipe(w, h, p, center, iris_shape)
    elif kind == "blinds":
        mask = _blinds_wipe(w, h, p, angle, bars)
    elif kind == "blocks":
        mask = _blocks_wipe(w, h, p, block_size, seed)
    else:  # pragma: no cover - guarded by the model's Literal
        mask = Image.new("L", (w, h), 255)
    if feather > 0.1 and kind != "blocks":
        mask = mask.filter(ImageFilter.GaussianBlur(feather))
    if invert:
        mask = Image.eval(mask, lambda v: 255 - v)
    return mask


def _linear_wipe(w: int, h: int, p: float, angle: float) -> Image.Image:
    a = math.radians(angle)
    ux, uy = math.cos(a), math.sin(a)
    xs = np.arange(w, dtype=np.float32)[None, :] - w / 2.0
    ys = np.arange(h, dtype=np.float32)[:, None] - h / 2.0
    proj = xs * ux + ys * uy
    span = (abs(ux) * w + abs(uy) * h) / 2.0
    threshold = -span + 2.0 * span * p
    return Image.fromarray(((proj <= threshold) * 255).astype(np.uint8), "L")


def _radial_wipe(
    w: int, h: int, p: float, angle: float, center: tuple[float, float]
) -> Image.Image:
    cx, cy = center[0] * w, center[1] * h
    xs = np.arange(w, dtype=np.float32)[None, :] - cx
    ys = np.arange(h, dtype=np.float32)[:, None] - cy
    theta = (np.arctan2(ys, xs) - math.radians(angle - 90.0)) % (2 * math.pi)
    return Image.fromarray(((theta <= 2 * math.pi * p) * 255).astype(np.uint8), "L")


def _iris_wipe(w: int, h: int, p: float, center: tuple[float, float], shape: str) -> Image.Image:
    mask = Image.new("L", (w, h), 0)
    cx, cy = center[0] * w, center[1] * h
    # Reach the far corner at p = 1 so the frame is fully revealed.
    reach = max(
        math.hypot(cx, cy),
        math.hypot(w - cx, cy),
        math.hypot(cx, h - cy),
        math.hypot(w - cx, h - cy),
    )
    r = reach * p
    d = ImageDraw.Draw(mask)
    box = [cx - r, cy - r, cx + r, cy + r]
    if shape == "rectangle":
        d.rectangle(box, fill=255)
    else:
        d.ellipse(box, fill=255)
    return mask


def _blinds_wipe(w: int, h: int, p: float, angle: float, bars: int) -> Image.Image:
    """Lamellae opening in parallel. ``angle`` picks horizontal vs vertical."""
    vertical = 45.0 <= (angle % 180.0) < 135.0
    length = w if vertical else h
    band = max(1.0, length / bars)
    idx = np.arange(length, dtype=np.float32) % band
    open_ = (idx < band * p).astype(np.uint8) * 255
    row = open_[None, :] if vertical else open_[:, None]
    arr = np.broadcast_to(row, (h, w)).copy()
    return Image.fromarray(arr, "L")


def _blocks_wipe(w: int, h: int, p: float, block: float, seed: int) -> Image.Image:
    """CC Block Dissolve: each tile flips on at its own random threshold."""
    bw = max(1, int(math.ceil(w / max(block, 1.0))))
    bh = max(1, int(math.ceil(h / max(block, 1.0))))
    rng = np.random.default_rng(seed)
    thresholds = rng.random((bh, bw)).astype(np.float32)
    small = Image.fromarray(((thresholds < p) * 255).astype(np.uint8), "L")
    return small.resize((w, h), Image.NEAREST)


def multiply_alpha_mask(img: Image.Image, mask: Image.Image) -> Image.Image:
    """Multiply the sprite's alpha by an 8-bit matte of the same size."""
    if mask.size != img.size:
        mask = mask.resize(img.size, Image.BILINEAR)
    arr = np.asarray(img).copy()
    arr[..., 3] = (
        arr[..., 3].astype(np.float32) * (np.asarray(mask, dtype=np.float32) / 255.0)
    ).astype(np.uint8)
    return Image.fromarray(arr, "RGBA")


def gradient_wipe_mask(
    size: tuple[int, int],
    map_img: Image.Image,
    progress: float,
    softness: float = 0.15,
    invert: bool = False,
) -> Image.Image:
    """Reveal driven by another layer's luminance (AE *Gradient Wipe*).

    Dark pixels of the map appear first; ``softness`` widens the transition
    band so the edge dissolves instead of snapping.
    """
    if map_img.size != size:
        map_img = map_img.resize(size, Image.BILINEAR)
    lum = np.asarray(map_img.convert("L"), dtype=np.float32) / 255.0
    # Normalise to the map's own range: a gradient that only spans 0.05–0.4
    # (very common — fractal noise, dark artwork) would otherwise pop on in a
    # single frame instead of wiping across the whole duration.
    lo, hi = float(lum.min()), float(lum.max())
    if hi - lo > 1e-4:
        lum = (lum - lo) / (hi - lo)
    soft = max(softness, 1e-3)
    # Sweep the threshold past both ends so p=0 hides all and p=1 shows all.
    threshold = progress * (1.0 + soft) - soft
    alpha = np.clip((threshold - lum) / soft + 1.0, 0.0, 1.0)
    if invert:
        alpha = 1.0 - alpha
    return Image.fromarray((alpha * 255).astype(np.uint8), "L")


# ── Colour correction (AE's Color Correction palette) ────────────────────────


def _split(img: Image.Image) -> tuple[np.ndarray, np.ndarray]:
    arr = np.asarray(img, dtype=np.float32)
    return arr[..., :3], arr[..., 3:]


def _join(rgb: np.ndarray, alpha: np.ndarray) -> Image.Image:
    out = np.concatenate([np.clip(rgb, 0, 255), alpha], axis=-1)
    return Image.fromarray(out.astype(np.uint8), "RGBA")


def apply_levels(
    img: Image.Image,
    *,
    in_black: float = 0.0,
    in_white: float = 1.0,
    gamma: float = 1.0,
    out_black: float = 0.0,
    out_white: float = 1.0,
    channel: str = "rgb",
) -> Image.Image:
    """Photoshop/AE *Levels*: input range → gamma → output range."""
    span = max(in_white - in_black, 1e-4)
    rgb, alpha = _split(img)
    norm = np.clip((rgb / 255.0 - in_black) / span, 0.0, 1.0)
    if abs(gamma - 1.0) > 1e-3:
        norm = norm ** (1.0 / max(gamma, 1e-3))
    mapped = (out_black + norm * (out_white - out_black)) * 255.0
    if channel != "rgb":
        idx = {"red": 0, "green": 1, "blue": 2}[channel]
        out = rgb.copy()
        out[..., idx] = mapped[..., idx]
        mapped = out
    return _join(mapped, alpha)


def _curve_lut(points: list[tuple[float, float]]) -> np.ndarray:
    """256-entry lookup table through the (sorted, clamped) control points."""
    pts = sorted((max(0.0, min(1.0, x)), max(0.0, min(1.0, y))) for x, y in points)
    xs = np.array([p[0] for p in pts], dtype=np.float32)
    ys = np.array([p[1] for p in pts], dtype=np.float32)
    grid = np.linspace(0.0, 1.0, 256, dtype=np.float32)
    return np.clip(np.interp(grid, xs, ys) * 255.0, 0, 255)


def apply_curves(
    img: Image.Image,
    master: list[tuple[float, float]] | None = None,
    per_channel: dict[str, list[tuple[float, float]]] | None = None,
) -> Image.Image:
    """AE *Curves* — a tone curve on the composite, then per-channel curves."""
    rgb, alpha = _split(img)
    if master:
        lut = _curve_lut(master)
        rgb = lut[np.clip(rgb, 0, 255).astype(np.uint8)]
    for name, pts in (per_channel or {}).items():
        idx = {"red": 0, "green": 1, "blue": 2}[name]
        lut = _curve_lut(pts)
        rgb[..., idx] = lut[np.clip(rgb[..., idx], 0, 255).astype(np.uint8)]
    return _join(rgb, alpha)


def apply_vibrance(img: Image.Image, amount: float) -> Image.Image:
    """Saturate the dull pixels and leave the already-vivid ones alone."""
    if abs(amount) < 1e-3:
        return img
    rgb, alpha = _split(img)
    mx = rgb.max(axis=-1, keepdims=True)
    mn = rgb.min(axis=-1, keepdims=True)
    sat = (mx - mn) / 255.0
    luma = (rgb @ np.array([0.2126, 0.7152, 0.0722], dtype=np.float32))[..., None]
    factor = 1.0 + amount * (1.0 - sat)
    return _join(luma + (rgb - luma) * factor, alpha)


def apply_invert(img: Image.Image, amount: float = 1.0) -> Image.Image:
    if amount <= 1e-3:
        return img
    rgb, alpha = _split(img)
    return _join(rgb + ((255.0 - rgb) - rgb) * float(amount), alpha)


def apply_threshold(img: Image.Image, level: float) -> Image.Image:
    rgb, alpha = _split(img)
    luma = rgb @ np.array([0.2126, 0.7152, 0.0722], dtype=np.float32)
    binary = (luma >= level * 255.0).astype(np.float32) * 255.0
    return _join(np.repeat(binary[..., None], 3, axis=-1), alpha)


def apply_posterize(img: Image.Image, levels: int) -> Image.Image:
    """Quantise each channel to ``levels`` steps (AE *Posterize*)."""
    if levels >= 255:
        return img
    n = max(2, int(levels))
    rgb, alpha = _split(img)
    step = 255.0 / (n - 1)
    return _join(np.round(rgb / step) * step, alpha)


# ── Blur & Sharpen palette ───────────────────────────────────────────────────


def apply_directional_blur(img: Image.Image, angle: float, length: float) -> Image.Image:
    """Streak the layer along ``angle`` (AE *Directional Blur*)."""
    if length < 1.0:
        return img
    steps = max(3, min(33, int(length)))
    a = math.radians(angle)
    dx, dy = math.cos(a), math.sin(a)
    acc = np.zeros((img.height, img.width, 4), dtype=np.float32)
    for i in range(steps):
        # Centre the streak on the layer so it doesn't drift while blurring.
        offset = (i / (steps - 1) - 0.5) * length
        shifted = img.transform(
            img.size,
            Image.AFFINE,
            (1, 0, dx * offset, 0, 1, dy * offset),
            resample=Image.BILINEAR,
        )
        acc += np.asarray(shifted, dtype=np.float32)
    return Image.fromarray((acc / steps).astype(np.uint8), "RGBA")


def apply_radial_blur(
    img: Image.Image,
    center: tuple[float, float],
    amount: float,
    mode: str = "zoom",
) -> Image.Image:
    """AE *Radial Blur* — ``zoom`` streaks outward, ``spin`` streaks around."""
    if amount < 0.5:
        return img
    steps = max(3, min(25, int(amount) + 3))
    w, h = img.size
    cx, cy = center[0] * w, center[1] * h
    acc = np.zeros((h, w, 4), dtype=np.float32)
    for i in range(steps):
        k = i / (steps - 1) - 0.5
        if mode == "spin":
            angle = k * amount
            frame = img.rotate(angle, resample=Image.BILINEAR, center=(cx, cy))
        else:
            scale = 1.0 + k * amount / 100.0
            frame = img.transform(
                img.size,
                Image.AFFINE,
                (1 / scale, 0, cx - cx / scale, 0, 1 / scale, cy - cy / scale),
                resample=Image.BILINEAR,
            )
        acc += np.asarray(frame, dtype=np.float32)
    return Image.fromarray((acc / steps).astype(np.uint8), "RGBA")


def apply_sharpen(img: Image.Image, amount: float, radius: float = 1.5) -> Image.Image:
    """Unsharp mask — colour only, so edges don't grow a halo in the alpha."""
    if amount <= 1e-3:
        return img
    rgb, alpha = _split(img)
    blurred, _ = _split(img.filter(ImageFilter.GaussianBlur(radius)))
    return _join(rgb + (rgb - blurred) * amount, alpha)


# ── Stylize ──────────────────────────────────────────────────────────────────


def fbm_field(
    shape: tuple[int, int],
    scale: float,
    octaves: int,
    seed: int,
    evolution: float = 0.0,
) -> np.ndarray:
    """Value-noise FBM in [0, 1] — the engine behind roughen/turbulence."""
    h, w = shape
    field = np.zeros((h, w), dtype=np.float32)
    amplitude, norm, freq = 1.0, 0.0, 1.0 / max(scale, 1e-3)
    for o in range(max(1, octaves)):
        gw = max(2, int(math.ceil(w * freq)) + 2)
        gh = max(2, int(math.ceil(h * freq)) + 2)
        rng = np.random.default_rng(seed * 7919 + o * 104729 + int(evolution) * 31)
        grid = rng.random((gh, gw)).astype(np.float32)
        if evolution:
            # Blend toward the next integer step so the field flows smoothly.
            nxt = np.random.default_rng(
                seed * 7919 + o * 104729 + (int(evolution) + 1) * 31
            ).random((gh, gw))
            grid = grid + (nxt.astype(np.float32) - grid) * (evolution % 1.0)
        up = np.asarray(
            Image.fromarray((grid * 255).astype(np.uint8), "L").resize((w, h), Image.BILINEAR),
            dtype=np.float32,
        )
        field += up / 255.0 * amplitude
        norm += amplitude
        amplitude *= 0.5
        freq *= 2.0
    return field / max(norm, 1e-6)


def apply_roughen_edges(
    img: Image.Image,
    amount: float,
    scale: float = 24.0,
    seed: int = 3,
    evolution: float = 0.0,
) -> Image.Image:
    """Eat into the alpha with noise — torn paper / chalk edges (AE *Roughen Edges*).

    The alpha is first blurred into a ramp, then re-thresholded at a level that
    varies with the noise. Only the border band can move, so a solid interior
    stays solid however large ``amount`` gets.
    """
    if amount <= 0.5:
        return img
    arr = np.asarray(img).copy()
    alpha = Image.fromarray(arr[..., 3], "L")
    ramp = np.asarray(
        alpha.filter(ImageFilter.GaussianBlur(min(40.0, amount * 0.5))), dtype=np.float32
    )
    noise = fbm_field(arr.shape[:2], scale, 3, seed, evolution)
    # 180 < 255 keeps the threshold away from the ramp's extremes, which is
    # exactly what protects the interior and the empty area from punch-through.
    threshold = 127.5 + (noise - 0.5) * 180.0
    arr[..., 3] = np.clip((ramp - threshold) * 8.0 + 128.0, 0, 255).astype(np.uint8)
    return Image.fromarray(arr, "RGBA")


def apply_find_edges(img: Image.Image, amount: float = 1.0, invert: bool = True) -> Image.Image:
    """Sobel edge detection blended in by ``amount`` (AE *Find Edges*)."""
    if amount <= 1e-3:
        return img
    rgb, alpha = _split(img)
    luma = rgb @ np.array([0.2126, 0.7152, 0.0722], dtype=np.float32)
    gx = np.zeros_like(luma)
    gy = np.zeros_like(luma)
    gx[:, 1:-1] = luma[:, 2:] - luma[:, :-2]
    gy[1:-1, :] = luma[2:, :] - luma[:-2, :]
    edges = np.clip(np.hypot(gx, gy), 0, 255)
    if invert:
        edges = 255.0 - edges
    edge_rgb = np.repeat(edges[..., None], 3, axis=-1)
    return _join(rgb + (edge_rgb - rgb) * amount, alpha)


def apply_grain(
    img: Image.Image,
    amount: float,
    size: float = 1.0,
    seed: int = 11,
    frame: int = 0,
) -> Image.Image:
    """Per-frame film grain. ``size`` > 1 makes chunkier, 16 mm-style grain."""
    if amount <= 1e-3:
        return img
    rgb, alpha = _split(img)
    h, w = rgb.shape[:2]
    rng = np.random.default_rng(seed * 1013 + frame)
    if size <= 1.0:
        noise = rng.standard_normal((h, w)).astype(np.float32)
    else:
        sh, sw = max(1, int(h / size)), max(1, int(w / size))
        small = rng.standard_normal((sh, sw)).astype(np.float32)
        noise = np.asarray(
            Image.fromarray(((small * 40 + 128).clip(0, 255)).astype(np.uint8), "L").resize(
                (w, h), Image.BILINEAR
            ),
            dtype=np.float32,
        )
        noise = (noise - 128.0) / 40.0
    return _join(rgb + noise[..., None] * amount * 255.0, alpha)


def apply_motion_tile(
    img: Image.Image,
    tile_width: float,
    tile_height: float,
    phase: float = 0.0,
    mirror: bool = False,
) -> Image.Image:
    """Tile the layer across its own box (AE *Motion Tile*).

    ``tile_width``/``tile_height`` are percentages of the layer: 50 means each
    tile is half the layer, so it repeats twice. ``phase`` slides odd rows.
    """
    w, h = img.size
    tw = max(1, int(round(w * tile_width / 100.0)))
    th = max(1, int(round(h * tile_height / 100.0)))
    tile = img.resize((tw, th), Image.LANCZOS)
    flipped_x = tile.transpose(Image.FLIP_LEFT_RIGHT) if mirror else tile
    flipped_y = tile.transpose(Image.FLIP_TOP_BOTTOM) if mirror else tile
    flipped_xy = flipped_x.transpose(Image.FLIP_TOP_BOTTOM) if mirror else tile
    out = Image.new("RGBA", (w, h), (0, 0, 0, 0))
    shift = int(round(phase / 360.0 * tw))
    for row, y in enumerate(range(-th, h + th, th)):
        dx = shift * row
        for x in range(-tw, w + tw, tw):
            col = (x // tw) % 2
            piece = (flipped_xy if col else flipped_y) if row % 2 else (flipped_x if col else tile)
            out.paste(piece, (x + dx % tw - tw, y))
    return out


# ── Distort ──────────────────────────────────────────────────────────────────


def apply_corner_pin(
    img: Image.Image,
    corners: list[list[float]],
) -> Image.Image:
    """Pin the four corners to arbitrary spots (AE *Corner Pin*).

    ``corners`` are normalised [x, y] for top-left, top-right, bottom-right and
    bottom-left, so the same block works at any layer size.
    """
    from demodsl.effects.timeline.vector import find_perspective_coeffs

    w, h = img.size
    dest = [(float(cx) * w, float(cy) * h) for cx, cy in corners]
    src = [(0.0, 0.0), (float(w), 0.0), (float(w), float(h)), (0.0, float(h))]
    try:
        coeffs = find_perspective_coeffs(dest, src)
    except np.linalg.LinAlgError:  # degenerate quad — leave the layer alone
        return img
    return img.transform(img.size, Image.PERSPECTIVE, coeffs, resample=Image.BICUBIC)


def apply_optics_compensation(img: Image.Image, amount: float) -> Image.Image:
    """Barrel (>0) / pincushion (<0) lens distortion."""
    if abs(amount) < 1e-3:
        return img
    w, h = img.size
    ys, xs = np.meshgrid(
        np.arange(h, dtype=np.float32), np.arange(w, dtype=np.float32), indexing="ij"
    )
    cx, cy = w / 2.0, h / 2.0
    nx = (xs - cx) / cx
    ny = (ys - cy) / cy
    r2 = nx * nx + ny * ny
    # Sample closer to the centre so the middle magnifies: positive = barrel.
    factor = 1.0 / (1.0 + (amount / 100.0) * r2)
    dx = nx * factor * cx + cx - xs
    dy = ny * factor * cy + cy - ys
    return _remap(img, dx, dy)


def apply_turbulent_displace(
    img: Image.Image,
    amount: float,
    scale: float = 80.0,
    complexity: int = 3,
    seed: int = 5,
    evolution: float = 0.0,
) -> Image.Image:
    """Self-contained fractal warp (AE *Turbulent Displace*) — no map layer."""
    if amount < 0.5:
        return img
    shape = (img.height, img.width)
    fx = fbm_field(shape, scale, complexity, seed, evolution) - 0.5
    fy = fbm_field(shape, scale, complexity, seed + 977, evolution) - 0.5
    return _remap(img, fx * amount * 2.0, fy * amount * 2.0)


# ── Layer styles ─────────────────────────────────────────────────────────────


def apply_outer_stroke(
    img: Image.Image,
    color: tuple[int, int, int],
    width: float,
    opacity: float,
) -> tuple[Image.Image, int]:
    """Outline the layer's silhouette (AE layer style *Stroke*, outside)."""
    if width < 0.5 or opacity <= 1e-3:
        return img, 0
    pad = int(math.ceil(width)) + 2
    w, h = img.width + pad * 2, img.height + pad * 2
    padded = Image.new("RGBA", (w, h), (0, 0, 0, 0))
    padded.paste(img, (pad, pad))
    alpha = padded.split()[-1]
    k = min(25, max(3, int(round(width)) * 2 + 1))
    grown = alpha.filter(ImageFilter.MaxFilter(k))
    ring = ImageChops.subtract(grown, alpha)
    if opacity < 0.999:
        ring = ring.point(lambda v: int(v * opacity))
    stroke = Image.new("RGBA", (w, h), (*color, 0))
    stroke.putalpha(ring)
    return Image.alpha_composite(stroke, padded), pad


def apply_inner_shadow(
    img: Image.Image,
    color: tuple[int, int, int],
    opacity: float,
    offset_x: float,
    offset_y: float,
    blur: float,
) -> Image.Image:
    """Shade the inside of the silhouette (AE layer style *Inner Shadow*)."""
    if opacity <= 1e-3:
        return img
    alpha = img.split()[-1]
    hole = Image.eval(alpha, lambda v: 255 - v)
    hole = hole.transform(
        img.size,
        Image.AFFINE,
        (1, 0, -offset_x, 0, 1, -offset_y),
        resample=Image.BILINEAR,
    )
    if blur > 0:
        hole = hole.filter(ImageFilter.GaussianBlur(blur))
    inside = ImageChops.multiply(hole, alpha)
    if opacity < 0.999:
        inside = inside.point(lambda v: int(v * opacity))
    shadow = Image.new("RGBA", img.size, (*color, 0))
    shadow.putalpha(inside)
    return Image.alpha_composite(img, shadow)


def apply_gradient_overlay(
    img: Image.Image,
    gradient_rgb: Image.Image,
    opacity: float,
    blend: str = "normal",
) -> Image.Image:
    """Paint a gradient inside the layer's silhouette."""
    if opacity <= 1e-3:
        return img
    rgb, alpha = _split(img)
    grad = np.asarray(gradient_rgb.convert("RGB").resize(img.size, Image.BILINEAR), np.float32)
    if blend == "multiply":
        mixed = rgb * grad / 255.0
    elif blend == "screen":
        mixed = 255.0 - (255.0 - rgb) * (255.0 - grad) / 255.0
    elif blend == "overlay":
        mixed = np.where(
            rgb < 128, 2 * rgb * grad / 255.0, 255.0 - 2 * (255.0 - rgb) * (255.0 - grad) / 255.0
        )
    else:
        mixed = grad
    return _join(rgb + (mixed - rgb) * opacity, alpha)
