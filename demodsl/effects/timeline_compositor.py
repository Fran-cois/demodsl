"""Timeline compositor — bakes an After-Effects-style overlay timeline on top
of an existing video using Pillow + ffmpeg (no MoviePy dependency).

Frames are streamed in/out of ffmpeg via raw-video pipes; compositing happens
in Python with PIL. Audio from the source clip is muxed back in via a second
ffmpeg pass.
"""

from __future__ import annotations

import json
import logging
import math
import os
import random
import shutil
import subprocess
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import numpy as np
from PIL import Image, ImageChops, ImageDraw, ImageFilter

from demodsl.effects.expression import EvalEnv, ExpressionError, compile_expression
from demodsl.models.timeline import (
    AdjustmentLayer,
    Camera3D,
    Counter,
    DataBinding,
    DropShadow,
    FractalNoiseLayer,
    Gradient,
    ImageLayer,
    Keyframe,
    Layer,
    LayerFX,
    LayerStyle,
    MotionBlur,
    MotionPath,
    NullLayer,
    ParticleEmitter,
    PolylineLayer,
    Precomp,
    PrecompLayer,
    PropertyTrack,
    ReactLayer,
    Repeater,
    ShapeLayer,
    SpotlightLayer,
    TextAnimator,
    TextLayer,
    Timeline,
    TimeRemap,
    Tracker,
    TrackPoint,
    Transform,
)

logger = logging.getLogger(__name__)


# ── Easing curves & keyframe sampling (extracted to .timeline.easing) ────────

from demodsl.effects.timeline import layer_fx as _fx  # noqa: E402
from demodsl.effects.timeline import vector as _vec  # noqa: E402
from demodsl.effects.timeline.easing import (  # noqa: E402
    _apply_time_remap,
    _ease,
    _interp_scalar,
    _interp_value,
    _sample_kfs,
    sample_track,
)


def _local_time(layer: Layer, t: float) -> float:
    """Layer-local clock at absolute time ``t`` — time-remapped and, when
    ``fx.posterize_time`` is set, quantised to that frame rate (stop-motion)."""
    lt = t - layer.start
    if layer.time_remap is not None:
        lt = _apply_time_remap(layer.time_remap, lt)
    fx = getattr(layer, "fx", None)
    if fx is not None and fx.posterize_time > 0.0:
        lt = math.floor(lt * fx.posterize_time) / fx.posterize_time
    return lt


def _motion_path_points(mp: MotionPath) -> list[list[float]]:
    """Flatten a MotionPath into a polyline (cached on the model instance)."""
    cached = _MOTION_PATH_CACHE.get(id(mp))
    if cached is not None:
        return cached
    if mp.points:
        pts = [[float(p[0]), float(p[1])] for p in mp.points]
    else:
        subpaths = _vec.parse_svg_path(mp.path or "")
        pts = [[float(x), float(y)] for sp, _ in subpaths for x, y in sp]
    if len(pts) < 2:
        raise ValueError("MotionPath resolved to fewer than 2 points.")
    _MOTION_PATH_CACHE[id(mp)] = pts
    return pts


_MOTION_PATH_CACHE: dict[int, list[list[float]]] = {}


def _flip_state(layer: Layer, layer_time: float) -> tuple[float, bool]:
    """Return ``(display_angle, shows_back)`` for a card-flip layer.

    Past 90° the raw rotation would render a MIRRORED front face, so we fold
    the angle back into [-90, 90] and swap in the back-face artwork instead.
    """
    f = getattr(layer, "flip", None)
    if f is None:
        return 0.0, False
    elapsed = layer_time - f.at
    if elapsed < 0.0:
        return 0.0, False
    if f.repeat_every is not None:
        cycles = int(elapsed // f.repeat_every)
        elapsed = elapsed % f.repeat_every
        # Odd cycles rest on the back face.
        resting_back = cycles % 2 == 1
    else:
        resting_back = False
    u = min(1.0, elapsed / f.duration)
    angle = 180.0 * _ease(u, f.ease)
    if resting_back:
        angle = (angle + 180.0) % 360.0
    shows_back = 90.0 < angle < 270.0
    return (angle - 180.0 if shows_back else angle), shows_back


def resolve_transform(
    layer: Layer,
    layer_time: float,
    *,
    abs_time: float = 0.0,
    duration: float = 0.0,
    fps: float = 30.0,
    parent_transform: Transform | None = None,
    compiled_exprs: dict[str, Any] | None = None,
    canvas_size: tuple[int, int] = (1920, 1080),
) -> Transform:
    """Build the live Transform at ``layer_time`` (seconds since layer start)."""
    base = layer.transform.model_copy(deep=True)
    for track in layer.animators:
        v = sample_track(track, layer_time)
        _apply_property(base, track.property, v)
    # Expressions OVERRIDE keyframes for the same property.
    if compiled_exprs:
        env = EvalEnv(
            time=abs_time,
            layer_time=layer_time,
            duration=duration,
            fps=fps,
            parent_transform=parent_transform,
        )
        for prop, fn in compiled_exprs.items():
            try:
                v = fn(env)
            except Exception as exc:  # pragma: no cover - safety net
                logger.warning("expression on '%s.%s' failed: %s", layer.id, prop, exc)
                continue
            _apply_property(base, prop, v)
    # Motion path: position (and, when auto-oriented, rotation) follow a curve.
    mp = getattr(layer, "motion_path", None)
    if mp is not None:
        elapsed = layer_time - mp.start
        if elapsed >= 0.0:
            raw = elapsed / mp.duration
            u = (raw % 1.0) if mp.loop else max(0.0, min(1.0, raw))
            eased = u if mp.loop else _ease(u, mp.ease)
            x, y, angle = _vec.point_at(_motion_path_points(mp), eased)
            base.position = [x, y]
            if mp.auto_orient:
                base.rotation = angle + mp.rotation_offset
    # Card flip preset: a 180° turn folded into a non-mirrored [-90, 90] range.
    if getattr(layer, "flip", None) is not None:
        angle, _ = _flip_state(layer, layer_time)
        if layer.flip.axis == "y":
            base.rotation_y += angle
        else:
            base.rotation_x += angle
    # Compose parent transform: parent's translation/scale/rotation are applied
    # AROUND this layer. Position composition is anchored on the canvas centre
    # (so a layer parented to a null at the centre keeps its absolute position).
    if parent_transform is not None:
        cx = canvas_size[0] * 0.5
        cy = canvas_size[1] * 0.5
        base.position = [
            base.position[0] + (parent_transform.position[0] - cx),
            base.position[1] + (parent_transform.position[1] - cy),
        ]
        base.position_z = base.position_z + parent_transform.position_z
        base.scale = base.scale * parent_transform.scale
        base.rotation = base.rotation + parent_transform.rotation
        base.rotation_x = base.rotation_x + parent_transform.rotation_x
        base.rotation_y = base.rotation_y + parent_transform.rotation_y
        base.opacity = base.opacity * parent_transform.opacity
    # Phase 9: tracker overrides position (and optionally scale/rotation).
    if layer.tracker is not None:
        tx, ty, ts, tr = _sample_tracker(layer.tracker, abs_time)
        ox, oy = layer.tracker.offset
        base.position = [tx + ox, ty + oy]
        if layer.tracker.attach == "transform":
            if ts is not None:
                base.scale = ts
            if tr is not None:
                base.rotation = tr
    return base


def _sample_tracker(tracker: Tracker, t: float) -> tuple[float, float, float | None, float | None]:
    """Linearly interpolate a tracker's points at absolute time ``t``.

    Returns ``(x, y, scale_or_None, rotation_or_None)`` — scale and rotation
    are only filled when both bracketing points define them.
    """
    pts = tracker.points
    if t <= pts[0].t:
        return pts[0].x, pts[0].y, pts[0].scale, pts[0].rotation
    if t >= pts[-1].t:
        return pts[-1].x, pts[-1].y, pts[-1].scale, pts[-1].rotation
    for i in range(len(pts) - 1):
        a, b = pts[i], pts[i + 1]
        if a.t <= t <= b.t:
            span = b.t - a.t
            u = 0.0 if span <= 0 else (t - a.t) / span
            x = a.x + (b.x - a.x) * u
            y = a.y + (b.y - a.y) * u
            s = (
                a.scale + (b.scale - a.scale) * u
                if (a.scale is not None and b.scale is not None)
                else None
            )
            r = (
                a.rotation + (b.rotation - a.rotation) * u
                if (a.rotation is not None and b.rotation is not None)
                else None
            )
            return x, y, s, r
    return pts[-1].x, pts[-1].y, pts[-1].scale, pts[-1].rotation


def _apply_property(base: Transform, prop: str, v: Any) -> None:
    if prop == "position" and isinstance(v, list) and len(v) >= 2:
        base.position = [float(v[0]), float(v[1])]
    elif prop == "position_x":
        base.position = [float(v), base.position[1]]
    elif prop == "position_y":
        base.position = [base.position[0], float(v)]
    elif prop == "position_z":
        base.position_z = float(v)
    elif prop == "scale":
        base.scale = max(1e-3, float(v))
    elif prop == "rotation":
        base.rotation = float(v)
    elif prop == "rotation_x":
        base.rotation_x = float(v)
    elif prop == "rotation_y":
        base.rotation_y = float(v)
    elif prop == "opacity":
        base.opacity = max(0.0, min(1.0, float(v)))


# ── Font resolution (extracted to .timeline.fonts) ───────────────────────────

from demodsl.effects.timeline.fonts import (  # noqa: E402
    EMOJI_RENDER_SIZE,
    _font_candidates,
    _hex_to_rgba,
    _load_font,
    _load_font_cached,
    contains_emoji,
    load_emoji_font,
)

# ── Per-layer rasterization ──────────────────────────────────────────────────


def _render_text_sprite(layer: TextLayer) -> Image.Image:
    # Color-emoji path: rasterize with the system emoji font at its native
    # size, then scale down to the requested font_size. Apple Color Emoji only
    # renders at a fixed set of sizes via Pillow.
    if contains_emoji(layer.content):
        emoji_font = load_emoji_font()
        if emoji_font is not None:
            dummy = Image.new("RGBA", (1, 1), (0, 0, 0, 0))
            d0 = ImageDraw.Draw(dummy)
            bb = d0.textbbox((0, 0), layer.content, font=emoji_font, embedded_color=True)
            ew = max(1, bb[2] - bb[0])
            eh = max(1, bb[3] - bb[1])
            pad = 8
            big = Image.new("RGBA", (ew + pad * 2, eh + pad * 2), (0, 0, 0, 0))
            ImageDraw.Draw(big).text(
                (pad - bb[0], pad - bb[1]),
                layer.content,
                font=emoji_font,
                embedded_color=True,
            )
            scale = layer.font_size / EMOJI_RENDER_SIZE
            tw = max(1, int(round(big.width * scale)))
            th = max(1, int(round(big.height * scale)))
            return big.resize((tw, th), Image.LANCZOS)
        # No emoji font available → fall through to regular rendering
        # (will show tofu boxes, but at least won't crash).

    font = _load_font(layer.font_family, layer.font_weight, layer.font_size)
    # Measure
    dummy = Image.new("RGBA", (1, 1), (0, 0, 0, 0))
    draw = ImageDraw.Draw(dummy)
    bbox = draw.textbbox((0, 0), layer.content, font=font, stroke_width=layer.stroke_width or 0)
    w = max(1, bbox[2] - bbox[0])
    h = max(1, bbox[3] - bbox[1])
    pad = (layer.stroke_width or 0) + 4
    img = Image.new("RGBA", (w + pad * 2, h + pad * 2), (0, 0, 0, 0))
    d = ImageDraw.Draw(img)
    stroke_rgba = _hex_to_rgba(layer.stroke_color) if layer.stroke_color else None
    d.text(
        (pad - bbox[0], pad - bbox[1]),
        layer.content,
        font=font,
        fill=_hex_to_rgba(layer.color),
        stroke_width=layer.stroke_width or 0,
        stroke_fill=stroke_rgba,
    )
    return img


# ── Phase 8: 3D camera projection ────────────────────────────────────────────


@dataclass
class _CameraState:
    cx: float
    cy: float
    cz: float
    focal: float


def _eval_camera(cam: Camera3D, t: float) -> _CameraState:
    """Resolve camera position + focal length at absolute time ``t``."""
    cx = _sample_kfs(cam.animate_position_x, t, cam.position[0])
    cy = _sample_kfs(cam.animate_position_y, t, cam.position[1])
    cz = _sample_kfs(cam.animate_position_z, t, cam.position[2])
    focal = max(1.0, _sample_kfs(cam.animate_focal_length, t, cam.focal_length))
    return _CameraState(cx=cx, cy=cy, cz=cz, focal=focal)


def _project_transform(tr: Transform, cam: _CameraState) -> tuple[Transform, float]:
    """Project a resolved Transform through ``cam``. Returns (new_tr, depth).

    depth = layer_z - cam_z. If depth <= near-clip, opacity is zeroed.
    """
    near_clip = 1.0
    depth = float(tr.position_z) - cam.cz
    if depth <= near_clip:
        # Behind / on the camera plane → cull by zeroing opacity.
        out = tr.model_copy()
        out.opacity = 0.0
        return out, depth
    persp = cam.focal / depth
    new_x = cam.cx + (tr.position[0] - cam.cx) * persp
    new_y = cam.cy + (tr.position[1] - cam.cy) * persp
    out = tr.model_copy()
    out.position = [new_x, new_y]
    out.scale = tr.scale * persp
    return out, depth


# ── Phase 10: per-layer 3D rotation (stylized "card flip" / tilt) ────────────

#: Fallback pin-hole distance used to warp a tilted layer when the timeline
#: has no ``camera_3d`` (so ``rotation_x``/``rotation_y`` still look sane).
_DEFAULT_3D_PERSPECTIVE = 1200.0


def _find_perspective_coeffs(
    dest: list[tuple[float, float]], src: list[tuple[float, float]]
) -> list[float]:
    """Backwards-compatible alias — the solver now lives in ``timeline.vector``."""
    return _vec.find_perspective_coeffs(dest, src)


def _apply_3d_tilt(
    sprite: Image.Image, rot_x_deg: float, rot_y_deg: float, distance: float
) -> Image.Image:
    """Warp ``sprite`` as if it were a flat card tilted in 3D and viewed
    through a pin-hole camera ``distance`` pixels away — the AE "3D layer"
    look, available on any layer without needing a scene ``camera_3d``.

    Positive ``rot_x`` tips the top edge away from the camera; positive
    ``rot_y`` tips the right edge away (a left-to-right card flip). A subtle
    brightness falloff is applied as the face turns away, so the tilt reads
    as a lit 3D surface rather than a flat image being squashed.
    """
    w, h = sprite.size
    if w <= 0 or h <= 0 or (abs(rot_x_deg) < 1e-3 and abs(rot_y_deg) < 1e-3):
        return sprite
    rx = math.radians(rot_x_deg)
    ry = math.radians(rot_y_deg)

    # Stylized directional shading: darken as the face's normal turns away
    # from a camera-aligned light. Clamped so it never goes fully black.
    facing = math.cos(rx) * math.cos(ry)
    brightness = max(0.35, facing)
    if brightness < 0.999:
        r, g, b, a = sprite.split()
        r = r.point(lambda v: int(v * brightness))
        g = g.point(lambda v: int(v * brightness))
        b = b.point(lambda v: int(v * brightness))
        sprite = Image.merge("RGBA", (r, g, b, a))

    hw, hh = w / 2.0, h / 2.0
    corners = [(-hw, -hh, 0.0), (hw, -hh, 0.0), (hw, hh, 0.0), (-hw, hh, 0.0)]
    projected: list[tuple[float, float]] = []
    for x, y, z in corners:
        y1 = y * math.cos(rx) - z * math.sin(rx)
        z1 = y * math.sin(rx) + z * math.cos(rx)
        x2 = x * math.cos(ry) + z1 * math.sin(ry)
        z2 = -x * math.sin(ry) + z1 * math.cos(ry)
        p = distance / max(1.0, distance + z2)
        projected.append((x2 * p, y1 * p))

    xs = [p[0] for p in projected]
    ys = [p[1] for p in projected]
    min_x, min_y = min(xs), min(ys)
    out_w = max(1, int(math.ceil(max(xs) - min_x)))
    out_h = max(1, int(math.ceil(max(ys) - min_y)))
    dest_quad = [(px - min_x, py - min_y) for px, py in projected]
    src_quad = [(0.0, 0.0), (float(w), 0.0), (float(w), float(h)), (0.0, float(h))]
    coeffs = _find_perspective_coeffs(dest_quad, src_quad)
    return sprite.transform(
        (out_w, out_h),
        Image.PERSPECTIVE,
        coeffs,
        resample=Image.BICUBIC,
        fillcolor=(0, 0, 0, 0),
    )


def _render_animated_text_sprite(layer: TextLayer, layer_time: float) -> Image.Image:
    """Render text char-by-char, applying the per-character animator at
    ``layer_time`` (layer-local seconds). Returns a single RGBA sprite with
    enough padding to absorb per-char offsets/scales/rotations.
    """
    anim = layer.animator
    assert anim is not None  # caller guarantees this
    font = _load_font(layer.font_family, layer.font_weight, layer.font_size)
    chars = list(layer.content)
    n = len(chars)
    if n == 0:
        return Image.new("RGBA", (1, 1), (0, 0, 0, 0))

    # Measure advances + per-char bbox
    advances: list[float] = []
    bboxes: list[tuple[int, int, int, int]] = []
    for c in chars:
        bb = font.getbbox(c)
        bboxes.append(bb)
        try:
            adv = float(font.getlength(c))
        except Exception:  # pragma: no cover — bitmap fonts
            adv = float(bb[2] - bb[0])
        advances.append(adv + anim.letter_spacing)
    total_w = sum(advances)

    # Generous padding so per-char offset_y / scale / rotation never clip.
    pad_x = max(layer.font_size * 2, 80)
    pad_y = max(layer.font_size * 2, 80)
    canvas_w = int(total_w + pad_x * 2)
    canvas_h = int(layer.font_size * 3 + pad_y * 2)
    out = Image.new("RGBA", (canvas_w, canvas_h), (0, 0, 0, 0))

    origin_y = float(pad_y)  # shared text-draw origin (PIL "la" anchor)
    cursor_x = float(pad_x)
    stroke_rgba = _hex_to_rgba(layer.stroke_color) if layer.stroke_color else None
    fill_rgba = _hex_to_rgba(layer.color)

    for i, c in enumerate(chars):
        idx = (n - 1 - i) if anim.reverse_order else i
        char_t = layer_time - idx * anim.char_delay
        ox = _sample_kfs(anim.offset_x, char_t, 0.0)
        oy = _sample_kfs(anim.offset_y, char_t, 0.0)
        sc = _sample_kfs(anim.scale, char_t, 1.0)
        rot = _sample_kfs(anim.rotation, char_t, 0.0)
        op = max(0.0, min(1.0, _sample_kfs(anim.opacity, char_t, 1.0)))

        bb = bboxes[i]
        ch_w = max(1, bb[2] - bb[0])
        ch_h = max(1, bb[3] - bb[1])
        cpad = (layer.stroke_width or 0) + 4
        ci = Image.new("RGBA", (ch_w + cpad * 2, ch_h + cpad * 2), (0, 0, 0, 0))
        d = ImageDraw.Draw(ci)
        d.text(
            (cpad - bb[0], cpad - bb[1]),
            c,
            font=font,
            fill=fill_rgba,
            stroke_width=layer.stroke_width or 0,
            stroke_fill=stroke_rgba,
        )

        # Apply per-char scale → rotation → opacity (about glyph centre).
        if abs(sc - 1.0) > 1e-3:
            sw = max(1, int(ci.width * sc))
            sh = max(1, int(ci.height * sc))
            ci = ci.resize((sw, sh), Image.LANCZOS)
        if abs(rot) > 1e-3:
            ci = ci.rotate(-rot, resample=Image.BICUBIC, expand=True)
        if op < 0.999:
            a = ci.split()[-1].point(lambda v: int(v * op))
            ci.putalpha(a)

        # Anchor the (possibly resized/rotated) tile at the glyph's ink centre
        # in the un-animated layout. Using the glyph's own bearings (bb[0]/bb[1])
        # keeps every char on the shared baseline — centring on each char's own
        # height instead would lift descenders (q, p, g) off the baseline.
        anchor_cx = cursor_x + bb[0] + ch_w / 2.0 + ox
        anchor_cy = origin_y + bb[1] + ch_h / 2.0 + oy
        px = int(anchor_cx - ci.width / 2.0)
        py = int(anchor_cy - ci.height / 2.0)
        out.alpha_composite(ci, (px, py))
        cursor_x += advances[i]

    return out


def _shape_is_dynamic(layer: ShapeLayer) -> bool:
    """True when the shape's geometry or fill changes over time."""
    if layer.corner_radius_kfs or layer.inner_radius_kfs or layer.expand_kfs:
        return True
    g = layer.gradient
    if g is not None and (g.angle_kfs or g.offset_kfs or any(s.at_kfs for s in g.stops)):
        return True
    return False


def _build_gradient(
    size: tuple[int, int],
    grad: Gradient,
    layer_time: float,
) -> Image.Image:
    """Rasterise a linear/radial gradient over ``size`` as an opaque RGB image."""
    w, h = size
    angle = _sample_kfs(grad.angle_kfs, layer_time, grad.angle)
    offset = _sample_kfs(grad.offset_kfs, layer_time, grad.offset)
    if grad.type == "linear":
        a = math.radians(angle)
        ux, uy = math.cos(a), math.sin(a)
        xs = np.arange(w, dtype=np.float32)[None, :] - w / 2.0
        ys = np.arange(h, dtype=np.float32)[:, None] - h / 2.0
        proj = xs * ux + ys * uy
        span = (abs(ux) * w + abs(uy) * h) or 1.0
        u = proj / span + 0.5
    else:
        cx, cy = grad.center[0] * w, grad.center[1] * h
        xs = np.arange(w, dtype=np.float32)[None, :] - cx
        ys = np.arange(h, dtype=np.float32)[:, None] - cy
        reach = (
            max(
                math.hypot(cx, cy),
                math.hypot(w - cx, cy),
                math.hypot(cx, h - cy),
                math.hypot(w - cx, h - cy),
            )
            or 1.0
        )
        u = np.hypot(xs, ys) / reach
    u = np.clip(u + offset, 0.0, 1.0)
    stops = sorted(
        (
            (max(0.0, min(1.0, _sample_kfs(s.at_kfs, layer_time, s.at))), _hex_to_rgba(s.color))
            for s in grad.stops
        ),
        key=lambda s: s[0],
    )
    positions = np.array([s[0] for s in stops], dtype=np.float32)
    channels = [
        np.interp(u, positions, np.array([s[1][c] for s in stops], dtype=np.float32))
        for c in range(3)
    ]
    rgb = np.stack(channels, axis=-1)
    return Image.fromarray(np.clip(rgb, 0, 255).astype(np.uint8), "RGB")


def _shape_silhouette(
    layer: ShapeLayer,
    size: tuple[int, int],
    pad: int,
    corner: float,
    inner: float,
) -> Image.Image:
    """8-bit silhouette of the shape, drawn inside the padded sprite box."""
    mask = Image.new("L", size, 0)
    d = ImageDraw.Draw(mask)
    w, h = float(layer.width), float(layer.height)
    box = (pad, pad, pad + int(w), pad + int(h))
    if layer.shape == "rectangle":
        if corner > 0:
            d.rounded_rectangle(box, radius=int(corner), fill=255)
        else:
            d.rectangle(box, fill=255)
    elif layer.shape == "ellipse":
        d.ellipse(box, fill=255)
    elif layer.shape == "polygon":
        d.polygon(
            _vec.polygon_points(pad + w / 2, pad + h / 2, w / 2, h / 2, layer.sides),
            fill=255,
        )
    elif layer.shape == "star":
        d.polygon(
            _vec.star_points(pad + w / 2, pad + h / 2, w / 2, h / 2, layer.sides, inner),
            fill=255,
        )
    else:  # path
        subpaths = _vec.fit_points(_vec.parse_svg_path(layer.path or ""), w, h)
        for pts, _closed in subpaths:
            if len(pts) >= 3:
                d.polygon([(x + pad, y + pad) for x, y in pts], fill=255)
    return mask


def _morph(mask: Image.Image, amount: float) -> Image.Image:
    """Dilate (amount > 0) or erode (amount < 0) an 8-bit silhouette."""
    k = min(25, max(1, int(round(abs(amount))) * 2 + 1))
    if k < 3:
        return mask
    return mask.filter(ImageFilter.MaxFilter(k) if amount > 0 else ImageFilter.MinFilter(k))


def _render_shape_sprite(layer: ShapeLayer, layer_time: float = 0.0) -> Image.Image:
    corner = _sample_kfs(layer.corner_radius_kfs, layer_time, layer.corner_radius)
    inner = _sample_kfs(layer.inner_radius_kfs, layer_time, layer.inner_radius)
    expand = _sample_kfs(layer.expand_kfs, layer_time, layer.expand)
    sw = int(layer.stroke_width)
    pad = sw + int(math.ceil(abs(expand))) + 2
    size = (int(layer.width) + pad * 2, int(layer.height) + pad * 2)
    fill = _hex_to_rgba(layer.fill) if layer.fill else None
    stroke = _hex_to_rgba(layer.stroke) if layer.stroke else None

    simple = (
        layer.shape in ("rectangle", "ellipse") and layer.gradient is None and abs(expand) < 0.5
    )
    if simple:
        # Preserve the original (crisper) Pillow drawing path for plain boxes.
        img = Image.new("RGBA", size, (0, 0, 0, 0))
        d = ImageDraw.Draw(img)
        box = (pad, pad, pad + int(layer.width), pad + int(layer.height))
        if layer.shape == "rectangle":
            if corner > 0:
                d.rounded_rectangle(box, radius=int(corner), fill=fill, outline=stroke, width=sw)
            else:
                d.rectangle(box, fill=fill, outline=stroke, width=sw)
        else:
            d.ellipse(box, fill=fill, outline=stroke, width=sw)
        return img

    mask = _morph(_shape_silhouette(layer, size, pad, corner, inner), expand)
    img = Image.new("RGBA", size, (0, 0, 0, 0))
    if layer.gradient is not None:
        body = _build_gradient(size, layer.gradient, layer_time).convert("RGBA")
        body.putalpha(mask)
        img = body
    elif fill is not None:
        body = Image.new("RGBA", size, (fill[0], fill[1], fill[2], 0))
        body.putalpha(ImageChops.multiply(mask, Image.new("L", size, fill[3])))
        img = body
    if stroke is not None and sw > 0:
        # Stroke = silhouette minus its erosion, so it works on any geometry.
        ring = ImageChops.subtract(mask, _morph(mask, -sw))
        stroke_img = Image.new("RGBA", size, (stroke[0], stroke[1], stroke[2], 0))
        stroke_img.putalpha(ImageChops.multiply(ring, Image.new("L", size, stroke[3])))
        img = Image.alpha_composite(img, stroke_img)
    return img


def _render_image_sprite(layer: ImageLayer, base_dir: Path) -> Image.Image:
    path = Path(layer.src)
    if not path.is_absolute():
        path = base_dir / path
    img = Image.open(path).convert("RGBA")
    if layer.width or layer.height:
        target_w = int(layer.width) if layer.width else img.width
        target_h = int(layer.height) if layer.height else img.height
        img = img.resize((target_w, target_h), Image.LANCZOS)
    return img


# ── Fractal noise (FBM) ──────────────────────────────────────────────────────


_FRACTAL_NOISE_CACHE: dict[tuple, Image.Image] = {}
_FRACTAL_OCTAVE_CACHE: dict[tuple, np.ndarray] = {}


def _fractal_octave_tile(
    seed: int,
    octave: int,
    grid_w: int,
    grid_h: int,
    up_w: int,
    up_h: int,
) -> np.ndarray:
    """Generate (and cache) the bilinear-upsampled random grid for one
    FBM octave. The expensive bilinear upscale runs ONCE per layer key —
    per-frame flow then only re-crops a window.
    """
    key = (seed, octave, grid_w, grid_h, up_w, up_h)
    cached = _FRACTAL_OCTAVE_CACHE.get(key)
    if cached is not None:
        return cached
    # Deterministic per-octave RNG so each octave has uncorrelated noise.
    rng = np.random.default_rng(seed * 1009 + octave * 7919 + 1)
    grid = rng.random(size=(grid_h, grid_w)).astype(np.float32)
    up = (
        np.asarray(
            Image.fromarray((grid * 255).astype(np.uint8), mode="L").resize(
                (up_w, up_h), Image.BILINEAR
            ),
            dtype=np.float32,
        )
        / 255.0
    )
    _FRACTAL_OCTAVE_CACHE[key] = up
    return up


def _render_fractal_noise_sprite(
    layer: FractalNoiseLayer,
    layer_time: float = 0.0,
) -> Image.Image:
    """FBM = sum of N upsampled random grids (value noise). Cheap, smooth,
    fully numpy/PIL — no extra deps. Cached when ``flow_speed == 0``;
    per-frame flow path reuses pre-upscaled octave tiles and only re-crops.
    """
    w, h = int(layer.width), int(layer.height)
    key = (
        layer.seed,
        w,
        h,
        layer.octaves,
        layer.scale,
        layer.persistence,
        layer.lacunarity,
        layer.color_low,
        layer.color_high,
        layer.contrast,
        layer.brightness,
        layer.ridge,
    )
    if layer.flow_speed == 0.0 and key in _FRACTAL_NOISE_CACHE:
        return _FRACTAL_NOISE_CACHE[key]

    field = np.zeros((h, w), dtype=np.float32)
    amplitude = 1.0
    norm = 0.0
    freq = 1.0 / max(layer.scale, 1e-3)
    # Per-frame flow offset (in pixels of the upscaled octave-0 tile).
    flow_px = layer.flow_speed * layer_time
    # When flow > 0, oversize the upscale so cropping with the offset stays
    # in bounds — the oversize is independent of time so cache is reused.
    overshoot = max(64, int(layer.flow_speed * 60.0 + 64)) if layer.flow_speed > 0.0 else 0
    for o in range(layer.octaves):
        grid_w = max(2, int(math.ceil(w * freq)) + 3)
        grid_h = max(2, int(math.ceil(h * freq)) + 3)
        up_w = int(grid_w / freq) + overshoot
        up_h = int(grid_h / freq) + overshoot
        big = _fractal_octave_tile(layer.seed, o, grid_w, grid_h, up_w, up_h)
        bh, bw = big.shape
        if bw > w and bh > h:
            ox = int(flow_px) % (bw - w) if (bw - w) > 0 else 0
            oy = int(flow_px * 0.7) % (bh - h) if (bh - h) > 0 else 0
            tile = big[oy : oy + h, ox : ox + w]
        else:
            tile = big[:h, :w]
        if tile.shape != (h, w):
            tile = (
                np.asarray(
                    Image.fromarray((tile * 255).astype(np.uint8), mode="L").resize(
                        (w, h), Image.BILINEAR
                    ),
                    dtype=np.float32,
                )
                / 255.0
            )
        field += tile * amplitude
        norm += amplitude
        amplitude *= layer.persistence
        freq *= layer.lacunarity
    field /= max(norm, 1e-6)

    if layer.ridge:
        field = 1.0 - np.abs(2.0 * field - 1.0)

    field = (field - 0.5) * layer.contrast + 0.5 + layer.brightness
    np.clip(field, 0.0, 1.0, out=field)

    c_low = np.array(_hex_to_rgba(layer.color_low), dtype=np.float32)
    c_high = np.array(_hex_to_rgba(layer.color_high), dtype=np.float32)
    t_field = field[:, :, None]
    rgba = c_low * (1.0 - t_field) + c_high * t_field
    out = Image.fromarray(rgba.astype(np.uint8), mode="RGBA")

    if layer.flow_speed == 0.0:
        _FRACTAL_NOISE_CACHE[key] = out
    return out


# ── SaaS B2B toolkit ─────────────────────────────────────────────────────────


def _render_counter_text_sprite(layer: TextLayer, layer_time: float) -> Image.Image:
    """Render a ``TextLayer`` whose ``content`` is overridden each frame by
    its ``counter`` (eased interpolation, formatted via ``counter.format``).
    """
    c = layer.counter
    assert c is not None
    elapsed = layer_time - c.start
    if elapsed <= 0.0:
        u = 0.0
    elif elapsed >= c.duration:
        u = 1.0
    else:
        u = _ease(elapsed / c.duration, c.ease)
    value = c.from_value + (c.to_value - c.from_value) * u
    try:
        rendered = c.format.format(value=value)
    except (KeyError, IndexError, ValueError):
        rendered = str(value)
    # Render with the same code path as the static text sprite.
    mutated = layer.model_copy(update={"content": rendered, "counter": None})
    return _render_text_sprite(mutated)


def _render_drop_shadow(
    sp: Image.Image,
    x: int,
    y: int,
    ds: DropShadow,
) -> tuple[Image.Image, int, int]:
    """Build a shadow tile from the sprite's alpha and return ``(img, x, y)``.

    The returned tile is sized to accommodate the spread + blur radius so the
    shadow doesn't clip. Caller composites it at the returned coordinates
    using a ``normal`` blend BEFORE drawing the sprite itself.
    """
    pad = int(math.ceil(ds.blur + ds.spread)) + 2
    w, h = sp.width + pad * 2, sp.height + pad * 2
    silhouette = Image.new("L", (w, h), 0)
    silhouette.paste(sp.split()[-1], (pad, pad))
    # Dilate by spread (CSS-style) using a MaxFilter — odd-size only.
    if ds.spread > 0:
        s = max(1, int(round(ds.spread)) * 2 + 1)
        silhouette = silhouette.filter(ImageFilter.MaxFilter(s))
    if ds.blur > 0:
        silhouette = silhouette.filter(ImageFilter.GaussianBlur(ds.blur))
    # Multiply by opacity.
    if ds.opacity < 0.999:
        silhouette = silhouette.point(lambda v: int(v * ds.opacity))
    # Tint: solid colour where silhouette > 0.
    r, g, b, _ = _hex_to_rgba(ds.color)
    tile = Image.new("RGBA", (w, h), (r, g, b, 0))
    tile.putalpha(silhouette)
    return tile, x - pad + int(ds.offset_x), y - pad + int(ds.offset_y)


def _polyline_lengths(pts: list[list[float]], closed: bool) -> tuple[list[float], float]:
    """Return per-segment lengths and the total perimeter.

    Cached per ``(id(pts), closed)`` so the O(n) scan only happens once per
    PolylineLayer per render — not once per frame.
    """
    cached = _POLYLINE_LENGTH_CACHE.get((id(pts), closed))
    if cached is not None:
        return cached
    lens: list[float] = []
    for i in range(len(pts) - 1):
        dx = pts[i + 1][0] - pts[i][0]
        dy = pts[i + 1][1] - pts[i][1]
        lens.append(math.hypot(dx, dy))
    if closed and len(pts) >= 2:
        dx = pts[0][0] - pts[-1][0]
        dy = pts[0][1] - pts[-1][1]
        lens.append(math.hypot(dx, dy))
    result = (lens, sum(lens) or 1e-6)
    _POLYLINE_LENGTH_CACHE[(id(pts), closed)] = result
    return result


# Cache keyed by id of the points list — entries are invalidated by
# ``_reset_per_render_caches`` at the start of each composite_timeline call.
_POLYLINE_LENGTH_CACHE: dict[tuple[int, bool], tuple[list[float], float]] = {}
_POLYLINE_BUFFER_CACHE: dict[str, Image.Image] = {}


def _reset_per_render_caches() -> None:
    """Clear per-render caches. Called at the start of ``composite_timeline``."""
    _POLYLINE_LENGTH_CACHE.clear()
    _POLYLINE_BUFFER_CACHE.clear()
    _MOTION_PATH_CACHE.clear()


def _draw_trimmed_polyline(
    draw: ImageDraw.ImageDraw,
    pts: list[list[float]],
    closed: bool,
    color: tuple[int, int, int, int],
    width: float,
    t0: float,
    t1: float,
    line_cap: str,
    lengths: tuple[list[float], float] | None = None,
) -> None:
    """Paint segments of the polyline corresponding to arc-length [t0, t1]
    (both in 0..1). Round caps are emulated with circles at endpoints.

    ``lengths`` short-circuits the cached lookup — required for paths whose
    points are rebuilt every frame (zigzag / wiggle), where caching on
    ``id(pts)`` would be unsafe.
    """
    if t1 <= t0:
        return
    lens, total = lengths if lengths is not None else _polyline_lengths(pts, closed)
    a = max(0.0, t0) * total
    b = min(1.0, t1) * total
    n_pts = len(pts) + (1 if closed else 0)
    cum = 0.0
    w = max(1, int(round(width)))
    r = width / 2.0
    for i in range(len(lens)):
        seg_len = lens[i]
        s0, s1 = cum, cum + seg_len
        cum = s1
        if s1 <= a or s0 >= b or seg_len <= 1e-6:
            continue
        p_a = pts[i]
        p_b = pts[(i + 1) % n_pts] if (closed and i == len(pts) - 1) else pts[i + 1]
        local_a = max(0.0, (a - s0) / seg_len)
        local_b = min(1.0, (b - s0) / seg_len)
        x0 = p_a[0] + (p_b[0] - p_a[0]) * local_a
        y0 = p_a[1] + (p_b[1] - p_a[1]) * local_a
        x1 = p_a[0] + (p_b[0] - p_a[0]) * local_b
        y1 = p_a[1] + (p_b[1] - p_a[1]) * local_b
        draw.line([(x0, y0), (x1, y1)], fill=color, width=w)
        if line_cap == "round":
            for cx, cy in ((x0, y0), (x1, y1)):
                draw.ellipse(
                    [cx - r, cy - r, cx + r, cy + r],
                    fill=color,
                )


def _polyline_geometry(layer: PolylineLayer, layer_time: float) -> list[list[float]]:
    """Apply the path operators (Zig Zag, then Wiggle Paths) to the points."""
    pts: list[list[float]] = layer.points
    if layer.zigzag is not None:
        zz = layer.zigzag
        pts = _vec.apply_zigzag(pts, layer.closed, zz.amplitude, zz.wavelength, zz.smooth)
    if layer.wiggle_path is not None:
        wp = layer.wiggle_path
        pts = _vec.apply_wiggle(
            pts,
            layer.closed,
            wp.amplitude,
            wp.wavelength,
            wp.speed,
            wp.seed,
            wp.detail,
            layer_time,
        )
    return pts


def _render_polyline_sprite(
    layer: PolylineLayer,
    layer_time: float,
    canvas_size: tuple[int, int],
) -> Image.Image:
    """Render the polyline at ``layer_time`` into a canvas-sized RGBA tile.

    Trim values are sampled from the keyframe lists (falling back to the
    static fields). The sprite is canvas-aligned — the caller composites it
    at (0, 0) ignoring ``transform.position``.
    """
    t_start = _sample_kfs(layer.trim_start_kfs, layer_time, layer.trim_start)
    t_end = _sample_kfs(layer.trim_end_kfs, layer_time, layer.trim_end)
    t_offset = _sample_kfs(layer.trim_offset_kfs, layer_time, layer.trim_offset)
    t_start = max(0.0, min(1.0, t_start))
    t_end = max(0.0, min(1.0, t_end))
    if t_end < t_start:
        t_start, t_end = t_end, t_start
    # Buffer reuse: one RGBA canvas per layer-id, cleared between frames.
    buf = _POLYLINE_BUFFER_CACHE.get(layer.id)
    if buf is None or buf.size != canvas_size:
        buf = Image.new("RGBA", canvas_size, (0, 0, 0, 0))
        _POLYLINE_BUFFER_CACHE[layer.id] = buf
    else:
        # Reset to fully-transparent in-place (cheaper than allocating).
        buf.paste((0, 0, 0, 0), (0, 0, buf.size[0], buf.size[1]))
    img = buf
    if t_end - t_start <= 1e-6:
        return img
    draw = ImageDraw.Draw(img)
    dynamic = layer.zigzag is not None or layer.wiggle_path is not None
    pts = _polyline_geometry(layer, layer_time) if dynamic else layer.points
    lengths = _vec.cumulative_lengths(pts, layer.closed) if dynamic else None
    total_len = lengths[1] if lengths is not None else _polyline_lengths(pts, layer.closed)[1]
    # Optional area fill (under the visible portion). Renders ONCE, ignoring
    # trim — fills under the full chart for simplicity. Render before stroke.
    if layer.fill and layer.fill_baseline_y is not None and t_end >= 0.999:
        poly = [(p[0], p[1]) for p in pts]
        poly.append((pts[-1][0], float(layer.fill_baseline_y)))
        poly.append((pts[0][0], float(layer.fill_baseline_y)))
        draw.polygon(poly, fill=_hex_to_rgba(layer.fill))
    color = _hex_to_rgba(layer.stroke)
    windows = _vec.trim_windows(t_start, t_end, t_offset)
    if layer.dash:
        d_off = _sample_kfs(layer.dash_offset_kfs, layer_time, layer.dash_offset)
        windows = _vec.intersect_ranges(windows, _vec.dash_ranges(total_len, layer.dash, d_off))
    for a, b in windows:
        _draw_trimmed_polyline(
            draw,
            pts,
            layer.closed,
            color,
            layer.stroke_width,
            a,
            b,
            layer.line_cap,
            lengths=lengths,
        )
    return img


# ── Per-layer effect stack (blur / warps / grade / wipes) ────────────────────


def _fx_padding(fx: LayerFX, layer_time: float) -> int:
    """Extra margin the effect stack needs so nothing clips at the sprite edge."""
    pad = 0.0
    pad += _sample_kfs(fx.blur_kfs, layer_time, fx.blur) * 2.0
    pad += _sample_kfs(fx.chromatic_kfs, layer_time, fx.chromatic)
    if fx.wave is not None:
        pad += _sample_kfs(fx.wave.amplitude_kfs, layer_time, fx.wave.amplitude)
    if fx.displacement is not None:
        pad += max(abs(fx.displacement.amount_x), abs(fx.displacement.amount_y))
    if fx.directional_blur is not None:
        db = fx.directional_blur
        pad += _sample_kfs(db.length_kfs, layer_time, db.length) * 0.5
    if fx.radial_blur is not None:
        rb = fx.radial_blur
        pad += _sample_kfs(rb.amount_kfs, layer_time, rb.amount) * 0.5
    if fx.turbulence is not None:
        tb = fx.turbulence
        pad += _sample_kfs(tb.amount_kfs, layer_time, tb.amount)
    if fx.roughen_edges is not None:
        re_ = fx.roughen_edges
        pad += _sample_kfs(re_.amount_kfs, layer_time, re_.amount)
    pad += abs(_sample_kfs(fx.optics_compensation_kfs, layer_time, fx.optics_compensation))
    return int(math.ceil(pad)) + (2 if pad > 0 else 0)


def _apply_fx_stack(
    sprite: Image.Image,
    fx: LayerFX,
    layer_time: float,
    abs_time: float,
    *,
    map_provider: Any = None,
    include_reveal: bool = True,
    frame_index: int = 0,
) -> tuple[Image.Image, int]:
    """Run the per-layer effect stack in sprite space.

    Returns ``(image, pad)``; ``pad`` is the symmetric margin that was added
    so blurs/warps don't clip, and the caller must compensate its anchor by it.
    """
    pad = _fx_padding(fx, layer_time)
    img = sprite
    if pad:
        padded = Image.new("RGBA", (img.width + pad * 2, img.height + pad * 2), (0, 0, 0, 0))
        padded.paste(img, (pad, pad))
        img = padded

    # ── Geometry ────────────────────────────────────────────────────────
    if fx.corner_pin is not None:
        img = _fx.apply_corner_pin(img, fx.corner_pin.corners)
    optics = _sample_kfs(fx.optics_compensation_kfs, layer_time, fx.optics_compensation)
    img = _fx.apply_optics_compensation(img, optics)
    if fx.turbulence is not None:
        tb = fx.turbulence
        img = _fx.apply_turbulent_displace(
            img,
            _sample_kfs(tb.amount_kfs, layer_time, tb.amount),
            tb.scale,
            tb.complexity,
            tb.seed,
            tb.evolution_speed * layer_time,
        )
    if fx.displacement is not None and map_provider is not None:
        map_img = map_provider(fx.displacement.source)
        if map_img is not None:
            k = _sample_kfs(fx.displacement.amount_kfs, layer_time, 1.0)
            img = _fx.apply_displacement(
                img,
                map_img,
                fx.displacement.amount_x * k,
                fx.displacement.amount_y * k,
            )
    if fx.wave is not None:
        w = fx.wave
        img = _fx.apply_wave(
            img,
            _sample_kfs(w.amplitude_kfs, layer_time, w.amplitude),
            w.wavelength,
            w.speed,
            w.direction,
            layer_time,
        )
    if fx.bulge is not None:
        b = fx.bulge
        img = _fx.apply_bulge(
            img,
            (b.center[0], b.center[1]),
            b.radius,
            _sample_kfs(b.strength_kfs, layer_time, b.strength),
        )
    if fx.motion_tile is not None:
        mt = fx.motion_tile
        img = _fx.apply_motion_tile(
            img,
            mt.tile_width,
            mt.tile_height,
            _sample_kfs(mt.phase_kfs, layer_time, mt.phase),
            mt.mirror,
        )

    # ── Blur & sharpen ──────────────────────────────────────────────────
    img = _fx.apply_blur(img, _sample_kfs(fx.blur_kfs, layer_time, fx.blur))
    if fx.directional_blur is not None:
        db = fx.directional_blur
        img = _fx.apply_directional_blur(
            img, db.angle, _sample_kfs(db.length_kfs, layer_time, db.length)
        )
    if fx.radial_blur is not None:
        rb = fx.radial_blur
        img = _fx.apply_radial_blur(
            img,
            (rb.center[0], rb.center[1]),
            _sample_kfs(rb.amount_kfs, layer_time, rb.amount),
            rb.mode,
        )
    img = _fx.apply_sharpen(img, _sample_kfs(fx.sharpen_kfs, layer_time, fx.sharpen))

    # ── Quantisation ────────────────────────────────────────────────────
    img = _fx.apply_pixelate(img, _sample_kfs(fx.pixelate_kfs, layer_time, fx.pixelate))
    if fx.posterize is not None:
        img = _fx.apply_posterize(img, fx.posterize)
    threshold = _sample_kfs(fx.threshold_kfs, layer_time, fx.threshold or 0.0)
    if fx.threshold is not None or fx.threshold_kfs:
        img = _fx.apply_threshold(img, threshold)

    # ── Colour ──────────────────────────────────────────────────────────
    if fx.levels is not None:
        lv = fx.levels
        img = _fx.apply_levels(
            img,
            in_black=_sample_kfs(lv.in_black_kfs, layer_time, lv.in_black),
            in_white=_sample_kfs(lv.in_white_kfs, layer_time, lv.in_white),
            gamma=_sample_kfs(lv.gamma_kfs, layer_time, lv.gamma),
            out_black=lv.out_black,
            out_white=lv.out_white,
            channel=lv.channel,
        )
    if fx.curves is not None:
        cv = fx.curves
        per_channel = {
            name: [(p[0], p[1]) for p in pts]
            for name, pts in (("red", cv.red), ("green", cv.green), ("blue", cv.blue))
            if pts
        }
        img = _fx.apply_curves(
            img,
            [(p[0], p[1]) for p in cv.master] if cv.master else None,
            per_channel or None,
        )
    hue = _sample_kfs(fx.hue_rotate_kfs, layer_time, fx.hue_rotate)
    hue += fx.hue_cycle_speed * abs_time
    img = _fx.apply_color_grade(
        img,
        exposure=_sample_kfs(fx.exposure_kfs, layer_time, fx.exposure),
        contrast=_sample_kfs(fx.contrast_kfs, layer_time, fx.contrast),
        saturation=_sample_kfs(fx.saturation_kfs, layer_time, fx.saturation),
        hue_rotate=hue,
    )
    img = _fx.apply_vibrance(img, _sample_kfs(fx.vibrance_kfs, layer_time, fx.vibrance))
    if fx.tint is not None:
        tn = fx.tint
        img = _fx.apply_tint(
            img,
            _hex_to_rgba(tn.black_color)[:3],
            _hex_to_rgba(tn.white_color)[:3],
            _hex_to_rgba(tn.mid_color)[:3] if tn.mid_color else None,
            _sample_kfs(tn.amount_kfs, layer_time, tn.amount),
        )
    img = _fx.apply_invert(img, _sample_kfs(fx.invert_kfs, layer_time, fx.invert))

    # ── Stylise ─────────────────────────────────────────────────────────
    img = _fx.apply_find_edges(img, _sample_kfs(fx.find_edges_kfs, layer_time, fx.find_edges))
    if fx.grain is not None:
        gr = fx.grain
        img = _fx.apply_grain(
            img,
            _sample_kfs(gr.amount_kfs, layer_time, gr.amount),
            gr.size,
            gr.seed,
            frame_index if gr.animated else 0,
        )
    img = _fx.apply_chromatic(img, _sample_kfs(fx.chromatic_kfs, layer_time, fx.chromatic))
    if fx.roughen_edges is not None:
        re_ = fx.roughen_edges
        img = _fx.apply_roughen_edges(
            img,
            _sample_kfs(re_.amount_kfs, layer_time, re_.amount),
            re_.scale,
            re_.seed,
            re_.evolution_speed * layer_time,
        )

    if include_reveal and fx.reveal is not None:
        rv = fx.reveal
        elapsed = layer_time - rv.start
        u = 0.0 if elapsed <= 0 else min(1.0, elapsed / rv.duration)
        progress = _fx.reveal_progress(rv.from_progress, rv.to_progress, _ease(u, rv.ease))
        if rv.type == "gradient":
            wipe_map = map_provider(rv.map_source) if map_provider else None
            mask = (
                _fx.gradient_wipe_mask(img.size, wipe_map, progress, rv.softness, rv.invert)
                if wipe_map is not None
                else None
            )
        else:
            mask = _fx.build_reveal_mask(
                img.size,
                rv.type,
                progress,
                angle=rv.angle,
                feather=rv.feather,
                center=(rv.center[0], rv.center[1]),
                iris_shape=rv.iris_shape,
                bars=rv.bars,
                block_size=rv.block_size,
                seed=rv.seed,
                invert=rv.invert,
            )
        if mask is not None:
            img = _fx.multiply_alpha_mask(img, mask)
    return img, pad


def _apply_layer_style(
    sprite: Image.Image,
    style: LayerStyle,
    layer_time: float,
) -> tuple[Image.Image, int]:
    """Stroke / inner shadow / gradient overlay, applied after the fx stack."""
    img = sprite
    pad = 0
    if style.gradient_overlay is not None:
        go = style.gradient_overlay
        img = _fx.apply_gradient_overlay(
            img,
            _build_gradient(img.size, go.gradient, layer_time),
            go.opacity,
            go.blend,
        )
    if style.inner_shadow is not None:
        ish = style.inner_shadow
        img = _fx.apply_inner_shadow(
            img,
            _hex_to_rgba(ish.color)[:3],
            ish.opacity,
            ish.offset_x,
            ish.offset_y,
            ish.blur,
        )
    if style.stroke is not None:
        st = style.stroke
        img, stroke_pad = _fx.apply_outer_stroke(
            img,
            _hex_to_rgba(st.color)[:3],
            _sample_kfs(st.width_kfs, layer_time, st.width),
            st.opacity,
        )
        pad += stroke_pad
    return img, pad


def _render_glow_tile(
    sp: Image.Image,
    x: int,
    y: int,
    glow: Any,
    layer_time: float,
) -> tuple[Image.Image, int, int] | None:
    """Build the glow halo tile for an already-transformed sprite."""
    intensity = _sample_kfs(glow.intensity_kfs, layer_time, glow.intensity)
    if intensity <= 1e-3:
        return None
    tile, pad = _fx.apply_glow(
        sp,
        _hex_to_rgba(glow.color)[:3],
        glow.radius,
        intensity,
        glow.use_layer_color,
    )
    if pad == 0:
        return None
    return tile, x - pad, y - pad


def _apply_adjustment(
    canvas: Image.Image,
    layer: AdjustmentLayer,
    tr: Transform,
    layer_time: float,
    abs_time: float,
    map_provider: Any = None,
) -> Image.Image:
    """Apply an adjustment layer's fx stack to everything already composited."""
    graded = canvas
    if layer.fx is not None:
        graded, _pad = _apply_fx_stack(
            canvas,
            layer.fx,
            layer_time,
            abs_time,
            map_provider=map_provider,
            include_reveal=False,
            frame_index=int(round(abs_time * 30.0)),
        )
    if layer.darken > 0.0:
        dark = Image.new("RGBA", canvas.size, (0, 0, 0, 255))
        graded = Image.blend(graded.convert("RGBA"), dark, layer.darken)
    if graded.size != canvas.size:  # pragma: no cover - fx keeps the size
        graded = graded.resize(canvas.size, Image.LANCZOS)

    w, h = canvas.size
    if layer.shape == "full":
        region = Image.new("L", (w, h), 255)
    else:
        region = Image.new("L", (w, h), 0)
        d = ImageDraw.Draw(region)
        cx, cy = tr.position[0], tr.position[1]
        bw, bh = layer.width * tr.scale / 2.0, layer.height * tr.scale / 2.0
        box = [cx - bw, cy - bh, cx + bw, cy + bh]
        if layer.shape == "ellipse":
            d.ellipse(box, fill=255)
        elif layer.corner_radius > 0:
            d.rounded_rectangle(box, radius=int(layer.corner_radius), fill=255)
        else:
            d.rectangle(box, fill=255)
        if layer.feather > 0:
            region = region.filter(ImageFilter.GaussianBlur(layer.feather))
    if layer.invert:
        region = Image.eval(region, lambda v: 255 - v)
    if tr.opacity < 0.999:
        region = region.point(lambda v: int(v * max(0.0, min(1.0, tr.opacity))))
    return Image.composite(graded.convert("RGBA"), canvas, region)


def _apply_spotlight(
    canvas: Image.Image,
    layer: SpotlightLayer,
    tr: Transform,
) -> Image.Image:
    """Replace ``canvas`` with a blurred + darkened copy of itself, except
    inside a soft-feathered cut-out centred on ``tr.position``."""
    cw, ch = canvas.size
    cx, cy = tr.position
    w = layer.width * max(0.01, tr.scale)
    h = layer.height * max(0.01, tr.scale)
    box = (cx - w / 2.0, cy - h / 2.0, cx + w / 2.0, cy + h / 2.0)
    mask = Image.new("L", (cw, ch), 0)
    d = ImageDraw.Draw(mask)
    if layer.shape == "ellipse":
        d.ellipse(box, fill=255)
    else:
        if layer.corner_radius > 0:
            d.rounded_rectangle(
                box,
                radius=layer.corner_radius,
                fill=255,
            )
        else:
            d.rectangle(box, fill=255)
    if layer.feather > 0:
        mask = mask.filter(ImageFilter.GaussianBlur(layer.feather))
    bg = canvas
    if layer.blur > 0:
        bg = bg.filter(ImageFilter.GaussianBlur(layer.blur))
    if layer.darken > 0:
        bg_arr = np.asarray(bg, dtype=np.float32)
        bg_arr[..., :3] *= 1.0 - layer.darken
        bg = Image.fromarray(np.clip(bg_arr, 0, 255).astype(np.uint8), "RGBA")
    # Apply layer opacity to dim the whole effect (mix between original
    # canvas and the spotlit canvas).
    spotlit = Image.composite(canvas, bg, mask)
    if tr.opacity < 0.999:
        spotlit = Image.blend(canvas, spotlit, tr.opacity)
    return spotlit


# ── Particle simulation ──────────────────────────────────────────────────────


@dataclass
class _Particle:
    birth_t: float
    life: float
    x0: float
    y0: float
    vx: float
    vy: float
    size: float
    rot0: float
    rot_speed: float
    color_phase: float  # 0..1, used to pick per-particle hue variance


def _build_particles(em: ParticleEmitter, layer_duration: float) -> list[_Particle]:
    """Pre-compute the full particle list for an emitter, deterministically
    from ``em.seed``. Each particle has a birth time, lifetime and initial
    state — frame rendering just samples each particle's analytic trajectory.
    """
    rng = random.Random(em.seed)
    emit_dur = em.emit_duration if em.emit_duration is not None else layer_duration
    emit_dur = max(0.0, min(emit_dur, layer_duration))
    n_total = max(1, int(em.rate * emit_dur))
    parts: list[_Particle] = []
    for i in range(n_total):
        birth = (i + rng.random()) / em.rate
        if birth >= emit_dur:
            break
        life = rng.uniform(*em.lifetime)
        # Spawn offset within emitter shape
        if em.emitter_shape == "circle":
            r = math.sqrt(rng.random()) * (em.emitter_width / 2.0)
            theta = rng.uniform(0.0, 2.0 * math.pi)
            ox, oy = r * math.cos(theta), r * math.sin(theta)
        elif em.emitter_shape == "rectangle":
            ox = rng.uniform(-em.emitter_width / 2.0, em.emitter_width / 2.0)
            oy = rng.uniform(-em.emitter_height / 2.0, em.emitter_height / 2.0)
        else:  # point
            ox = oy = 0.0
        # Velocity (direction ± spread, speed range)
        ang_deg = em.direction + rng.uniform(-em.spread, em.spread)
        ang = math.radians(ang_deg)
        spd = rng.uniform(*em.speed)
        vx = math.cos(ang) * spd
        vy = math.sin(ang) * spd
        size = rng.uniform(*em.particle_size)
        rot0 = rng.uniform(0.0, 360.0)
        rot_spd = rng.uniform(*em.rotation_speed)
        parts.append(
            _Particle(
                birth_t=birth,
                life=life,
                x0=ox,
                y0=oy,
                vx=vx,
                vy=vy,
                size=size,
                rot0=rot0,
                rot_speed=rot_spd,
                color_phase=rng.random(),
            )
        )
    return parts


def _lerp_color(
    c0: tuple[int, int, int, int],
    c1: tuple[int, int, int, int],
    u: float,
) -> tuple[int, int, int, int]:
    u = max(0.0, min(1.0, u))
    return (
        int(c0[0] + (c1[0] - c0[0]) * u),
        int(c0[1] + (c1[1] - c0[1]) * u),
        int(c0[2] + (c1[2] - c0[2]) * u),
        int(c0[3] + (c1[3] - c0[3]) * u),
    )


def _draw_particle_shape(
    draw: ImageDraw.ImageDraw,
    shape: str,
    cx: float,
    cy: float,
    size: float,
    rotation: float,
    color: tuple[int, int, int, int],
) -> None:
    """Draw one particle directly onto ``draw``'s surface. ``size`` is the
    diameter / side length. Rotation only affects square/star."""
    half = size / 2.0
    if shape == "circle":
        draw.ellipse(
            (cx - half, cy - half, cx + half, cy + half),
            fill=color,
        )
        return
    if shape == "square":
        # Rotate 4 corners about (cx, cy).
        c = math.cos(math.radians(rotation))
        s = math.sin(math.radians(rotation))
        pts = []
        for dx, dy in ((-half, -half), (half, -half), (half, half), (-half, half)):
            pts.append((cx + dx * c - dy * s, cy + dx * s + dy * c))
        draw.polygon(pts, fill=color)
        return
    if shape == "star":
        # 5-pointed star
        pts = []
        for i in range(10):
            ang = math.radians(rotation - 90.0 + i * 36.0)
            r = half if (i % 2 == 0) else half * 0.45
            pts.append((cx + math.cos(ang) * r, cy + math.sin(ang) * r))
        draw.polygon(pts, fill=color)


def _render_particles_frame(
    em: ParticleEmitter,
    parts: list[_Particle],
    origin_xy: tuple[float, float],
    layer_time: float,
    canvas_size: tuple[int, int],
) -> Image.Image:
    """Build a canvas-sized RGBA frame containing all currently-alive
    particles for ``em`` at ``layer_time`` (seconds, layer-local).
    """
    cw, ch = canvas_size
    img = Image.new("RGBA", (cw, ch), (0, 0, 0, 0))
    draw = ImageDraw.Draw(img)
    ox, oy = origin_xy
    gx, gy = em.gravity
    c_start = _hex_to_rgba(em.color_start)
    c_end = _hex_to_rgba(em.color_end) if em.color_end else c_start

    for p in parts:
        age = layer_time - p.birth_t
        if age < 0.0 or age >= p.life:
            continue
        u = age / p.life  # 0..1
        # Analytic position with gravity
        x = ox + p.x0 + p.vx * age + 0.5 * gx * age * age
        y = oy + p.y0 + p.vy * age + 0.5 * gy * age * age
        if x < -200 or x > cw + 200 or y < -200 or y > ch + 200:
            continue
        size = p.size * (1.0 + (em.scale_end - 1.0) * u)
        if size < 0.5:
            continue
        opacity = em.opacity_start + (em.opacity_end - em.opacity_start) * u
        opacity = max(0.0, min(1.0, opacity))
        if opacity <= 0.005:
            continue
        col = _lerp_color(c_start, c_end, u)
        col = (col[0], col[1], col[2], int(col[3] * opacity))
        rot = p.rot0 + p.rot_speed * age
        _draw_particle_shape(
            draw,
            em.particle_shape,
            x,
            y,
            size,
            rot,
            col,
        )
    return img


def _render_sprite(layer: Layer, base_dir: Path) -> Image.Image | None:
    if isinstance(layer, TextLayer):
        if layer.animator is not None or layer.counter is not None:
            # Animated text & counters are built per-frame inside _compose_frame.
            return None
        sp = _render_text_sprite(layer)
    elif isinstance(layer, ShapeLayer):
        if _shape_is_dynamic(layer):
            # Animated geometry / gradient — rebuilt per-frame in _compose_frame.
            return None
        sp = _render_shape_sprite(layer)
    elif isinstance(layer, ImageLayer):
        sp = _render_image_sprite(layer, base_dir)
    elif isinstance(layer, FractalNoiseLayer):
        if layer.flow_speed > 0.0:
            # Animated — built per-frame inside _compose_frame.
            return None
        sp = _render_fractal_noise_sprite(layer, 0.0)
    elif isinstance(layer, ReactLayer):
        if layer.mode == "animated":
            # Per-frame sprite lookup happens in _compose_frame via react_frames.
            return None
        from demodsl.effects.react_renderer import render_static as _render_react_static

        sp = _render_react_static(
            layer.src,
            layer.props,
            int(layer.width),
            int(layer.height),
            css_path=layer.css,
            base_dir=base_dir,
            device_scale_factor=layer.device_scale_factor,
            wait_selector=layer.wait_selector,
            settle_ms=layer.settle_ms,
        )
    elif isinstance(layer, NullLayer):
        return None
    elif isinstance(layer, AdjustmentLayer):
        # Adjustment layers mutate the canvas below, no overlay sprite.
        return None
    elif isinstance(layer, PrecompLayer):
        # PrecompLayer sprites are rendered per-frame inside _compose_frame.
        return None
    elif isinstance(layer, ParticleEmitter):
        # Particles are simulated per-frame inside _compose_frame.
        return None
    elif isinstance(layer, SpotlightLayer):
        # Spotlights mutate the base canvas, no overlay sprite.
        return None
    elif isinstance(layer, PolylineLayer):
        # Polylines are rendered per-frame (trim animation).
        return None
    else:
        raise TypeError(f"Unknown layer type: {type(layer).__name__}")
    if layer.masks:
        sp = _apply_masks(sp, layer.masks)
    return sp


# ── Masks (extracted to .timeline.masks) ─────────────────────────────────────

# ── Blend modes (extracted to .timeline.blend) ───────────────────────────────
from demodsl.effects.timeline.blend import _blend, _blend_pixels  # noqa: E402, F401
from demodsl.effects.timeline.masks import _apply_masks  # noqa: E402

# ── Compositing per-frame ────────────────────────────────────────────────────


def _is_active(layer: Layer, t: float) -> bool:
    if t < layer.start:
        return False
    if layer.duration is not None and t > layer.start + layer.duration:
        return False
    return True


def _layer_transform_is_static(layer: Layer) -> bool:
    """True when the layer's transform never changes over time — i.e. no
    animators, no expressions, no tracker, no time_remap. Used to enable
    drop-shadow tile caching across frames.
    """
    if layer.animators or layer.expressions or layer.tracker is not None:
        return False
    if layer.time_remap is not None:
        return False
    if layer.motion_path is not None or layer.flip is not None or layer.repeater is not None:
        return False
    if layer.fx is not None or layer.layer_style is not None:
        return False
    # PrecompLayers, animated text, counters, polylines and particles all
    # produce dynamic sprites — their shadows can't be cached.
    if isinstance(layer, (PrecompLayer, ParticleEmitter, PolylineLayer)):
        return False
    if isinstance(layer, ShapeLayer) and _shape_is_dynamic(layer):
        return False
    if isinstance(layer, FractalNoiseLayer) and layer.flow_speed > 0.0:
        return False
    if isinstance(layer, ReactLayer) and layer.mode == "animated":
        return False
    if isinstance(layer, TextLayer) and (layer.animator is not None or layer.counter is not None):
        return False
    return True


def _compose_frame(
    base_frame: Image.Image,
    layers: list[Layer],
    sprites: dict[str, Image.Image | None],
    compiled: dict[str, dict[str, Any]],
    by_id: dict[str, Layer],
    t: float,
    *,
    duration: float,
    fps: float,
    matte_sources: set[str],
    hidden_sources: set[str] | None = None,
    precomp_renders: dict[str, _PrecompRender] | None = None,
    particle_systems: dict[str, list[_Particle]] | None = None,
    camera_3d: Camera3D | None = None,
    shadow_cache: dict[str, tuple[Image.Image, int, int]] | None = None,
    react_frames: dict[str, list[Image.Image]] | None = None,
) -> Image.Image:
    canvas = base_frame.convert("RGBA")
    canvas_size = canvas.size
    precomp_renders = precomp_renders or {}
    particle_systems = particle_systems or {}
    react_frames = react_frames or {}
    hidden_sources = hidden_sources or set()
    cam_state = _eval_camera(camera_3d, t) if camera_3d is not None else None
    # First pass: resolve transforms (including parent chains) for ALL layers.
    transforms: dict[str, Transform] = {}
    depths: dict[str, float] = {}

    def resolve(layer_id: str) -> Transform:
        if layer_id in transforms:
            return transforms[layer_id]
        layer = by_id[layer_id]
        parent_t = resolve(layer.parent) if layer.parent else None
        layer_dur = layer.duration if layer.duration is not None else duration
        tr = resolve_transform(
            layer,
            _local_time(layer, t),
            abs_time=t,
            duration=layer_dur,
            fps=fps,
            parent_transform=parent_t,
            compiled_exprs=compiled.get(layer.id),
            canvas_size=canvas_size,
        )
        transforms[layer_id] = tr
        return tr

    for layer in layers:
        resolve(layer.id)

    # Phase 8: project all transforms through the camera, and build a
    # back-to-front render order based on depth.
    render_layers: list[Layer] = list(layers)
    if cam_state is not None:
        for lid, tr in list(transforms.items()):
            proj, d = _project_transform(tr, cam_state)
            transforms[lid] = proj
            depths[lid] = d
        # Stable sort: deeper layers (farther) first; preserve YAML order on ties.
        order_index = {lid: i for i, lid in enumerate(by_id)}
        render_layers = sorted(
            layers,
            key=lambda L: (-depths.get(L.id, 0.0), order_index.get(L.id, 0)),
        )

    # Cache of placed sprites (sprite + top-left position) so track-mattes can
    # reuse the matte source's transformed sprite without re-rendering.
    placed_cache: dict[str, tuple[Image.Image, int, int]] = {}

    def _raw_sprite(layer: Layer, sub_t: float) -> Image.Image | None:
        """Untransformed sprite for ``layer`` at absolute time ``sub_t``."""
        local = _local_time(layer, sub_t)
        if isinstance(layer, PrecompLayer):
            pr = precomp_renders.get(layer.source)
            if pr is None:
                return None
            sprite = _render_precomp_frame(pr, local + layer.time_offset)
            disp_w = int(layer.width) if layer.width else pr.width
            disp_h = int(layer.height) if layer.height else pr.height
            if (disp_w, disp_h) != sprite.size:
                sprite = sprite.resize((disp_w, disp_h), Image.LANCZOS)
        elif isinstance(layer, TextLayer) and layer.animator is not None:
            sprite = _render_animated_text_sprite(layer, local)
        elif isinstance(layer, TextLayer) and layer.counter is not None:
            sprite = _render_counter_text_sprite(layer, local)
        elif isinstance(layer, ShapeLayer) and _shape_is_dynamic(layer):
            sprite = _render_shape_sprite(layer, local)
        elif isinstance(layer, FractalNoiseLayer) and layer.flow_speed > 0.0:
            sprite = _render_fractal_noise_sprite(layer, local)
        elif isinstance(layer, ReactLayer) and layer.mode == "animated":
            frames = react_frames.get(layer.id)
            if not frames:
                return None
            idx = max(0, min(len(frames) - 1, int(local * layer.capture_fps)))
            sprite = frames[idx]
        else:
            # Static sprites already went through _apply_masks at build time.
            return sprites.get(layer.id)
        return _apply_masks(sprite, layer.masks) if layer.masks else sprite

    def _map_provider(source_id: str) -> Image.Image | None:
        src = by_id.get(source_id)
        return None if src is None else _raw_sprite(src, t)

    def _resolve_transform_at(layer_id: str, sub_t: float) -> Transform:
        target = by_id[layer_id]
        parent_t = _resolve_transform_at(target.parent, sub_t) if target.parent else None
        layer_dur = target.duration if target.duration is not None else duration
        tr = resolve_transform(
            target,
            _local_time(target, sub_t),
            abs_time=sub_t,
            duration=layer_dur,
            fps=fps,
            parent_transform=parent_t,
            compiled_exprs=compiled.get(target.id),
            canvas_size=canvas_size,
        )
        if camera_3d is not None:
            sub_cam = _eval_camera(camera_3d, sub_t)
            tr, _ = _project_transform(tr, sub_cam)
        return tr

    def _dof_radius(tr: Transform, sub_t: float) -> float:
        """Defocus radius from the layer's distance to the camera focal plane."""
        if camera_3d is None or camera_3d.depth_of_field is None:
            return 0.0
        dof = camera_3d.depth_of_field
        focus = _sample_kfs(dof.focus_z_kfs, sub_t, dof.focus_z)
        return min(dof.max_blur, abs(tr.position_z - focus) / 100.0 * dof.aperture)

    def _render_layer_at(
        layer: Layer,
        sub_t: float,
        post_transform: Any = None,
    ) -> tuple[Image.Image, int, int] | None:
        """Build the sprite tile ``(sp, x, y)`` for ``layer`` at ``sub_t`` — no
        caching, parent chain re-resolved. Shared by the normal draw path,
        motion blur, echo trails and the repeater (which rewrites the resolved
        Transform of each copy through ``post_transform``)."""
        source = layer
        if layer.flip is not None and layer.flip.back:
            _, shows_back = _flip_state(layer, _local_time(layer, sub_t))
            if shows_back:
                source = by_id.get(layer.flip.back, layer)
        sprite = _raw_sprite(source, sub_t)
        if sprite is None:
            return None
        tr = _resolve_transform_at(layer.id, sub_t)
        if post_transform is not None:
            tr = post_transform(tr)
        if tr.opacity <= 0.001:
            return None
        base_w, base_h = sprite.size
        pad = 0
        if layer.fx is not None:
            sprite, pad = _apply_fx_stack(
                sprite,
                layer.fx,
                _local_time(layer, sub_t),
                sub_t,
                map_provider=_map_provider,
                frame_index=int(round(sub_t * fps)),
            )
        if layer.layer_style is not None:
            sprite, style_pad = _apply_layer_style(
                sprite, layer.layer_style, _local_time(layer, sub_t)
            )
            pad += style_pad
        dof_r = _dof_radius(tr, sub_t)
        if dof_r > 0.3:
            extra = int(math.ceil(dof_r * 2))
            grown = Image.new(
                "RGBA",
                (sprite.width + extra * 2, sprite.height + extra * 2),
                (0, 0, 0, 0),
            )
            grown.paste(sprite, (extra, extra))
            sprite = grown.filter(ImageFilter.GaussianBlur(dof_r))
            pad += extra
        ax, ay = layer.transform.anchor
        if pad:
            # Keep the anchor pinned to the same content pixel after padding.
            ax = (ax * base_w + pad) / max(base_w + 2 * pad, 1)
            ay = (ay * base_h + pad) / max(base_h + 2 * pad, 1)
        if abs(tr.scale - 1.0) > 1e-3:
            sw = max(1, int(sprite.width * tr.scale))
            sh = max(1, int(sprite.height * tr.scale))
            sp = sprite.resize((sw, sh), Image.LANCZOS)
        else:
            sp = sprite.copy()
        if abs(tr.rotation_x) > 1e-3 or abs(tr.rotation_y) > 1e-3:
            persp_distance = (
                _eval_camera(camera_3d, sub_t).focal
                if camera_3d is not None
                else _DEFAULT_3D_PERSPECTIVE
            )
            sp = _apply_3d_tilt(sp, tr.rotation_x, tr.rotation_y, persp_distance)
        if abs(tr.rotation) > 1e-3:
            sp = sp.rotate(-tr.rotation, resample=Image.BICUBIC, expand=True)
        if tr.opacity < 0.999:
            alpha = sp.split()[-1].point(lambda a: int(a * tr.opacity))
            sp.putalpha(alpha)
        x = int(tr.position[0] - sp.width * ax)
        y = int(tr.position[1] - sp.height * ay)
        return sp, x, y

    def place_sprite(layer: Layer) -> tuple[Image.Image, int, int] | None:
        if layer.id in placed_cache:
            return placed_cache[layer.id]
        placed = _render_layer_at(layer, t)
        if placed is None:
            return None
        placed_cache[layer.id] = placed
        return placed

    def _repeater_tiles(layer: Layer, rep: Repeater) -> list[tuple[Image.Image, int, int]]:
        """Render the repeater's copies, compounding the transform delta."""
        tiles: list[tuple[Image.Image, int, int]] = []
        order = range(rep.copies)
        if rep.order == "backward":
            order = reversed(order)
        for k in order:

            def _mod(tr: Transform, k: int = k) -> Transform:
                out = tr.model_copy()
                px = tr.position[0] + rep.offset_position[0] * k
                py = tr.position[1] + rep.offset_position[1] * k
                if abs(rep.radial) > 1e-6 or rep.radius > 0.0:
                    cx, cy = rep.center or (tr.position[0], tr.position[1] - rep.radius)
                    angle = math.radians(rep.radial * k)
                    vx, vy = px - cx, py - cy
                    px = cx + vx * math.cos(angle) - vy * math.sin(angle)
                    py = cy + vx * math.sin(angle) + vy * math.cos(angle)
                out.position = [px, py]
                out.rotation = tr.rotation + rep.offset_rotation * k + rep.radial * k
                out.scale = max(1e-3, tr.scale * (rep.offset_scale**k))
                out.opacity = tr.opacity * (rep.offset_opacity**k)
                return out

            placed = _render_layer_at(layer, t - rep.offset_time * k, post_transform=_mod)
            if placed is not None:
                tiles.append(placed)
        return tiles

    def _render_motion_blurred(layer: Layer, mb: MotionBlur) -> Image.Image | None:
        """Average N sub-samples across the shutter window → canvas-sized RGBA."""
        n = mb.samples
        shutter_s = (mb.shutter_angle / 360.0) / max(fps, 1e-3)
        cw, ch = canvas.size
        acc = np.zeros((ch, cw, 4), dtype=np.float32)
        contributed = 0
        for i in range(n):
            # Centre window on `t`. With angle=180 → samples span half a frame.
            sub_t = t + ((i + 0.5) / n - 0.5) * shutter_s
            placed = _render_layer_at(layer, sub_t)
            if placed is None:
                continue
            sp, x, y = placed
            tile = Image.new("RGBA", (cw, ch), (0, 0, 0, 0))
            tile.paste(sp, (x, y), sp)
            acc += np.asarray(tile, dtype=np.float32)
            contributed += 1
        if contributed == 0:
            return None
        acc /= n  # divide by total samples (not just contributors) → correct partial visibility
        return Image.fromarray(np.clip(acc, 0, 255).astype(np.uint8), "RGBA")

    for layer in render_layers:
        if not _is_active(layer, t):
            continue
        if layer.id in matte_sources:
            # Source used as matte for another layer → don't render visually.
            place_sprite(layer)  # still cache it for matte usage
            continue
        if layer.id in hidden_sources:
            # Back face of a card flip / displacement map → never drawn alone.
            continue
        if isinstance(layer, AdjustmentLayer):
            canvas = _apply_adjustment(
                canvas,
                layer,
                transforms[layer.id],
                _local_time(layer, t),
                t,
                map_provider=_map_provider,
            )
            continue
        if isinstance(layer, SpotlightLayer):
            tr = transforms[layer.id]
            canvas = _apply_spotlight(canvas, layer, tr)
            continue
        if isinstance(layer, PolylineLayer):
            tr = transforms[layer.id]
            if tr.opacity <= 0.001:
                continue
            poly_img = _render_polyline_sprite(layer, _local_time(layer, t), canvas.size)
            if layer.fx is not None:
                poly_img, _pad = _apply_fx_stack(
                    poly_img,
                    layer.fx,
                    _local_time(layer, t),
                    t,
                    map_provider=_map_provider,
                    frame_index=int(round(t * fps)),
                )
            if layer.layer_style is not None:
                poly_img, _pad = _apply_layer_style(
                    poly_img, layer.layer_style, _local_time(layer, t)
                )
            if poly_img.size != canvas.size:
                # The polyline tile is canvas-aligned: crop the fx padding back
                # off instead of shifting the whole overlay.
                dx = (poly_img.width - canvas.size[0]) // 2
                dy = (poly_img.height - canvas.size[1]) // 2
                poly_img = poly_img.crop((dx, dy, dx + canvas.size[0], dy + canvas.size[1]))
            if tr.opacity < 0.999:
                alpha = poly_img.split()[-1].point(
                    lambda v: int(v * max(0.0, min(1.0, tr.opacity)))
                )
                poly_img.putalpha(alpha)
            if layer.drop_shadow is not None:
                shadow_tile, sx, sy = _render_drop_shadow(
                    poly_img,
                    0,
                    0,
                    layer.drop_shadow,
                )
                _blend(canvas, shadow_tile, sx, sy, "normal")
            if layer.fx is not None and layer.fx.glow is not None:
                halo = _render_glow_tile(poly_img, 0, 0, layer.fx.glow, _local_time(layer, t))
                if halo is not None:
                    _blend(canvas, halo[0], halo[1], halo[2], "screen")
            _blend(canvas, poly_img, 0, 0, layer.blend_mode)
            continue
        if isinstance(layer, ParticleEmitter):
            parts = particle_systems.get(layer.id)
            if not parts:
                continue
            # Emitter origin = resolved transform position (parenting works).
            tr = transforms[layer.id]
            origin = (float(tr.position[0]), float(tr.position[1]))
            particles_img = _render_particles_frame(
                layer,
                parts,
                origin,
                _local_time(layer, t),
                canvas.size,
            )
            if tr.opacity < 0.999:
                alpha = particles_img.split()[-1].point(
                    lambda v: int(v * max(0.0, min(1.0, tr.opacity)))
                )
                particles_img.putalpha(alpha)
            _blend(canvas, particles_img, 0, 0, layer.blend_mode)
            continue
        if layer.motion_blur is not None and not isinstance(layer, NullLayer):
            blurred = _render_motion_blurred(layer, layer.motion_blur)
            if blurred is not None:
                if layer.drop_shadow is not None:
                    shadow_tile, sx, sy = _render_drop_shadow(
                        blurred,
                        0,
                        0,
                        layer.drop_shadow,
                    )
                    _blend(canvas, shadow_tile, sx, sy, "normal")
                _blend(canvas, blurred, 0, 0, layer.blend_mode)
            continue
        if layer.fx is not None and layer.fx.echo is not None:
            # Ghost trails: older samples first, so the newest sits on top.
            ec = layer.fx.echo
            for k in range(ec.count, 0, -1):
                ghost = _render_layer_at(layer, t - ec.delay * k)
                if ghost is None:
                    continue
                gsp, gx, gy = ghost
                fade = ec.decay**k
                gsp = gsp.copy()
                gsp.putalpha(gsp.split()[-1].point(lambda a, f=fade: int(a * f)))
                if abs(ec.scale_decay - 1.0) > 1e-3:
                    factor = ec.scale_decay**k
                    nw = max(1, int(gsp.width * factor))
                    nh = max(1, int(gsp.height * factor))
                    gx += (gsp.width - nw) // 2
                    gy += (gsp.height - nh) // 2
                    gsp = gsp.resize((nw, nh), Image.LANCZOS)
                _blend(canvas, gsp, gx, gy, layer.blend_mode)
        if layer.repeater is not None:
            for rsp, rx, ry in _repeater_tiles(layer, layer.repeater):
                if layer.fx is not None and layer.fx.glow is not None:
                    halo = _render_glow_tile(rsp, rx, ry, layer.fx.glow, _local_time(layer, t))
                    if halo is not None:
                        _blend(canvas, halo[0], halo[1], halo[2], "screen")
                _blend(canvas, rsp, rx, ry, layer.blend_mode)
            continue
        placed = place_sprite(layer)
        if placed is None:
            continue
        sp, x, y = placed
        # Apply track matte: combine our alpha with the matte source.
        if layer.track_matte is not None:
            src_placed = place_sprite(by_id[layer.track_matte.source])
            if src_placed is not None:
                sp = _apply_track_matte(sp, x, y, src_placed, layer.track_matte.mode)
        if layer.drop_shadow is not None:
            cache_key = (
                layer.id
                if (shadow_cache is not None and _layer_transform_is_static(layer))
                else None
            )
            if cache_key is not None and cache_key in shadow_cache:
                shadow_tile, sx, sy = shadow_cache[cache_key]
            else:
                shadow_tile, sx, sy = _render_drop_shadow(
                    sp,
                    x,
                    y,
                    layer.drop_shadow,
                )
                if cache_key is not None:
                    shadow_cache[cache_key] = (shadow_tile, sx, sy)
            _blend(canvas, shadow_tile, sx, sy, "normal")
        if layer.fx is not None and layer.fx.glow is not None:
            halo = _render_glow_tile(sp, x, y, layer.fx.glow, _local_time(layer, t))
            if halo is not None:
                _blend(canvas, halo[0], halo[1], halo[2], "screen")
        _blend(canvas, sp, x, y, layer.blend_mode)
    return canvas


def _apply_track_matte(
    sprite: Image.Image,
    x: int,
    y: int,
    matte_placed: tuple[Image.Image, int, int],
    mode: str,
) -> Image.Image:
    """Multiply ``sprite``'s alpha by the matte source's alpha (or luma)
    aligned to the canvas. ``mode`` is one of ``alpha``, ``alpha-inverted``,
    ``luma``, ``luma-inverted``."""
    matte_img, mx, my = matte_placed
    w, h = sprite.size
    # Build a mask in canvas-aligned coordinates, then crop to the sprite rect.
    matte_full = Image.new("L", (w, h), 0)
    # Compute overlap between matte (placed at mx,my of size matte_img.size)
    # and sprite (placed at x,y of size w,h).
    ox0 = max(x, mx)
    oy0 = max(y, my)
    ox1 = min(x + w, mx + matte_img.width)
    oy1 = min(y + h, my + matte_img.height)
    if ox0 < ox1 and oy0 < oy1:
        if mode.startswith("alpha"):
            src = matte_img.split()[-1]
        else:  # luma
            src = matte_img.convert("L")
        crop = src.crop((ox0 - mx, oy0 - my, ox1 - mx, oy1 - my))
        if mode.endswith("inverted"):
            crop = Image.eval(crop, lambda v: 255 - v)
        matte_full.paste(crop, (ox0 - x, oy0 - y))
    else:
        # No overlap: result fully masked out (unless inverted → fully kept).
        if mode.endswith("inverted"):
            matte_full = Image.new("L", (w, h), 255)
    out = sprite.copy()
    new_alpha = ImageChops.multiply(sprite.split()[-1], matte_full)
    out.putalpha(new_alpha)
    return out


# ── Pre-compositions (nested timelines) ──────────────────────────────────────


class _PrecompRender:
    """Mutable state used to render a precomp's frames on demand.

    A precomp is a self-contained sub-composition (layers + their static
    sprites + compiled expressions + matte sources + size + fps + duration).
    Sibling precomps share the same ``_PrecompRender`` mapping so a precomp
    can reference another precomp recursively.
    """

    __slots__ = (
        "name",
        "width",
        "height",
        "fps",
        "duration",
        "layers",
        "sprites",
        "compiled",
        "by_id",
        "matte_sources",
        "hidden_sources",
        "frame_cache",
        "particle_systems",
        "_global_renders",
    )

    def __init__(
        self,
        name: str,
        precomp: Precomp,
        base_dir: Path,
    ) -> None:
        self.name = name
        self.width = precomp.width
        self.height = precomp.height
        self.fps = precomp.fps
        self.duration = precomp.duration
        self.layers: list[Layer] = list(precomp.layers)
        self.sprites: dict[str, Image.Image | None] = {
            layer.id: _render_sprite(layer, base_dir) for layer in self.layers
        }
        self.compiled: dict[str, dict[str, Any]] = {}
        for layer in self.layers:
            if layer.expressions:
                self.compiled[layer.id] = {
                    prop: compile_expression(src) for prop, src in layer.expressions.items()
                }
        self.by_id: dict[str, Layer] = {layer.id: layer for layer in self.layers}
        self.matte_sources: set[str] = {
            layer.track_matte.source for layer in self.layers if layer.track_matte is not None
        }
        self.hidden_sources: set[str] = set()
        for layer in self.layers:
            if layer.flip is not None and layer.flip.back:
                self.hidden_sources.add(layer.flip.back)
            if layer.fx is not None and layer.fx.displacement is not None:
                self.hidden_sources.add(layer.fx.displacement.source)
            if layer.fx is not None and layer.fx.reveal is not None and layer.fx.reveal.map_source:
                self.hidden_sources.add(layer.fx.reveal.map_source)
        # Cache rendered RGBA frames keyed by the precomp's quantised frame
        # index so neighbouring parent-frame samples hit the same precomp frame.
        self.frame_cache: dict[int, Image.Image] = {}
        # Pre-built particle lists for any ParticleEmitter layers inside.
        self.particle_systems: dict[str, list[_Particle]] = {
            layer.id: _build_particles(
                layer,
                layer.duration if layer.duration is not None else precomp.duration,
            )
            for layer in self.layers
            if isinstance(layer, ParticleEmitter)
        }
        # Filled in by ``_build_precomp_renders`` so nested precomps resolve.
        self._global_renders: dict[str, _PrecompRender] | None = None


def _build_precomp_renders(
    precomps: dict[str, Precomp], base_dir: Path
) -> dict[str, _PrecompRender]:
    renders = {name: _PrecompRender(name, pc, base_dir) for name, pc in precomps.items()}
    # Cross-link so nested ``PrecompLayer`` inside a precomp can resolve to
    # other precomps via ``_render_precomp_frame``.
    for pr in renders.values():
        pr._global_renders = renders  # type: ignore[attr-defined]
    return renders


def _render_precomp_frame(pr: _PrecompRender, t_local: float) -> Image.Image:
    """Render the precomp's RGBA frame at the given LOCAL time. Frames are
    cached at the precomp's native fps so multiple parent frames hitting the
    same precomp frame reuse the same composite.
    """
    # Hold the last frame once beyond the precomp's declared duration.
    t_clamped = max(0.0, min(t_local, pr.duration))
    frame_idx = int(round(t_clamped * pr.fps))
    if frame_idx in pr.frame_cache:
        return pr.frame_cache[frame_idx]
    t_q = frame_idx / float(pr.fps) if pr.fps > 0 else t_clamped
    base = Image.new("RGBA", (pr.width, pr.height), (0, 0, 0, 0))
    # Note: precomps cannot reference other precomps via this same dict here.
    # Recursion is supported by passing the SAME global ``precomp_renders``
    # at call sites — handled in ``_compose_frame`` via the parameter passed
    # to ``composite_timeline``. Inside a precomp's own render we rely on
    # the outer ``precomp_renders`` being threaded; for simplicity we re-use
    # the local frame_cache only. Nested precomp references inside a precomp
    # are resolved by the same global lookup attached to ``pr``.
    composed = _compose_frame(
        base,
        pr.layers,
        pr.sprites,
        pr.compiled,
        pr.by_id,
        t_q,
        duration=pr.duration,
        fps=float(pr.fps),
        matte_sources=pr.matte_sources,
        hidden_sources=pr.hidden_sources,
        precomp_renders=pr._global_renders,
        particle_systems=pr.particle_systems,
    )
    # Keep cache bounded so very long animations don't OOM.
    if len(pr.frame_cache) > 600:  # ~20 s at 30 fps
        pr.frame_cache.clear()
    pr.frame_cache[frame_idx] = composed
    return composed


def _probe_video(path: Path) -> dict[str, Any]:
    """Return ``{width, height, fps, duration, has_audio}`` for ``path`` using ffprobe."""
    ffprobe = shutil.which("ffprobe") or "ffprobe"
    cmd = [
        ffprobe,
        "-v",
        "error",
        "-print_format",
        "json",
        "-show_streams",
        "-show_format",
        str(path),
    ]
    out = subprocess.run(cmd, check=True, capture_output=True, text=True).stdout
    data = json.loads(out)
    v_stream = next(s for s in data["streams"] if s.get("codec_type") == "video")
    a_stream = next((s for s in data["streams"] if s.get("codec_type") == "audio"), None)
    num, den = (v_stream.get("r_frame_rate") or "30/1").split("/")
    fps = float(num) / float(den) if float(den) else 30.0
    duration = float(data["format"].get("duration") or v_stream.get("duration") or 0.0)
    return {
        "width": int(v_stream["width"]),
        "height": int(v_stream["height"]),
        "fps": fps,
        "duration": duration,
        "has_audio": a_stream is not None,
    }


# ── Phase 9: data-driven bindings ────────────────────────────────────────────


def _resolve_json_path(data: Any, path: str) -> Any:
    """Walk a dot/index path through nested JSON.

    Supports ``a.b.c`` and ``a[0].b[2]``. Raises ``KeyError`` if missing.
    """
    cur = data
    # Tokenise on '.' first, then peel off '[N]' suffixes.
    for raw in path.split("."):
        # Pull a leading name (may be empty when path starts with [N])
        name, _, rest = raw.partition("[")
        if name:
            if not isinstance(cur, dict) or name not in cur:
                raise KeyError(f"Missing key '{name}' in data path '{path}'.")
            cur = cur[name]
        if rest:
            # rest looks like "0].b[1]" — re-prepend the '[' we split on.
            chunk = "[" + rest
            while chunk.startswith("["):
                end = chunk.index("]")
                idx = int(chunk[1:end])
                if not isinstance(cur, list) or idx >= len(cur):
                    raise KeyError(f"Bad index [{idx}] in data path '{path}'.")
                cur = cur[idx]
                chunk = chunk[end + 1 :]
                if chunk.startswith("."):
                    chunk = chunk[1:]
                    # remaining chunk is a key – fall through to outer loop
                    if chunk:
                        cur = _resolve_json_path(cur, chunk)
                        chunk = ""
    return cur


_NUMERIC_TARGETS = {
    "position_x",
    "position_y",
    "position_z",
    "scale",
    "rotation",
    "rotation_x",
    "rotation_y",
    "opacity",
}


def _apply_data_bindings_inplace(timeline: Timeline, base_dir: Path) -> None:
    """Mutate ``timeline`` layers by resolving each ``DataBinding``.

    - ``content`` bindings rewrite ``TextLayer.content`` with the formatted
      scalar.
    - Numeric scalar bindings replace the static transform field.
    - Time-series bindings (``time_key`` + ``value_key``) append a
      synthetic ``PropertyTrack`` animator on the target property.
    """
    cache: dict[Path, Any] = {}
    # Cap JSON data files at 10 MiB to bound memory + parse time.
    _MAX_JSON_BYTES = 10 * 1024 * 1024
    base_resolved = base_dir.resolve()

    def _load(src: str) -> Any:
        p = (base_dir / src).resolve() if not Path(src).is_absolute() else Path(src).resolve()
        # Reject paths that escape ``base_dir`` via ``..`` traversal when
        # ``src`` is relative. Absolute paths from the YAML author are
        # honoured (the YAML is trusted input, but a relative escape is
        # almost always a mistake or attack).
        if not Path(src).is_absolute():
            try:
                p.relative_to(base_resolved)
            except ValueError as exc:
                raise ValueError(
                    f"data_binding source '{src}' escapes base_dir '{base_resolved}'"
                ) from exc
        if p not in cache:
            size = p.stat().st_size
            if size > _MAX_JSON_BYTES:
                raise ValueError(
                    f"data_binding source '{src}' is too large ({size} > {_MAX_JSON_BYTES} bytes)."
                )
            cache[p] = json.loads(p.read_text(encoding="utf-8"))
        return cache[p]

    def _process_layer(layer: Layer) -> None:
        if not getattr(layer, "data_bindings", None):
            return
        for binding in layer.data_bindings:
            try:
                data = _load(binding.source)
                value = _resolve_json_path(data, binding.path)
            except (OSError, KeyError, ValueError, json.JSONDecodeError) as exc:
                logger.warning(
                    "data_binding on '%s' (%s/%s) failed: %s",
                    layer.id,
                    binding.source,
                    binding.path,
                    exc,
                )
                continue

            # Time-series mode: build a synthetic animator.
            if binding.time_key and binding.value_key and isinstance(value, list):
                if binding.target == "content":
                    logger.warning(
                        "data_binding on '%s' targets 'content' but provided "
                        "a time-series; ignoring.",
                        layer.id,
                    )
                    continue
                kfs: list[Keyframe] = []
                for item in value:
                    try:
                        kfs.append(
                            Keyframe(
                                t=float(item[binding.time_key]),
                                v=float(item[binding.value_key]),
                                ease="ease-in-out",
                            )
                        )
                    except (KeyError, TypeError, ValueError) as exc:
                        logger.warning(
                            "skipping malformed time-series item on '%s': %s",
                            layer.id,
                            exc,
                        )
                if not kfs:
                    continue
                # Replace any existing animator targeting the same property.
                layer.animators = [a for a in layer.animators if a.property != binding.target]
                layer.animators.append(
                    PropertyTrack(
                        property=binding.target,
                        keyframes=kfs,
                    )
                )
                continue

            # Scalar mode.
            if binding.target == "content":
                if not isinstance(layer, TextLayer):
                    logger.warning(
                        "data_binding 'content' only valid on text layers (got %s for '%s')",
                        type(layer).__name__,
                        layer.id,
                    )
                    continue
                try:
                    layer.content = binding.format.format(value=value)
                except (KeyError, IndexError, ValueError) as exc:
                    logger.warning(
                        "format '%s' failed on '%s': %s",
                        binding.format,
                        layer.id,
                        exc,
                    )
            elif binding.target in _NUMERIC_TARGETS:
                try:
                    num = float(value)
                except (TypeError, ValueError):
                    logger.warning(
                        "non-numeric value for '%s' on '%s': %r",
                        binding.target,
                        layer.id,
                        value,
                    )
                    continue
                if binding.target == "position_x":
                    layer.transform.position = [num, layer.transform.position[1]]
                elif binding.target == "position_y":
                    layer.transform.position = [layer.transform.position[0], num]
                elif binding.target == "position_z":
                    layer.transform.position_z = num
                elif binding.target == "scale":
                    layer.transform.scale = max(1e-3, num)
                elif binding.target == "rotation":
                    layer.transform.rotation = num
                elif binding.target == "rotation_x":
                    layer.transform.rotation_x = num
                elif binding.target == "rotation_y":
                    layer.transform.rotation_y = num
                elif binding.target == "opacity":
                    layer.transform.opacity = max(0.0, min(1.0, num))

    for layer in timeline.layers:
        _process_layer(layer)
    for pc in timeline.precomps.values():
        for layer in pc.layers:
            _process_layer(layer)


def composite_timeline(
    input_video: Path,
    output_video: Path,
    timeline: Timeline,
    *,
    base_dir: Path | None = None,
) -> Path:
    """Composite ``timeline`` on top of ``input_video`` and write to
    ``output_video``. Returns ``output_video`` on success.

    Implementation: streams RGB frames from ffmpeg → PIL compositing →
    streams encoded frames back to ffmpeg. No MoviePy.
    """
    base_dir = base_dir or Path.cwd()
    # Reset per-render caches (polyline lengths, polyline buffers) so cross-
    # render id() collisions never leak stale geometry.
    _reset_per_render_caches()
    # Work on a deep copy: _apply_data_bindings_inplace mutates ``content`` and
    # transform tracks; we never want to leak that mutation back to the caller.
    timeline = timeline.model_copy(deep=True)
    # Phase 9: resolve all data bindings before rasterising sprites — text
    # ``content`` substitutions must happen before the static sprite is baked.
    _apply_data_bindings_inplace(timeline, base_dir)
    sprites: dict[str, Image.Image | None] = {
        layer.id: _render_sprite(layer, base_dir) for layer in timeline.layers
    }
    compiled: dict[str, dict[str, Any]] = {}
    for layer in timeline.layers:
        if layer.expressions:
            compiled[layer.id] = {
                prop: compile_expression(src) for prop, src in layer.expressions.items()
            }
    by_id = {layer.id: layer for layer in timeline.layers}
    matte_sources = {
        layer.track_matte.source for layer in timeline.layers if layer.track_matte is not None
    }
    # Layers that only exist to feed another one (card-flip back face,
    # displacement map) are never drawn on their own.
    hidden_sources: set[str] = set()
    for layer in timeline.layers:
        if layer.flip is not None and layer.flip.back:
            hidden_sources.add(layer.flip.back)
        if layer.fx is not None and layer.fx.displacement is not None:
            hidden_sources.add(layer.fx.displacement.source)
        if layer.fx is not None and layer.fx.reveal is not None and layer.fx.reveal.map_source:
            hidden_sources.add(layer.fx.reveal.map_source)
    precomp_renders = _build_precomp_renders(timeline.precomps, base_dir)

    info = _probe_video(input_video)
    width, height = info["width"], info["height"]
    src_fps = info["fps"] or 30.0
    duration = info["duration"]
    has_audio = info["has_audio"]
    frame_bytes = width * height * 3

    # Pre-build particle lists for top-level ParticleEmitter layers.
    particle_systems: dict[str, list[_Particle]] = {
        layer.id: _build_particles(
            layer,
            layer.duration if layer.duration is not None else duration,
        )
        for layer in timeline.layers
        if isinstance(layer, ParticleEmitter)
    }

    # Pre-render animated ReactLayer sprite sequences (one Playwright session
    # per layer; results cached on disk + in memory by react_renderer).
    react_frames: dict[str, list[Image.Image]] = {}
    for layer in timeline.layers:
        if isinstance(layer, ReactLayer) and layer.mode == "animated":
            from demodsl.effects.react_renderer import render_animated as _render_react_animated

            dur = layer.duration if layer.duration is not None else duration
            logger.info(
                "Pre-rendering animated ReactLayer '%s' (%.1fs @ %d fps)",
                layer.id,
                dur,
                layer.capture_fps,
            )
            react_frames[layer.id] = _render_react_animated(
                layer.src,
                layer.props,
                int(layer.width),
                int(layer.height),
                duration=dur,
                fps=layer.capture_fps,
                css_path=layer.css,
                base_dir=base_dir,
                device_scale_factor=layer.device_scale_factor,
                wait_selector=layer.wait_selector,
                settle_ms=layer.settle_ms,
            )

    ffmpeg = shutil.which("ffmpeg") or "ffmpeg"
    # No-audio temp output (we'll mux audio back at the end if needed).
    video_tmp = output_video.with_suffix(".video.tmp.mp4")

    decode_cmd = [
        ffmpeg,
        "-v",
        "error",
        "-i",
        str(input_video),
        "-f",
        "rawvideo",
        "-pix_fmt",
        "rgb24",
        "-an",
        "-",
    ]
    encode_cmd = [
        ffmpeg,
        "-v",
        "error",
        "-y",
        "-f",
        "rawvideo",
        "-pix_fmt",
        "rgb24",
        "-s",
        f"{width}x{height}",
        "-r",
        f"{src_fps}",
        "-i",
        "-",
        "-c:v",
        "libx264",
        "-preset",
        "medium",
        "-pix_fmt",
        "yuv420p",
        "-threads",
        str(os.cpu_count() or 4),
        str(video_tmp),
    ]

    decoder = subprocess.Popen(decode_cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    encoder = subprocess.Popen(encode_cmd, stdin=subprocess.PIPE, stderr=subprocess.PIPE)
    assert decoder.stdout is not None and encoder.stdin is not None

    frame_idx = 0
    progress_step = max(1, int(src_fps * 5))  # log every ~5 s of video
    shadow_cache: dict[str, tuple[Image.Image, int, int]] = {}
    try:
        while True:
            buf = decoder.stdout.read(frame_bytes)
            if not buf or len(buf) < frame_bytes:
                break
            t = frame_idx / src_fps
            arr = np.frombuffer(buf, dtype=np.uint8).reshape((height, width, 3))
            base = Image.fromarray(arr).convert("RGBA")
            composed = _compose_frame(
                base,
                list(timeline.layers),
                sprites,
                compiled,
                by_id,
                t,
                duration=duration,
                fps=src_fps,
                matte_sources=matte_sources,
                hidden_sources=hidden_sources,
                precomp_renders=precomp_renders,
                particle_systems=particle_systems,
                camera_3d=timeline.camera_3d,
                shadow_cache=shadow_cache,
                react_frames=react_frames,
            ).convert("RGB")
            encoder.stdin.write(np.asarray(composed, dtype=np.uint8).tobytes())
            frame_idx += 1
            if frame_idx % progress_step == 0:
                logger.info(
                    "composite_timeline: %d frames (%.1fs of %.1fs)",
                    frame_idx,
                    frame_idx / src_fps,
                    duration,
                )
    finally:
        try:
            encoder.stdin.close()
        except BrokenPipeError:
            pass
        dec_rc = decoder.wait()
        enc_rc = encoder.wait()
        if dec_rc not in (0, None):
            err = decoder.stderr.read().decode("utf-8", errors="replace") if decoder.stderr else ""
            raise RuntimeError(f"ffmpeg decoder failed (rc={dec_rc}): {err}")
        if enc_rc != 0:
            err = encoder.stderr.read().decode("utf-8", errors="replace") if encoder.stderr else ""
            raise RuntimeError(f"ffmpeg encoder failed (rc={enc_rc}): {err}")

    # Mux source audio back in if present, otherwise just rename.
    if has_audio:
        mux_tmp = output_video.with_suffix(".mux.tmp.mp4")
        mux_cmd = [
            ffmpeg,
            "-v",
            "error",
            "-y",
            "-i",
            str(video_tmp),
            "-i",
            str(input_video),
            "-map",
            "0:v:0",
            "-map",
            "1:a:0",
            "-c:v",
            "copy",
            "-c:a",
            "aac",
            "-shortest",
            str(mux_tmp),
        ]
        try:
            subprocess.run(mux_cmd, check=True, capture_output=True)
        except subprocess.CalledProcessError as exc:
            stderr = (exc.stderr or b"").decode("utf-8", errors="replace")
            raise RuntimeError(f"ffmpeg mux failed (rc={exc.returncode}): {stderr}") from exc
        os.replace(mux_tmp, output_video)
        video_tmp.unlink(missing_ok=True)
    else:
        os.replace(video_tmp, output_video)

    logger.info("composite_timeline: %d layers baked → %s", len(timeline.layers), output_video)
    return output_video
