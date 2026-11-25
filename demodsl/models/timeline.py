"""Timeline / keyframes / layers — After-Effects-style compositing.

Phase 1 (MVP): Timeline + Keyframes + three layer types (text, shape, image).
A timeline is rendered as an overlay on top of the captured browser video
by the ``composite_timeline`` pipeline stage.
"""

from __future__ import annotations

import math
import re
from pathlib import Path
from typing import Annotated, Any, Literal

from pydantic import Field, field_validator, model_validator

from demodsl.models._base import _StrictBase, _validate_css_color

__all__ = [
    "Easing",
    "Keyframe",
    "Transform",
    "KeyframeLoop",
    "FollowThrough",
    "PropertyTrack",
    "Mask",
    "TrackMatte",
    "TimeRemap",
    "MotionBlur",
    "DropShadow",
    "Counter",
    "TextAnimator",
    "TrackPoint",
    "Tracker",
    "DataBinding",
    "GradientStop",
    "Gradient",
    "ZigZag",
    "WigglePath",
    "Glow",
    "Tint",
    "Levels",
    "Curves",
    "DirectionalBlur",
    "RadialBlur",
    "RoughenEdges",
    "Grain",
    "MotionTile",
    "CornerPin",
    "Turbulence",
    "StrokeStyle",
    "InnerShadowStyle",
    "GradientOverlayStyle",
    "LayerStyle",
    "WaveWarp",
    "Bulge",
    "Echo",
    "Displacement",
    "Reveal",
    "LayerFX",
    "Repeater",
    "MotionPath",
    "CardFlip",
    "TextLayer",
    "ShapeLayer",
    "ImageLayer",
    "NullLayer",
    "AdjustmentLayer",
    "SpotlightLayer",
    "PolylineLayer",
    "ParticleEmitter",
    "FractalNoiseLayer",
    "ReactLayer",
    "PrecompLayer",
    "Precomp",
    "DepthOfField",
    "Camera3D",
    "Stagger",
    "Sequence",
    "LowerThird",
    "BeatSync",
    "Timeline",
    "Layer",
]

# ── Keyframes & easing ───────────────────────────────────────────────────────

Easing = Literal[
    "linear",
    "ease",
    "ease-in",
    "ease-out",
    "ease-in-out",
    "spring",
    "bounce",
    "gravity",
    "elastic",
    "hold",
]


class Keyframe(_StrictBase):
    """A single keyframe: at time ``t`` the property has value ``v``."""

    t: float = Field(ge=0.0, description="Time in seconds (layer-local).")
    v: float | list[float] = Field(
        description="Scalar or vector value (list for position [x,y], color, ...)."
    )
    ease: Easing = Field(
        default="ease-in-out",
        description="Easing applied between THIS keyframe and the NEXT one. "
        "'hold' freezes the value until the next keyframe.",
    )


# ── Transform ────────────────────────────────────────────────────────────────


class Transform(_StrictBase):
    """Static transform values. Use ``animators`` for time-varying ones."""

    position: list[float] = Field(
        default_factory=lambda: [960.0, 540.0],
        description="[x, y] in pixels, in the final video coordinate space.",
    )
    position_z: float = Field(
        default=0.0,
        description="Z depth in world units (Phase 8). Positive = farther from "
        "the camera. Ignored when no ``camera_3d`` is defined.",
    )
    anchor: list[float] = Field(
        default_factory=lambda: [0.5, 0.5],
        description="Anchor point (0–1 normalised) used for scale/rotation.",
    )
    scale: float = Field(default=1.0, gt=0.0)
    rotation: float = Field(default=0.0, description="Degrees. In-plane (Z-axis) rotation.")
    rotation_x: float = Field(
        default=0.0,
        description="3D tilt around the X axis, in degrees (Phase 10). Positive "
        "tips the TOP edge away from the camera. Rendered as a stylized "
        "perspective warp — no ``camera_3d`` required.",
    )
    rotation_y: float = Field(
        default=0.0,
        description="3D tilt around the Y axis, in degrees (Phase 10). Positive "
        "turns the RIGHT edge away from the camera — the classic 'card flip' look.",
    )
    opacity: float = Field(default=1.0, ge=0.0, le=1.0)


# ── Animators (per-property keyframe tracks) ─────────────────────────────────


AnimatableProperty = Literal[
    "position",
    "scale",
    "rotation",
    "rotation_x",
    "rotation_y",
    "opacity",
    "position_x",
    "position_y",
    "position_z",
]


class KeyframeLoop(_StrictBase):
    """Repeat a track outside its keyframe range (AE's ``loopOut``/``loopIn``).

    ``cycle`` restarts, ``pingpong`` plays back and forth, ``offset`` keeps
    accumulating the total travel so the layer marches on forever.
    """

    mode: Literal["cycle", "pingpong", "offset"] = "cycle"
    after: bool = Field(default=True, description="Loop past the last keyframe.")
    before: bool = Field(default=False, description="Loop before the first keyframe.")
    cycles: int = Field(
        default=0,
        ge=0,
        description="Number of repeats. 0 = forever.",
    )


class FollowThrough(_StrictBase):
    """Automatic overshoot / settle applied AFTER each keyframe arrival.

    Instead of hand-authoring a rebound, the track's value keeps oscillating
    around the keyframe value with an exponentially decaying sine, scaled by
    the size of the move that just finished. Purely additive — the keyframed
    curve itself is untouched.
    """

    amplitude: float = Field(
        default=0.12,
        ge=0.0,
        le=2.0,
        description="Overshoot size as a fraction of the incoming move.",
    )
    frequency: float = Field(default=3.0, gt=0.0, le=30.0, description="Oscillations per second.")
    decay: float = Field(default=6.0, gt=0.0, le=60.0, description="Exponential damping rate.")


class PropertyTrack(_StrictBase):
    """A keyframed track for one property."""

    property: AnimatableProperty
    keyframes: list[Keyframe] = Field(min_length=1)
    spatial: Literal["linear", "smooth"] = Field(
        default="linear",
        description="``smooth`` curves a ``position`` track through its "
        "keyframes (AE's spatial bezier) instead of cornering at each one.",
    )
    loop: KeyframeLoop | None = Field(
        default=None,
        description="Repeat the track outside its keyframe range.",
    )
    follow_through: FollowThrough | None = Field(
        default=None,
        description="Add an automatic elastic settle at every keyframe arrival.",
    )

    @field_validator("keyframes")
    @classmethod
    def _sorted(cls, v: list[Keyframe]) -> list[Keyframe]:
        times = [kf.t for kf in v]
        if times != sorted(times):
            raise ValueError("keyframes must be sorted by 't' (ascending).")
        return v


# ── Layers ───────────────────────────────────────────────────────────────────


BlendMode = Literal[
    "normal",
    "multiply",
    "screen",
    "overlay",
    "add",
    "subtract",
    "darken",
    "lighten",
    "difference",
    "color-dodge",
    "color-burn",
]


MaskMode = Literal["add", "subtract", "intersect"]
MaskShape = Literal["rectangle", "ellipse"]


class Mask(_StrictBase):
    """Sprite-local mask. Applied AFTER the sprite is rendered, BEFORE
    transform. Coordinates are normalised 0–1 inside the sprite bounding box.
    """

    shape: MaskShape = "rectangle"
    bounds: list[float] = Field(
        default_factory=lambda: [0.0, 0.0, 1.0, 1.0],
        description="[x0, y0, x1, y1] in 0–1 sprite-local coordinates.",
    )
    feather: float = Field(default=0.0, ge=0.0, description="Edge blur (px).")
    inverted: bool = False
    mode: MaskMode = "add"

    @field_validator("bounds")
    @classmethod
    def _check_bounds(cls, v: list[float]) -> list[float]:
        if len(v) != 4:
            raise ValueError("bounds must be [x0, y0, x1, y1].")
        return v


TrackMatteMode = Literal["alpha", "alpha-inverted", "luma", "luma-inverted"]


class TrackMatte(_StrictBase):
    """Use another layer's alpha (or luma) as this layer's mask."""

    source: str = Field(description="Layer id whose alpha/luma is the matte.")
    mode: TrackMatteMode = "alpha"


# ── Time remapping & motion blur (Phase 5) ───────────────────────────────────


class TimeRemap(_StrictBase):
    """Remap layer-local time to a different internal time.

    Each keyframe is ``[t_out, t_in]``: at output time ``t_out`` (seconds since
    ``layer.start``), the layer is sampled at internal time ``t_in``. Between
    keyframes the mapping is linear; outside the first/last keyframe the value
    is clamped (freeze frames). This affects animators, expressions AND, for
    a ``PrecompLayer``, which inner-precomp frame is rendered.
    """

    keyframes: list[list[float]] = Field(
        min_length=2,
        description="List of [t_out, t_in] pairs (seconds), sorted by t_out.",
    )

    @field_validator("keyframes")
    @classmethod
    def _check(cls, v: list[list[float]]) -> list[list[float]]:
        outs: list[float] = []
        for kf in v:
            if len(kf) != 2:
                raise ValueError("TimeRemap keyframe must be [t_out, t_in].")
            outs.append(float(kf[0]))
        if outs != sorted(outs):
            raise ValueError("TimeRemap keyframes must be sorted by t_out.")
        return v


class MotionBlur(_StrictBase):
    """Cinematic motion blur — N sub-samples averaged across a shutter window.

    ``shutter_angle`` follows the film convention: 180° means each output
    frame integrates the first half of the inter-frame interval (the classic
    cinema look). 360° integrates the full interval (more blur).
    """

    shutter_angle: float = Field(
        default=180.0,
        gt=0.0,
        le=720.0,
        description="Shutter angle in degrees (180° = standard cinema).",
    )
    samples: int = Field(
        default=8,
        ge=2,
        le=32,
        description="Number of sub-frames sampled per output frame.",
    )


# ── SaaS B2B toolkit ─────────────────────────────────────────────────────────


class DropShadow(_StrictBase):
    """Soft drop shadow rendered behind any layer. Use it to detach UI
    elements (cards, buttons, dropdowns) from the page background."""

    color: str = Field(default="#000000")
    opacity: float = Field(default=0.45, ge=0.0, le=1.0)
    offset_x: float = Field(default=0.0)
    offset_y: float = Field(default=12.0)
    blur: float = Field(
        default=24.0,
        ge=0.0,
        description="Gaussian blur radius in pixels.",
    )
    spread: float = Field(
        default=0.0,
        ge=0.0,
        description="Dilate the shadow silhouette by this many pixels "
        "before blurring (CSS-style spread).",
    )

    @field_validator("color")
    @classmethod
    def _color(cls, v: str) -> str:
        return _validate_css_color(v)


class Counter(_StrictBase):
    """Animated numeric counter on a ``TextLayer``. The layer's
    ``content`` is REPLACED every frame by ``format.format(value=...)``,
    where ``value`` ticks from ``from_value`` to ``to_value`` between
    ``start`` and ``start + duration`` (layer-local seconds).

    Common formats:
      • ``"{value:,.0f}"`` — rounded with thousands separator (default)
      • ``"${value:,.2f}"`` — currency with two decimals
      • ``"+{value:.1f}%"`` — percentage with sign
    """

    from_value: float = Field(default=0.0)
    to_value: float
    start: float = Field(
        default=0.0,
        ge=0.0,
        description="Counter start in layer-local seconds.",
    )
    duration: float = Field(gt=0.0)
    ease: Easing = "ease-out"
    format: str = Field(default="{value:,.0f}")


class TextAnimator(_StrictBase):
    """Per-character text animator (After Effects-style).

    Each character is rendered as its own mini-sprite. The animator's
    keyframes describe a curve that is replayed for EVERY character, but the
    per-character clock is shifted by ``char_delay * char_index`` (sequential
    activation). Use ``reverse_order`` to animate from the last char first.

    All offsets are in pixels (post-rasterisation, pre-transform), so they
    integrate naturally with the layer's existing transform / motion-blur /
    time-remap pipeline.
    """

    char_delay: float = Field(
        default=0.05,
        ge=0.0,
        description="Seconds between consecutive char activations.",
    )
    reverse_order: bool = Field(
        default=False,
        description="If True, the LAST char activates first.",
    )
    letter_spacing: float = Field(
        default=0.0,
        description="Extra horizontal spacing between chars (pixels).",
    )
    offset_x: list[Keyframe] | None = Field(
        default=None,
        description="Per-char horizontal offset over time (pixels).",
    )
    offset_y: list[Keyframe] | None = Field(
        default=None,
        description="Per-char vertical offset over time (pixels).",
    )
    scale: list[Keyframe] | None = Field(
        default=None,
        description="Per-char scale over time (1.0 = normal).",
    )
    rotation: list[Keyframe] | None = Field(
        default=None,
        description="Per-char rotation over time (degrees).",
    )
    opacity: list[Keyframe] | None = Field(
        default=None,
        description="Per-char opacity over time (0..1).",
    )

    @field_validator("offset_x", "offset_y", "scale", "rotation", "opacity")
    @classmethod
    def _sorted_kfs(cls, v: list[Keyframe] | None) -> list[Keyframe] | None:
        if v is None:
            return v
        if len(v) < 1:
            raise ValueError("Animator track must have at least one keyframe.")
        times = [kf.t for kf in v]
        if times != sorted(times):
            raise ValueError("Animator keyframes must be sorted by ``t``.")
        return v


# ── Phase 9: Tracking & data-driven ──────────────────────────────────────────


class TrackPoint(_StrictBase):
    """One sampled position (and optional scale/rotation) at a given time."""

    t: float = Field(ge=0.0, description="Sample time in seconds.")
    x: float
    y: float
    scale: float | None = Field(default=None, gt=0.0)
    rotation: float | None = None


class Tracker(_StrictBase):
    """Attach a layer to a path of tracked points (e.g. a DOM element's
    bounding box sampled per-frame, or hand-authored samples).

    When set, the tracker's interpolated position overrides the layer's
    resolved ``transform.position``. With ``attach: "transform"`` the
    optional per-point scale/rotation override those properties too.
    """

    points: list[TrackPoint] = Field(min_length=1)
    offset: list[float] = Field(
        default_factory=lambda: [0.0, 0.0],
        description="[dx, dy] in pixels, added on top of each interpolated "
        "point. Use it to pin a label next to a tracked target.",
    )
    attach: Literal["position", "transform"] = Field(
        default="position",
        description="``position`` overrides only x/y. ``transform`` also "
        "overrides scale and rotation when those are provided on points.",
    )

    @field_validator("offset")
    @classmethod
    def _offset_len2(cls, v: list[float]) -> list[float]:
        if len(v) != 2:
            raise ValueError("Tracker.offset must be [dx, dy].")
        return v

    @field_validator("points")
    @classmethod
    def _sorted(cls, v: list[TrackPoint]) -> list[TrackPoint]:
        if [p.t for p in v] != sorted(p.t for p in v):
            raise ValueError("Tracker.points must be sorted by ``t``.")
        return v


DataTarget = Literal[
    "content",
    "position_x",
    "position_y",
    "position_z",
    "scale",
    "rotation",
    "rotation_x",
    "rotation_y",
    "opacity",
]


class DataBinding(_StrictBase):
    """Bind a layer property to a value (or time-series) read from a JSON
    file at composition time.

    Two modes:
      • **Scalar** — ``path`` resolves to a number/string. For text layers
        with ``target: content`` the value is formatted via ``format`` and
        substituted into ``content``. For numeric targets the value is
        applied as a static override on the resolved Transform.
      • **Time-series** — ``path`` resolves to a list of items. With
        ``time_key`` + ``value_key`` set, items become keyframes
        ``(item[time_key], item[value_key])`` and are appended as an
        animator on the target property.
    """

    source: str = Field(
        min_length=1,
        description="Path to a JSON file, resolved against the YAML's directory if relative.",
    )
    path: str = Field(
        min_length=1,
        description="Dot-and-index path into the JSON, e.g. ``metrics.users`` or ``points[0].v``.",
    )
    target: DataTarget = Field(
        description="Layer property to drive. ``content`` is only valid on text layers.",
    )
    format: str = Field(
        default="{value}",
        description="Python format string, e.g. ``'{value:,.0f}'``. "
        "Available placeholder: ``{value}``.",
    )
    time_key: str | None = Field(
        default=None,
        description="When set, treat the resolved data as a list and read "
        "``item[time_key]`` for each keyframe time.",
    )
    value_key: str | None = Field(
        default=None,
        description="When ``time_key`` is set, also read ``item[value_key]``"
        " for the keyframe value.",
    )


# ── Vector / shape toolkit ───────────────────────────────────────────────────


class GradientStop(_StrictBase):
    """One colour stop of a :class:`Gradient`."""

    at: float = Field(ge=0.0, le=1.0, description="Position along the gradient axis (0–1).")
    color: str = Field(description="Stop colour.")
    at_kfs: list[Keyframe] | None = Field(
        default=None,
        description="Animate this stop's position over layer-local time.",
    )

    @field_validator("color")
    @classmethod
    def _color(cls, v: str) -> str:
        return _validate_css_color(v)


class Gradient(_StrictBase):
    """Linear or radial gradient fill. Overrides the layer's flat ``fill``."""

    type: Literal["linear", "radial"] = "linear"
    angle: float = Field(default=0.0, description="Linear gradient angle (degrees, 0 = →).")
    angle_kfs: list[Keyframe] | None = None
    stops: list[GradientStop] = Field(min_length=2)
    offset: float = Field(
        default=0.0,
        description="Shift every stop along the axis (wraps). Animate for a sweep.",
    )
    offset_kfs: list[Keyframe] | None = None
    center: list[float] = Field(
        default_factory=lambda: [0.5, 0.5],
        description="Radial gradient centre, normalised inside the shape box.",
    )

    @field_validator("center")
    @classmethod
    def _len2(cls, v: list[float]) -> list[float]:
        if len(v) != 2:
            raise ValueError("Gradient.center must be [x, y] normalised 0–1.")
        return v


class ZigZag(_StrictBase):
    """Periodic triangular (or smoothed) distortion of a path — the AE
    *Zig Zag* path operator. Great for hand-drawn underlines and sketch looks."""

    amplitude: float = Field(default=8.0, ge=0.0, description="Peak offset in pixels.")
    wavelength: float = Field(
        default=40.0,
        gt=0.0,
        description="Distance between two ridges, in pixels along the path.",
    )
    smooth: bool = Field(default=False, description="Round the ridges instead of sharp corners.")


class WigglePath(_StrictBase):
    """Pseudo-random low-frequency displacement of a path (AE *Wiggle Paths*).

    Deterministic for a given ``seed``; set ``speed`` > 0 to make the wobble
    evolve over time (living, hand-drawn underline).
    """

    amplitude: float = Field(default=6.0, ge=0.0, description="Max offset in pixels.")
    wavelength: float = Field(
        default=120.0,
        gt=0.0,
        description="Spatial period of the wobble, in pixels along the path.",
    )
    speed: float = Field(default=0.0, ge=0.0, description="Wobble evolution rate (Hz).")
    seed: int = Field(default=7, ge=0)
    detail: int = Field(
        default=24,
        ge=2,
        le=400,
        description="Points inserted per path segment before displacing.",
    )


# ── Per-layer effect stack ───────────────────────────────────────────────────


class Glow(_StrictBase):
    """Outer glow built from the layer's own alpha (neon strokes, pulsing CTAs)."""

    color: str = Field(default="#22D3EE")
    radius: float = Field(default=18.0, gt=0.0, le=200.0)
    intensity: float = Field(default=1.0, ge=0.0, le=6.0)
    intensity_kfs: list[Keyframe] | None = None
    use_layer_color: bool = Field(
        default=False,
        description="Glow with the layer's own pixels instead of a flat ``color``.",
    )

    @field_validator("color")
    @classmethod
    def _color(cls, v: str) -> str:
        return _validate_css_color(v)


class Tint(_StrictBase):
    """Remap black→``black_color`` and white→``white_color`` (AE *Tint* /
    *Tritone*). Set ``amount`` < 1 to blend back toward the original."""

    black_color: str = Field(default="#000000")
    white_color: str = Field(default="#FFFFFF")
    mid_color: str | None = Field(
        default=None, description="Optional midtone colour — turns Tint into Tritone."
    )
    amount: float = Field(default=1.0, ge=0.0, le=1.0)
    amount_kfs: list[Keyframe] | None = None

    @field_validator("black_color", "white_color", "mid_color")
    @classmethod
    def _color(cls, v: str | None) -> str | None:
        return _validate_css_color(v) if v else v


class WaveWarp(_StrictBase):
    """Animated sinusoidal displacement (flags, living underlines)."""

    amplitude: float = Field(default=12.0, ge=0.0, le=400.0)
    wavelength: float = Field(default=120.0, gt=0.0)
    speed: float = Field(default=1.0, description="Waves per second travelling along the layer.")
    direction: Literal["horizontal", "vertical"] = Field(
        default="horizontal",
        description="``horizontal`` displaces rows sideways; ``vertical`` displaces columns.",
    )
    amplitude_kfs: list[Keyframe] | None = None


class Bulge(_StrictBase):
    """Local magnifying-lens distortion centred on ``center`` (AE *Bulge*)."""

    center: list[float] = Field(
        default_factory=lambda: [0.5, 0.5],
        description="Lens centre, normalised inside the sprite box.",
    )
    radius: float = Field(default=180.0, gt=0.0, description="Lens radius in pixels.")
    strength: float = Field(
        default=0.5,
        ge=-2.0,
        le=2.0,
        description="Positive magnifies, negative pinches.",
    )
    strength_kfs: list[Keyframe] | None = None

    @field_validator("center")
    @classmethod
    def _len2(cls, v: list[float]) -> list[float]:
        if len(v) != 2:
            raise ValueError("Bulge.center must be [x, y] normalised 0–1.")
        return v


class Echo(_StrictBase):
    """Ghost trails behind a moving layer (AE *Echo*)."""

    count: int = Field(default=4, ge=1, le=24, description="Number of ghost copies.")
    delay: float = Field(default=0.06, gt=0.0, description="Seconds between two ghosts.")
    decay: float = Field(
        default=0.6,
        gt=0.0,
        le=1.0,
        description="Opacity multiplier applied per successive ghost.",
    )
    scale_decay: float = Field(default=1.0, gt=0.0, le=2.0)


class Displacement(_StrictBase):
    """Displace this layer's pixels by another layer's luminance (AE
    *Displacement Map*). Pair it with a ``fractal_noise`` layer for liquid
    banners or heat haze."""

    source: str = Field(min_length=1, description="Layer id used as the displacement map.")
    amount_x: float = Field(default=20.0, ge=-400.0, le=400.0)
    amount_y: float = Field(default=20.0, ge=-400.0, le=400.0)
    amount_kfs: list[Keyframe] | None = Field(
        default=None,
        description="Scale both amounts over time (multiplier).",
    )


class Reveal(_StrictBase):
    """Progressive reveal of the layer through an animated wipe matte.

    ``progress`` runs from ``from_progress`` to ``to_progress`` between
    ``start`` and ``start + duration`` (layer-local seconds); 0 = fully
    hidden, 1 = fully visible. Set ``invert: true`` to wipe the layer OUT.
    """

    type: Literal["linear", "radial", "iris", "blinds", "blocks", "gradient"] = "linear"
    map_source: str | None = Field(
        default=None,
        description="``type: gradient`` only — layer id whose luminance drives "
        "the wipe (dark reveals first). That layer is not drawn on its own.",
    )
    softness: float = Field(
        default=0.15,
        gt=0.0,
        le=1.0,
        description="``type: gradient`` transition band width.",
    )
    angle: float = Field(
        default=0.0,
        description="Wipe direction in degrees for ``linear``; start angle for ``radial``.",
    )
    feather: float = Field(default=0.0, ge=0.0, le=400.0, description="Soft edge in pixels.")
    center: list[float] = Field(
        default_factory=lambda: [0.5, 0.5],
        description="Centre for ``radial`` / ``iris``, normalised in the sprite box.",
    )
    iris_shape: Literal["ellipse", "rectangle"] = "ellipse"
    bars: int = Field(default=8, ge=1, le=200, description="Number of lamellae for ``blinds``.")
    block_size: float = Field(default=48.0, gt=0.0, description="Block edge (px) for ``blocks``.")
    seed: int = Field(default=7, ge=0)
    start: float = Field(default=0.0, ge=0.0, description="Layer-local start (seconds).")
    duration: float = Field(default=0.8, gt=0.0)
    from_progress: float = Field(default=0.0, ge=0.0, le=1.0)
    to_progress: float = Field(default=1.0, ge=0.0, le=1.0)
    ease: Easing = "ease-in-out"
    invert: bool = Field(default=False, description="Reveal the complement (wipe out).")

    @field_validator("center")
    @classmethod
    def _len2(cls, v: list[float]) -> list[float]:
        if len(v) != 2:
            raise ValueError("Reveal.center must be [x, y] normalised 0–1.")
        return v

    @model_validator(mode="after")
    def _gradient_needs_a_map(self) -> Reveal:
        if self.type == "gradient" and not self.map_source:
            raise ValueError("reveal type 'gradient' requires a 'map_source' layer id.")
        return self


# ── Colour correction ────────────────────────────────────────────────────────


class Levels(_StrictBase):
    """Input range → gamma → output range (AE *Levels*)."""

    in_black: float = Field(default=0.0, ge=0.0, le=1.0)
    in_white: float = Field(default=1.0, ge=0.0, le=1.0)
    gamma: float = Field(default=1.0, gt=0.0, le=10.0)
    out_black: float = Field(default=0.0, ge=0.0, le=1.0)
    out_white: float = Field(default=1.0, ge=0.0, le=1.0)
    channel: Literal["rgb", "red", "green", "blue"] = "rgb"
    gamma_kfs: list[Keyframe] | None = None
    in_black_kfs: list[Keyframe] | None = None
    in_white_kfs: list[Keyframe] | None = None

    @model_validator(mode="after")
    def _ordered(self) -> Levels:
        if self.in_white <= self.in_black:
            raise ValueError("Levels.in_white must be greater than in_black.")
        return self


class Curves(_StrictBase):
    """Tone curve control points (AE *Curves*).

    Each point is ``[input, output]`` in 0–1. Points are interpolated
    piecewise-linearly, then applied through a 256-entry LUT.
    """

    master: list[list[float]] | None = Field(
        default=None,
        description="Composite curve, e.g. ``[[0,0],[0.25,0.18],[1,1]]`` for a filmic toe.",
    )
    red: list[list[float]] | None = None
    green: list[list[float]] | None = None
    blue: list[list[float]] | None = None

    @field_validator("master", "red", "green", "blue")
    @classmethod
    def _pairs(cls, v: list[list[float]] | None) -> list[list[float]] | None:
        if v is None:
            return v
        if len(v) < 2:
            raise ValueError("A curve needs at least 2 control points.")
        for p in v:
            if len(p) != 2:
                raise ValueError("Each curve point must be [input, output].")
        return v

    @model_validator(mode="after")
    def _at_least_one(self) -> Curves:
        if not any((self.master, self.red, self.green, self.blue)):
            raise ValueError("Curves needs at least one of master/red/green/blue.")
        return self


# ── Blur & sharpen ───────────────────────────────────────────────────────────


class DirectionalBlur(_StrictBase):
    """Motion streak along a fixed angle (AE *Directional Blur*)."""

    angle: float = Field(default=0.0, description="Streak direction in degrees.")
    length: float = Field(default=20.0, ge=0.0, le=400.0, description="Streak length (px).")
    length_kfs: list[Keyframe] | None = None


class RadialBlur(_StrictBase):
    """Zoom or spin blur around a point (AE *Radial Blur*)."""

    mode: Literal["zoom", "spin"] = "zoom"
    amount: float = Field(default=10.0, ge=0.0, le=200.0)
    amount_kfs: list[Keyframe] | None = None
    center: list[float] = Field(default_factory=lambda: [0.5, 0.5])

    @field_validator("center")
    @classmethod
    def _len2(cls, v: list[float]) -> list[float]:
        if len(v) != 2:
            raise ValueError("RadialBlur.center must be [x, y] normalised 0–1.")
        return v


# ── Stylize ──────────────────────────────────────────────────────────────────


class RoughenEdges(_StrictBase):
    """Noise-eaten alpha border — torn paper, chalk, hand-drawn edges."""

    amount: float = Field(default=8.0, ge=0.0, le=200.0)
    amount_kfs: list[Keyframe] | None = None
    scale: float = Field(default=24.0, gt=0.0, description="Noise feature size (px).")
    seed: int = Field(default=3, ge=0)
    evolution_speed: float = Field(
        default=0.0,
        ge=0.0,
        description="Regenerate the noise over time (boil). 0 = frozen edges.",
    )


class Grain(_StrictBase):
    """Per-frame film grain (AE *Add Grain*)."""

    amount: float = Field(default=0.05, ge=0.0, le=1.0)
    amount_kfs: list[Keyframe] | None = None
    size: float = Field(default=1.0, ge=0.5, le=8.0, description="1 = per pixel, >1 = chunkier.")
    seed: int = Field(default=11, ge=0)
    animated: bool = Field(default=True, description="Re-roll every frame (true grain).")


class MotionTile(_StrictBase):
    """Repeat the layer across its own box (AE *Motion Tile*)."""

    tile_width: float = Field(default=50.0, gt=0.0, le=100.0, description="Percent of the layer.")
    tile_height: float = Field(default=50.0, gt=0.0, le=100.0)
    phase: float = Field(default=0.0, description="Degrees of horizontal offset on odd rows.")
    phase_kfs: list[Keyframe] | None = None
    mirror: bool = Field(default=False, description="Flip alternate tiles so seams disappear.")


# ── Distort ──────────────────────────────────────────────────────────────────


class CornerPin(_StrictBase):
    """Pin the four corners anywhere — screen replacement, fake 3D panels."""

    corners: list[list[float]] = Field(
        default_factory=lambda: [[0.0, 0.0], [1.0, 0.0], [1.0, 1.0], [0.0, 1.0]],
        description="Normalised [x, y] for top-left, top-right, bottom-right, bottom-left.",
    )

    @field_validator("corners")
    @classmethod
    def _four_points(cls, v: list[list[float]]) -> list[list[float]]:
        if len(v) != 4 or any(len(p) != 2 for p in v):
            raise ValueError("CornerPin.corners must be four [x, y] pairs.")
        return v


class Turbulence(_StrictBase):
    """Self-contained fractal warp (AE *Turbulent Displace*) — no map layer."""

    amount: float = Field(default=20.0, ge=0.0, le=400.0)
    amount_kfs: list[Keyframe] | None = None
    scale: float = Field(default=80.0, gt=0.0, description="Turbulence feature size (px).")
    complexity: int = Field(default=3, ge=1, le=6)
    seed: int = Field(default=5, ge=0)
    evolution_speed: float = Field(
        default=0.0,
        ge=0.0,
        description="Evolutions per second — the flowing, liquid look.",
    )


# ── Layer styles ─────────────────────────────────────────────────────────────


class StrokeStyle(_StrictBase):
    """Outline drawn outside the layer's silhouette."""

    color: str = Field(default="#FFFFFF")
    width: float = Field(default=4.0, ge=0.0, le=64.0)
    width_kfs: list[Keyframe] | None = None
    opacity: float = Field(default=1.0, ge=0.0, le=1.0)

    @field_validator("color")
    @classmethod
    def _color(cls, v: str) -> str:
        return _validate_css_color(v)


class InnerShadowStyle(_StrictBase):
    """Shadow cast inside the silhouette — gives text and cards real depth."""

    color: str = Field(default="#000000")
    opacity: float = Field(default=0.5, ge=0.0, le=1.0)
    offset_x: float = Field(default=0.0)
    offset_y: float = Field(default=4.0)
    blur: float = Field(default=8.0, ge=0.0, le=100.0)

    @field_validator("color")
    @classmethod
    def _color(cls, v: str) -> str:
        return _validate_css_color(v)


class GradientOverlayStyle(_StrictBase):
    """Paint a gradient inside the silhouette, with a blend mode."""

    gradient: Gradient
    opacity: float = Field(default=1.0, ge=0.0, le=1.0)
    blend: Literal["normal", "multiply", "screen", "overlay"] = "normal"


class LayerStyle(_StrictBase):
    """After-Effects layer styles, applied after the effect stack."""

    stroke: StrokeStyle | None = None
    inner_shadow: InnerShadowStyle | None = None
    gradient_overlay: GradientOverlayStyle | None = None


class LayerFX(_StrictBase):
    """Per-layer effect stack — DemoDSL's answer to the After Effects palette.

    Applied to the rasterised sprite in a fixed, AE-like order: time
    (posterize) → geometry (corner pin, optics, turbulence, displacement,
    wave, bulge, motion tile) → blurs (gaussian, directional, radial, sharpen)
    → quantisation (pixelate, posterize, threshold) → colour (levels, curves,
    exposure/contrast/saturation/hue, vibrance, tint, invert) → stylise (find
    edges, grain, chromatic, roughen edges) → reveal. Layer styles and glow
    run after the stack.

    Every scalar has an optional ``*_kfs`` keyframe list for animation.
    """

    blur: float = Field(default=0.0, ge=0.0, le=200.0, description="Gaussian blur radius (px).")
    blur_kfs: list[Keyframe] | None = None
    glow: Glow | None = None
    pixelate: float = Field(
        default=0.0,
        ge=0.0,
        le=400.0,
        description="Mosaic block size in pixels. 0 = off.",
    )
    pixelate_kfs: list[Keyframe] | None = None
    chromatic: float = Field(
        default=0.0,
        ge=0.0,
        le=100.0,
        description="RGB split distance in pixels (glitch / impact accent).",
    )
    chromatic_kfs: list[Keyframe] | None = None
    exposure: float = Field(default=0.0, ge=-4.0, le=4.0, description="Stops of exposure.")
    exposure_kfs: list[Keyframe] | None = None
    contrast: float = Field(default=1.0, ge=0.0, le=4.0)
    contrast_kfs: list[Keyframe] | None = None
    saturation: float = Field(default=1.0, ge=0.0, le=4.0)
    saturation_kfs: list[Keyframe] | None = None
    hue_rotate: float = Field(default=0.0, description="Hue rotation in degrees.")
    hue_rotate_kfs: list[Keyframe] | None = None
    hue_cycle_speed: float = Field(
        default=0.0,
        description="Continuous hue rotation in degrees per second (generative backgrounds).",
    )
    tint: Tint | None = None
    levels: Levels | None = None
    curves: Curves | None = None
    vibrance: float = Field(
        default=0.0,
        ge=-1.0,
        le=2.0,
        description="Saturate the dull pixels only — skin-safe saturation.",
    )
    vibrance_kfs: list[Keyframe] | None = None
    invert: float = Field(default=0.0, ge=0.0, le=1.0, description="Blend toward the negative.")
    invert_kfs: list[Keyframe] | None = None
    threshold: float | None = Field(
        default=None,
        ge=0.0,
        le=1.0,
        description="Crush to pure black/white at this luma. None = off.",
    )
    threshold_kfs: list[Keyframe] | None = None
    posterize: int | None = Field(
        default=None,
        ge=2,
        le=255,
        description="Quantise each channel to N levels (poster look). None = off.",
    )
    directional_blur: DirectionalBlur | None = None
    radial_blur: RadialBlur | None = None
    sharpen: float = Field(default=0.0, ge=0.0, le=4.0, description="Unsharp mask amount.")
    sharpen_kfs: list[Keyframe] | None = None
    roughen_edges: RoughenEdges | None = None
    find_edges: float = Field(default=0.0, ge=0.0, le=1.0)
    find_edges_kfs: list[Keyframe] | None = None
    grain: Grain | None = None
    motion_tile: MotionTile | None = None
    corner_pin: CornerPin | None = None
    optics_compensation: float = Field(
        default=0.0,
        ge=-100.0,
        le=100.0,
        description="Lens distortion: positive barrels, negative pincushions.",
    )
    optics_compensation_kfs: list[Keyframe] | None = None
    turbulence: Turbulence | None = None
    wave: WaveWarp | None = None
    bulge: Bulge | None = None
    echo: Echo | None = None
    displacement: Displacement | None = None
    reveal: Reveal | None = None
    posterize_time: float = Field(
        default=0.0,
        ge=0.0,
        le=120.0,
        description="Quantise this layer's clock to N fps (stop-motion look). 0 = off.",
    )


# ── Repeater / motion path / card flip ───────────────────────────────────────


class Repeater(_StrictBase):
    """Draw the layer ``copies`` times, compounding a transform delta per copy
    (AE *Repeater*). Grids, fans and radial arrays in three lines of YAML.

    ``offset_time`` also shifts each copy's clock, which turns the repeater
    into a cascade / stagger of the layer's own animation.
    """

    copies: int = Field(default=3, ge=1, le=200)
    offset_position: list[float] = Field(default_factory=lambda: [0.0, 0.0])
    offset_rotation: float = Field(default=0.0, description="Degrees added per copy.")
    offset_scale: float = Field(default=1.0, gt=0.0, description="Multiplied per copy.")
    offset_opacity: float = Field(default=1.0, ge=0.0, le=1.0, description="Multiplied per copy.")
    offset_time: float = Field(
        default=0.0,
        description="Seconds each copy lags behind the previous one.",
    )
    radial: float = Field(
        default=0.0,
        description="Degrees of orbit per copy around ``center`` (fans, radials).",
    )
    radius: float = Field(
        default=0.0,
        ge=0.0,
        description="Orbit radius in pixels when ``radial`` is set.",
    )
    center: list[float] | None = Field(
        default=None,
        description="Orbit centre in canvas pixels. Defaults to the layer position.",
    )
    order: Literal["forward", "backward"] = Field(
        default="forward",
        description="``backward`` draws the last copy first (copy 0 on top).",
    )

    @field_validator("offset_position")
    @classmethod
    def _len2(cls, v: list[float]) -> list[float]:
        if len(v) != 2:
            raise ValueError("Repeater.offset_position must be [dx, dy].")
        return v

    @field_validator("center")
    @classmethod
    def _center_len2(cls, v: list[float] | None) -> list[float] | None:
        if v is not None and len(v) != 2:
            raise ValueError("Repeater.center must be [x, y].")
        return v


class MotionPath(_StrictBase):
    """Drive the layer's position along a bezier path, optionally rotating it
    to follow the tangent (AE *auto-orient along path*).

    Provide either ``path`` (SVG path data, e.g. ``"M 100 500 C 400 100, 900
    900, 1500 400"``) or ``points`` (a polyline). Overrides ``position``
    animators for the duration of the move.
    """

    path: str | None = Field(default=None, description="SVG path data.")
    points: list[list[float]] | None = Field(default=None, min_length=2)
    start: float = Field(default=0.0, ge=0.0, description="Layer-local start (seconds).")
    duration: float = Field(default=3.0, gt=0.0)
    ease: Easing = "ease-in-out"
    auto_orient: bool = Field(default=True, description="Rotate to face the tangent.")
    rotation_offset: float = Field(
        default=0.0,
        description="Degrees added on top of the tangent angle (sprite points → by default).",
    )
    loop: bool = Field(default=False, description="Restart the traversal after each pass.")

    @model_validator(mode="after")
    def _need_geometry(self) -> MotionPath:
        if not self.path and not self.points:
            raise ValueError("MotionPath needs either 'path' (SVG data) or 'points'.")
        return self


class CardFlip(_StrictBase):
    """Ready-made recto/verso flip: animates ``rotation_y`` (or ``rotation_x``)
    through 180° and swaps in the ``back`` layer's artwork past the halfway
    point, so the reverse side is never mirrored."""

    at: float = Field(default=0.0, ge=0.0, description="Layer-local start of the flip (seconds).")
    duration: float = Field(default=0.8, gt=0.0)
    axis: Literal["x", "y"] = "y"
    back: str | None = Field(
        default=None,
        description="Layer id rendered on the back face. That layer is not drawn on its own.",
    )
    ease: Easing = "ease-in-out"
    repeat_every: float | None = Field(
        default=None,
        gt=0.0,
        description="Flip again every N seconds (alternating faces).",
    )


# ── Beat markers ────────────────────────────────────────────────────────────

#: ``@beat[12]``, ``@beat[8.5]``, ``@beat[4] + 0.25`` — an index into the beat
#: grid built from the timeline's ``beat_sync`` block, plus an optional nudge.
_BEAT_TOKEN = re.compile(r"^@beat\[\s*(\d+(?:\.\d+)?)\s*\]\s*(?:([+-])\s*(\d+(?:\.\d+)?))?$")

TimeRef = float | str


def _parse_beat_ref(value: Any) -> tuple[float, float] | None:
    """Return ``(beat_index, nudge_seconds)`` for a beat token, else ``None``."""
    if not isinstance(value, str):
        return None
    m = _BEAT_TOKEN.match(value.strip())
    if m is None:
        return None
    nudge = float(m.group(3) or 0.0)
    return float(m.group(1)), (-nudge if m.group(2) == "-" else nudge)


def _sample_beat_grid(grid: list[float], index: float) -> float:
    """Beat time at a possibly fractional index, extrapolating past the end."""
    if not grid:
        return 0.0
    lo = int(math.floor(index))
    frac = index - lo
    step = (grid[-1] - grid[0]) / max(len(grid) - 1, 1) if len(grid) > 1 else 0.5
    if lo >= len(grid) - 1:
        return grid[-1] + (lo - (len(grid) - 1) + frac) * step
    return grid[lo] + (grid[lo + 1] - grid[lo]) * frac


def _validate_time_ref(v: Any) -> Any:
    """Accept a non-negative number or a well-formed ``@beat[...]`` token."""
    if isinstance(v, str):
        if _parse_beat_ref(v) is None:
            raise ValueError(
                f"Invalid time {v!r}. Use a number of seconds, or a beat marker "
                'like "@beat[8]" / "@beat[8.5]" / "@beat[8] + 0.2".'
            )
        return v
    if float(v) < 0.0:
        raise ValueError("start must be >= 0.")
    return float(v)


class BeatSync(_StrictBase):
    """Beat grid the ``@beat[n]`` markers resolve against.

    Give a ``source`` track and the tempo and downbeat are detected from the
    audio (spectral flux + autocorrelation, no extra dependency). Give a
    ``bpm`` instead and the grid is pure arithmetic — deterministic, and
    ``demodsl validate`` then needs no audio file at all.

    Relative ``source`` paths resolve from the working directory, like
    ``audio.background_music.file``.
    """

    source: str | None = Field(
        default=None,
        description="Audio file to analyse (usually the background music).",
    )
    bpm: float | None = Field(
        default=None,
        gt=20.0,
        le=400.0,
        description="Skip tempo detection and use this tempo.",
    )
    offset: float | None = Field(
        default=None,
        ge=0.0,
        description="Time of the first beat. Detected from the audio when omitted.",
    )
    subdivision: int = Field(
        default=1,
        ge=1,
        le=8,
        description="1 = quarter notes, 2 = eighths, 4 = sixteenths.",
    )
    grid_duration: float = Field(
        default=600.0,
        gt=0.0,
        description="Grid length (seconds) when there is no audio to measure.",
    )

    @model_validator(mode="after")
    def _need_a_source_of_truth(self) -> BeatSync:
        if self.source is None and self.bpm is None:
            raise ValueError("beat_sync needs either 'source' (an audio file) or 'bpm'.")
        return self


class _LayerBase(_StrictBase):
    id: str = Field(min_length=1)
    start: TimeRef = Field(
        default=0.0,
        description="In-point in seconds, or a beat marker such as "
        '"@beat[8]" when the timeline defines ``beat_sync``.',
    )

    @field_validator("start")
    @classmethod
    def _time_ref(cls, v: Any) -> Any:
        return _validate_time_ref(v)

    duration: float | None = Field(
        default=None,
        gt=0.0,
        description="Layer duration. ``None`` means until end of video.",
    )
    transform: Transform = Field(default_factory=Transform)
    animators: list[PropertyTrack] = Field(default_factory=list)
    parent: str | None = Field(
        default=None,
        description="Parent layer id. The parent's transform is applied "
        "BEFORE this layer's transform (composed in order).",
    )
    expressions: dict[AnimatableProperty, str] = Field(
        default_factory=dict,
        description="Per-property DSL expressions (e.g. "
        "'wiggle(freq=2, amp=20)'). Evaluated per-frame, OVERRIDE keyframed "
        "animators for the same property.",
    )
    masks: list[Mask] = Field(
        default_factory=list,
        description="Sprite-local masks (combined in order).",
    )
    track_matte: TrackMatte | None = Field(
        default=None,
        description="Use another layer as alpha/luma matte for this one. "
        "The matte source is NOT rendered on its own.",
    )
    blend_mode: BlendMode = Field(
        default="normal",
        description="How this layer blends with the layers below.",
    )
    time_remap: TimeRemap | None = Field(
        default=None,
        description="Per-layer time remapping (slow-mo, freeze, reverse).",
    )
    motion_blur: MotionBlur | None = Field(
        default=None,
        description="Enable cinematic motion blur on this layer.",
    )
    drop_shadow: DropShadow | None = Field(
        default=None,
        description="Optional soft drop shadow rendered behind this layer.",
    )
    tracker: Tracker | None = Field(
        default=None,
        description="Phase 9: attach this layer's position (and optionally "
        "scale/rotation) to a series of tracked points.",
    )
    data_bindings: list[DataBinding] = Field(
        default_factory=list,
        description="Phase 9: bind layer properties (or text content) to "
        "values loaded from a JSON file at composition time.",
    )
    fx: LayerFX | None = Field(
        default=None,
        description="Per-layer effect stack (blur, glow, wipes, colour, warps…).",
    )
    layer_style: LayerStyle | None = Field(
        default=None,
        description="Stroke / inner shadow / gradient overlay, applied after ``fx``.",
    )
    repeater: Repeater | None = Field(
        default=None,
        description="Draw N copies of this layer with a compounding transform delta.",
    )
    motion_path: MotionPath | None = Field(
        default=None,
        description="Move along a bezier path, optionally auto-oriented on the tangent.",
    )
    flip: CardFlip | None = Field(
        default=None,
        description="Card-flip preset: 180° turn with an optional back-face layer.",
    )

    @field_validator("animators")
    @classmethod
    def _unique_properties(cls, v: list[PropertyTrack]) -> list[PropertyTrack]:
        seen: set[str] = set()
        for tr in v:
            if tr.property in seen:
                raise ValueError(
                    f"Duplicate animator for property '{tr.property}' — "
                    "merge keyframes into a single track."
                )
            seen.add(tr.property)
        return v


class TextLayer(_LayerBase):
    type: Literal["text"]
    content: str = Field(min_length=1)
    font_family: str = Field(default="Inter")
    font_size: int = Field(default=64, gt=0)
    font_weight: Literal["normal", "bold", "black"] = "bold"
    color: str = Field(default="#FFFFFF")
    stroke_color: str | None = None
    stroke_width: int = Field(default=0, ge=0)
    align: Literal["left", "center", "right"] = "center"
    animator: TextAnimator | None = Field(
        default=None,
        description="Per-character animator (typewriter, wave, fly-in, …). "
        "When set, the text is rasterised char-by-char per frame.",
    )
    counter: Counter | None = Field(
        default=None,
        description="Animated numeric counter — overrides ``content`` per "
        "frame with a formatted interpolated number.",
    )

    @field_validator("color", "stroke_color")
    @classmethod
    def _color(cls, v: str | None) -> str | None:
        return _validate_css_color(v) if v else v


class ShapeLayer(_LayerBase):
    type: Literal["shape"]
    shape: Literal["rectangle", "ellipse", "polygon", "star", "path"]
    width: float = Field(default=200.0, gt=0.0)
    height: float = Field(default=200.0, gt=0.0)
    fill: str | None = Field(default="#6366F1")
    gradient: Gradient | None = Field(
        default=None,
        description="Linear/radial gradient fill. Takes precedence over ``fill``.",
    )
    stroke: str | None = None
    stroke_width: float = Field(default=0.0, ge=0.0)
    corner_radius: float = Field(default=0.0, ge=0.0)
    corner_radius_kfs: list[Keyframe] | None = Field(
        default=None,
        description="Animate the corner radius (rectangle only).",
    )
    sides: int = Field(
        default=5,
        ge=3,
        le=64,
        description="Vertex count for ``polygon`` / point count for ``star``.",
    )
    inner_radius: float = Field(
        default=0.5,
        gt=0.0,
        le=1.0,
        description="``star`` only: inner radius as a fraction of the outer one.",
    )
    inner_radius_kfs: list[Keyframe] | None = Field(
        default=None,
        description="Animate ``inner_radius`` (star burst / pulse).",
    )
    path: str | None = Field(
        default=None,
        description="``shape: path`` only — SVG path data (M/L/H/V/C/S/Q/T/Z, "
        "absolute or relative). Coordinates are scaled to fit width×height.",
    )
    expand: float = Field(
        default=0.0,
        ge=-200.0,
        le=200.0,
        description="Offset Paths: grow (>0) or shrink (<0) the silhouette in pixels.",
    )
    expand_kfs: list[Keyframe] | None = Field(
        default=None,
        description="Animate ``expand`` — a contour that swells and deflates.",
    )

    @field_validator("fill", "stroke")
    @classmethod
    def _color(cls, v: str | None) -> str | None:
        return _validate_css_color(v) if v else v

    @field_validator("corner_radius_kfs", "inner_radius_kfs", "expand_kfs")
    @classmethod
    def _sorted_kfs(cls, v: list[Keyframe] | None) -> list[Keyframe] | None:
        if v is not None and [k.t for k in v] != sorted(k.t for k in v):
            raise ValueError("Shape keyframes must be sorted by ``t``.")
        return v

    @model_validator(mode="after")
    def _need_path(self) -> ShapeLayer:
        if self.shape == "path" and not self.path:
            raise ValueError("shape: path requires a 'path' with SVG path data.")
        return self


class ImageLayer(_LayerBase):
    type: Literal["image"]
    src: str = Field(description="Path to PNG/JPG/GIF/SVG (relative to YAML or absolute).")
    width: float | None = Field(default=None, gt=0.0)
    height: float | None = Field(default=None, gt=0.0)


class NullLayer(_LayerBase):
    """Invisible pivot layer. Useful as a parent: animate the null, all its
    children inherit the move (camera-rig pattern)."""

    type: Literal["null"]


class AdjustmentLayer(_LayerBase):
    """An invisible layer that applies its ``fx`` stack to EVERYTHING already
    composited below it — the After-Effects adjustment layer.

    One block gives you a global grade (exposure + tint + vignette-style
    darkening) or a defocus of the whole scene, instead of duplicating the
    same effect on every layer. Restrict it to a region with ``shape`` /
    ``width`` / ``height`` / ``feather`` — that region is centred on
    ``transform.position``, so it can be animated or attached to a tracker
    (animated GDPR blur, magnifier over a KPI, …).
    """

    type: Literal["adjustment"]
    shape: Literal["full", "rectangle", "ellipse"] = Field(
        default="full",
        description="``full`` affects the whole frame; otherwise a centred region.",
    )
    width: float = Field(default=600.0, gt=0.0)
    height: float = Field(default=400.0, gt=0.0)
    corner_radius: float = Field(default=0.0, ge=0.0)
    feather: float = Field(default=0.0, ge=0.0, description="Region edge falloff (px).")
    darken: float = Field(
        default=0.0,
        ge=0.0,
        le=1.0,
        description="Darken the affected region (1 = black). Combine with "
        "``shape: ellipse`` + ``invert`` for a vignette.",
    )
    invert: bool = Field(default=False, description="Affect everything OUTSIDE the region.")


class SpotlightLayer(_LayerBase):
    """SaaS-grade focus effect: blurs and darkens the *captured frame*
    everywhere EXCEPT inside a soft-feathered shape centred on
    ``transform.position``. The composited overlay layers above are not
    affected — only the page underneath. Lifetime is controlled by
    ``start`` + ``duration`` like any layer.
    """

    type: Literal["spotlight"]
    shape: Literal["rectangle", "ellipse"] = "ellipse"
    width: float = Field(default=600.0, gt=0.0)
    height: float = Field(default=400.0, gt=0.0)
    feather: float = Field(
        default=80.0,
        ge=0.0,
        description="Gaussian falloff (in pixels) on the mask edges.",
    )
    darken: float = Field(
        default=0.55,
        ge=0.0,
        le=1.0,
        description="0 = no darkening outside the cut-out; 1 = pitch black.",
    )
    blur: float = Field(
        default=12.0,
        ge=0.0,
        description="Gaussian blur applied to the page outside the cut-out.",
    )
    corner_radius: float = Field(default=0.0, ge=0.0)


class PolylineLayer(_LayerBase):
    """A polyline / line-chart layer. Renders an open or closed polyline
    along ``points`` with a stroke (and optional underlying fill). The
    visible portion is controlled by ``trim_start`` / ``trim_end`` in
    parametric arc-length [0..1], which can be animated via the dedicated
    keyframe lists ``trim_start_kfs`` / ``trim_end_kfs`` (perfect for
    "drawing-in" KPI sparklines).
    """

    type: Literal["polyline"]
    points: list[list[float]] = Field(
        min_length=2,
        description="List of [x, y] points in canvas coordinates.",
    )
    stroke: str = Field(default="#22D3EE")
    stroke_width: float = Field(default=4.0, ge=0.0)
    closed: bool = Field(default=False)
    fill: str | None = Field(
        default=None,
        description="Optional fill under the line (e.g. for area charts). "
        "Requires ``fill_baseline_y``.",
    )
    fill_baseline_y: float | None = Field(
        default=None,
        description="When ``fill`` is set, close the polygon down to this y.",
    )
    trim_start: float = Field(default=0.0, ge=0.0, le=1.0)
    trim_end: float = Field(default=1.0, ge=0.0, le=1.0)
    trim_start_kfs: list[Keyframe] | None = None
    trim_end_kfs: list[Keyframe] | None = None
    trim_offset: float = Field(
        default=0.0,
        description="Rotate the visible [start, end] window along the path "
        "(in turns — 1.0 = a full lap). Animate it for a chasing highlight.",
    )
    trim_offset_kfs: list[Keyframe] | None = None
    dash: list[float] | None = Field(
        default=None,
        description="Dash pattern in pixels, e.g. ``[18, 12]`` (on, off).",
    )
    dash_offset: float = Field(
        default=0.0,
        description="Shift the dash pattern along the path (px). Animate it "
        "to make the dashes march — data-flow / connection lines.",
    )
    dash_offset_kfs: list[Keyframe] | None = None
    zigzag: ZigZag | None = Field(default=None, description="Zig Zag path operator.")
    wiggle_path: WigglePath | None = Field(default=None, description="Wiggle Paths operator.")
    line_cap: Literal["butt", "round", "square"] = "round"

    @field_validator("stroke", "fill")
    @classmethod
    def _color(cls, v: str | None) -> str | None:
        return _validate_css_color(v) if v else v

    @field_validator("dash")
    @classmethod
    def _dash(cls, v: list[float] | None) -> list[float] | None:
        if v is None:
            return v
        if not v or any(d < 0 for d in v) or sum(v) <= 0:
            raise ValueError("dash must be a non-empty list of non-negative lengths summing > 0.")
        return v

    @field_validator("points")
    @classmethod
    def _len2(cls, v: list[list[float]]) -> list[list[float]]:
        for p in v:
            if len(p) != 2:
                raise ValueError("Each polyline point must be [x, y].")
        return v

    @field_validator("trim_start_kfs", "trim_end_kfs", "trim_offset_kfs", "dash_offset_kfs")
    @classmethod
    def _sorted_kfs(cls, v: list[Keyframe] | None) -> list[Keyframe] | None:
        if v is None:
            return v
        if [k.t for k in v] != sorted(k.t for k in v):
            raise ValueError("Trim keyframes must be sorted by ``t``.")
        return v


class ParticleEmitter(_LayerBase):
    """A particle system. Emits up to ``rate × emit_duration`` particles
    over its emission window, each with a randomised lifetime, position,
    velocity and visual style. The simulation is deterministic for a given
    ``seed`` and analytic per-particle (no inter-particle forces), so each
    output frame is computed independently — perfect for video pipelines.

    ``transform.position`` defines the emitter ORIGIN in canvas pixels
    (parenting + animators apply, so emitters can travel). All other
    transform fields (rotation, scale, anchor) are ignored for particles.

    Emission window: from layer ``start`` to ``start + emit_duration``
    (or until layer end if ``emit_duration`` is None). Particles continue
    living after emission stops, up to their individual lifetime.
    """

    type: Literal["particles"]

    rate: float = Field(
        default=60.0,
        gt=0.0,
        le=2000.0,
        description="Particles per second emitted (averaged).",
    )
    emit_duration: float | None = Field(
        default=None,
        gt=0.0,
        description="Emission window length (seconds). None = whole layer.",
    )
    lifetime: tuple[float, float] = Field(
        default=(0.8, 1.6),
        description="Per-particle lifetime range (seconds, [min, max]).",
    )
    emitter_shape: Literal["point", "circle", "rectangle"] = Field(
        default="point",
        description="Shape of the spawn region.",
    )
    emitter_width: float = Field(
        default=0.0,
        ge=0.0,
        description="Spawn region width (px). Used for circle/rectangle.",
    )
    emitter_height: float = Field(
        default=0.0,
        ge=0.0,
        description="Spawn region height (px). Rectangle only.",
    )
    direction: float = Field(
        default=-90.0,
        description="Mean emission direction in degrees (0 = right, -90 = up, 90 = down).",
    )
    spread: float = Field(
        default=30.0,
        ge=0.0,
        le=180.0,
        description="Cone half-angle around ``direction`` (degrees).",
    )
    speed: tuple[float, float] = Field(
        default=(200.0, 400.0),
        description="Initial speed range (px/s, [min, max]).",
    )
    gravity: tuple[float, float] = Field(
        default=(0.0, 0.0),
        description="Constant acceleration applied each frame (px/s²).",
    )
    particle_size: tuple[float, float] = Field(
        default=(4.0, 10.0),
        description="Initial size range (px, [min, max]). Used as the "
        "diameter/side for the chosen ``particle_shape``.",
    )
    particle_shape: Literal["circle", "square", "star"] = Field(
        default="circle",
        description="Per-particle sprite shape.",
    )
    color_start: str = Field(
        default="#FFFFFF",
        description="Particle colour at birth (hex / CSS).",
    )
    color_end: str | None = Field(
        default=None,
        description="Particle colour at death — interpolated over life. None = constant colour.",
    )
    opacity_start: float = Field(
        default=1.0,
        ge=0.0,
        le=1.0,
        description="Opacity at birth.",
    )
    opacity_end: float = Field(
        default=0.0,
        ge=0.0,
        le=1.0,
        description="Opacity at death.",
    )
    scale_end: float = Field(
        default=1.0,
        gt=0.0,
        description="Size multiplier at death (1.0 = constant).",
    )
    rotation_speed: tuple[float, float] = Field(
        default=(0.0, 0.0),
        description="Per-particle angular velocity range (deg/s).",
    )
    seed: int = Field(
        default=42,
        ge=0,
        description="RNG seed for deterministic emission.",
    )

    @field_validator("color_start", "color_end")
    @classmethod
    def _color(cls, v: str | None) -> str | None:
        return _validate_css_color(v) if v else v

    @field_validator("lifetime", "speed", "particle_size", "rotation_speed")
    @classmethod
    def _range(cls, v: tuple[float, float]) -> tuple[float, float]:
        if v[0] > v[1]:
            raise ValueError(f"Range min > max: {v}")
        return v


class FractalNoiseLayer(_LayerBase):
    """Procedural FBM (Fractal Brownian Motion) noise — composited as a
    static RGBA sprite. Excellent for organic backgrounds, smoky clouds,
    plasma fields, or vein/ridge textures behind UI/social-ad overlays.

    The noise field is rendered ONCE (cached). Animate it via the standard
    ``transform`` (slow ``scale`` / ``position`` drift) or ``opacity`` — for
    a true flowing noise, set ``flow_speed`` > 0 to shift sampling offsets
    per frame (more expensive).
    """

    type: Literal["fractal_noise"]
    width: float = Field(default=1920.0, gt=0.0)
    height: float = Field(default=1080.0, gt=0.0)
    seed: int = Field(default=0, ge=0)
    octaves: int = Field(
        default=5,
        ge=1,
        le=10,
        description="Number of FBM octaves. More = richer detail, slower.",
    )
    scale: float = Field(
        default=160.0,
        gt=0.0,
        description="Base feature size in px (largest octave wavelength).",
    )
    persistence: float = Field(
        default=0.5,
        gt=0.0,
        le=1.0,
        description="Amplitude multiplier between successive octaves.",
    )
    lacunarity: float = Field(
        default=2.0,
        gt=1.0,
        le=4.0,
        description="Frequency multiplier between successive octaves.",
    )
    color_low: str = Field(
        default="#0F172A",
        description="Color at noise value 0 (low / valleys).",
    )
    color_high: str = Field(
        default="#6366F1",
        description="Color at noise value 1 (high / peaks).",
    )
    contrast: float = Field(
        default=1.0,
        gt=0.0,
        le=4.0,
        description="Contrast around midpoint (0.5). 1 = unchanged.",
    )
    brightness: float = Field(
        default=0.0,
        ge=-1.0,
        le=1.0,
        description="Constant added to the noise field before clipping.",
    )
    ridge: bool = Field(
        default=False,
        description="When True, apply 1-|2v-1| to produce vein/ridge patterns.",
    )
    flow_speed: float = Field(
        default=0.0,
        ge=0.0,
        le=200.0,
        description="If > 0, scrolls the noise field by N px/sec (per-frame "
        "regen — slower). 0 = static sprite (cached, fast).",
    )

    @field_validator("color_low", "color_high")
    @classmethod
    def _color(cls, v: str) -> str:
        return _validate_css_color(v)


class ReactLayer(_LayerBase):
    """Plug a self-contained ReactJS component (.tsx/.jsx with a default
    export) into the timeline. The component is bundled with ``bun``,
    mounted in a headless browser at the layer's bounding-box size, and
    captured as transparent RGBA — once for ``mode: static``, or as a
    sprite sequence over the layer duration for ``mode: animated``.

    The component receives the ``props`` dict as React props (must be
    JSON-serializable). All bundling/screenshot output is cached on disk
    by a content hash, so unchanged components are reused instantly.
    """

    type: Literal["react"]
    src: str = Field(
        min_length=1,
        description="Path to a .tsx/.jsx file with a default export. "
        "Relative paths are resolved against the YAML file's directory.",
    )
    props: dict[str, Any] = Field(
        default_factory=dict,
        description="JSON-serializable props passed to the component.",
    )
    width: int = Field(default=512, gt=0, le=8192)
    height: int = Field(default=512, gt=0, le=8192)
    css: str | None = Field(
        default=None,
        description="Optional path to a CSS file (relative to YAML) injected "
        "into the sandbox. Use this for Tailwind output, design tokens, etc.",
    )
    mode: Literal["static", "animated"] = Field(
        default="static",
        description="'static' = single screenshot (cached). 'animated' = "
        "capture a sprite per output frame so the component can animate.",
    )
    capture_fps: int = Field(
        default=30,
        ge=1,
        le=60,
        description="Frame rate for ``mode: animated`` sprite capture.",
    )
    device_scale_factor: float = Field(
        default=2.0,
        ge=1.0,
        le=4.0,
        description="Browser device scale factor (oversample for crispness).",
    )
    wait_selector: str | None = Field(
        default=None,
        description="Optional CSS selector to wait for before screenshotting "
        "(e.g. '.loaded'). Defaults to waiting for #root to have children.",
    )
    settle_ms: int = Field(
        default=120,
        ge=0,
        le=5000,
        description="Extra delay (ms) after mount before the first capture "
        "(let fonts / images / animations stabilize).",
    )


class PrecompLayer(_LayerBase):
    """Reference to a pre-composition (a named ``Precomp`` defined at the
    timeline level). The precomp is rendered into its own RGBA canvas at
    each parent frame, then placed as a sprite on the parent timeline.
    The parent ``transform`` / ``animators`` apply to the WHOLE precomp
    as a single unit (rotate, scale, move groups of layers at once)."""

    type: Literal["precomp"]
    source: str = Field(
        min_length=1,
        description="Precomp id (key in ``Timeline.precomps``).",
    )
    width: float | None = Field(
        default=None,
        gt=0.0,
        description="Display width (px). Defaults to the precomp's native width.",
    )
    height: float | None = Field(
        default=None,
        gt=0.0,
        description="Display height (px). Defaults to the precomp's native height.",
    )
    time_offset: float = Field(
        default=0.0,
        description="Shift the precomp's internal clock (seconds). At parent "
        "time ``t``, the precomp is sampled at ``(t - start) + time_offset``.",
    )


Layer = Annotated[
    TextLayer
    | ShapeLayer
    | ImageLayer
    | NullLayer
    | AdjustmentLayer
    | PrecompLayer
    | ParticleEmitter
    | SpotlightLayer
    | PolylineLayer
    | FractalNoiseLayer
    | ReactLayer,
    Field(discriminator="type"),
]


# ── Precomp (nested composition) ─────────────────────────────────────────────


class Precomp(_StrictBase):
    """A named sub-composition rendered into its own RGBA canvas, then used
    as a sprite by ``PrecompLayer``. Layers inside a precomp can parent to
    each other but NOT to layers outside the precomp."""

    width: int = Field(default=1920, gt=0, le=8192)
    height: int = Field(default=1080, gt=0, le=8192)
    duration: float = Field(
        default=10.0,
        gt=0.0,
        description="Internal duration (seconds). When the parent samples "
        "beyond this, the precomp is held on its last visible frame.",
    )
    fps: int = Field(default=30, gt=0, le=120)
    layers: list[Layer] = Field(default_factory=list)

    @field_validator("layers")
    @classmethod
    def _validate_inner(cls, v: list[Any]) -> list[Any]:
        ids = [layer.id for layer in v]
        if len(ids) != len(set(ids)):
            raise ValueError("Precomp layer ids must be unique within the precomp.")
        id_set = set(ids)
        for layer in v:
            if layer.parent and layer.parent not in id_set:
                raise ValueError(
                    f"Precomp layer '{layer.id}' has unknown parent "
                    f"'{layer.parent}' (parents must live in the same precomp)."
                )
        return v


# ── Timeline ─────────────────────────────────────────────────────────────────


class DepthOfField(_StrictBase):
    """Blur layers as a function of how far their ``position_z`` sits from the
    focal plane — the missing piece that makes ``camera_3d`` scenes look shot
    rather than drawn."""

    focus_z: float = Field(default=0.0, description="World z of the focal plane.")
    focus_z_kfs: list[Keyframe] | None = Field(
        default=None, description="Rack focus: animate the focal plane."
    )
    aperture: float = Field(
        default=1.0,
        gt=0.0,
        le=20.0,
        description="Blur per 100 world-units of defocus, in pixels.",
    )
    max_blur: float = Field(default=24.0, ge=0.0, le=200.0)


CameraPreset = Literal["orbit", "dolly", "push_in", "pull_out", "vertigo"]


class Camera3D(_StrictBase):
    """AE-style perspective camera (Phase 8).

    The camera is a pin-hole at ``position``. ``focal_length`` controls how
    strongly perspective compresses depth. With the default
    ``position = [960, 540, -1000]`` and ``focal_length = 1000``, a layer at
    ``position_z = 0`` is rendered identically to a 2D layer (scale 1, no
    parallax). Layers with smaller ``z`` appear closer (bigger); larger ``z``
    farther (smaller).
    """

    position: list[float] = Field(
        default_factory=lambda: [960.0, 540.0, -1000.0],
        description="[x, y, z] world position of the camera.",
    )
    focal_length: float = Field(
        default=1000.0,
        gt=0.0,
        description="Pin-hole focal length in pixels. Larger = flatter view.",
    )
    animate_position_x: list[Keyframe] | None = None
    animate_position_y: list[Keyframe] | None = None
    animate_position_z: list[Keyframe] | None = None
    animate_focal_length: list[Keyframe] | None = None
    move: CameraPreset | None = Field(
        default=None,
        description="Ready-made camera move, expanded into keyframes: ``orbit`` "
        "(circle the scene), ``dolly`` (lateral travelling), ``push_in`` / "
        "``pull_out``, ``vertigo`` (dolly-zoom — z and focal length in "
        "opposition). Ignored for any axis you keyframe yourself.",
    )
    move_duration: float = Field(default=6.0, gt=0.0, description="Length of the preset move.")
    move_start: float = Field(default=0.0, ge=0.0)
    move_amount: float = Field(
        default=400.0,
        description="Move magnitude: orbit/dolly radius, or dolly distance in world units.",
    )
    move_ease: Easing = "ease-in-out"
    depth_of_field: DepthOfField | None = Field(
        default=None,
        description="Defocus layers by their distance to the focal plane.",
    )

    @field_validator(
        "animate_position_x",
        "animate_position_y",
        "animate_position_z",
        "animate_focal_length",
    )
    @classmethod
    def _sorted_kfs(cls, v: list[Any] | None) -> list[Any] | None:
        if v is None:
            return v
        return sorted(v, key=lambda k: k.t)

    @field_validator("position")
    @classmethod
    def _len3(cls, v: list[float]) -> list[float]:
        if len(v) != 3:
            raise ValueError("Camera3D.position must be [x, y, z].")
        return v

    @model_validator(mode="after")
    def _expand_move(self) -> Camera3D:
        """Turn ``move`` into real keyframe tracks (only on untouched axes)."""
        if self.move is None:
            return self
        t0, dur, amt = self.move_start, self.move_duration, self.move_amount
        x0, y0, z0 = self.position
        f0 = self.focal_length
        ease = self.move_ease
        steps = 24

        def _track(fn: Any) -> list[Keyframe]:
            return [
                Keyframe(
                    t=t0 + dur * (i / steps),
                    v=fn(i / steps),
                    ease="linear" if self.move == "orbit" else ease,
                )
                for i in range(steps + 1)
            ]

        if self.move == "orbit":
            if self.animate_position_x is None:
                self.animate_position_x = _track(lambda u: x0 + amt * math.sin(2 * math.pi * u))
            if self.animate_position_z is None:
                self.animate_position_z = _track(
                    lambda u: z0 + amt * (math.cos(2 * math.pi * u) - 1.0)
                )
        elif self.move == "dolly":
            if self.animate_position_x is None:
                self.animate_position_x = [
                    Keyframe(t=t0, v=x0 - amt / 2, ease=ease),
                    Keyframe(t=t0 + dur, v=x0 + amt / 2, ease=ease),
                ]
        elif self.move in ("push_in", "pull_out"):
            sign = 1.0 if self.move == "push_in" else -1.0
            if self.animate_position_z is None:
                self.animate_position_z = [
                    Keyframe(t=t0, v=z0, ease=ease),
                    Keyframe(t=t0 + dur, v=z0 + sign * amt, ease=ease),
                ]
        elif self.move == "vertigo":
            # Dolly in while zooming out: subject size holds, background swims.
            if self.animate_position_z is None:
                self.animate_position_z = [
                    Keyframe(t=t0, v=z0, ease=ease),
                    Keyframe(t=t0 + dur, v=z0 + amt, ease=ease),
                ]
            if self.animate_focal_length is None:
                # Keep f / |z| constant so the focal plane stays the same size.
                ratio = max(1e-3, abs(z0 + amt)) / max(1e-3, abs(z0))
                self.animate_focal_length = [
                    Keyframe(t=t0, v=f0, ease=ease),
                    Keyframe(t=t0 + dur, v=max(1.0, f0 * ratio), ease=ease),
                ]
        return self


class Stagger(_StrictBase):
    """Duplicate one template layer over a list of items, laid out on a grid,
    each copy starting ``delay`` seconds after the previous one.

    This is the cascade-in of a row of cards / feature bullets in a handful of
    YAML lines instead of hundreds of hand-written keyframes.
    """

    template: Layer = Field(
        description="Layer used as the blueprint. Its ``id`` becomes the id prefix, "
        "its ``transform.position`` the grid origin."
    )
    items: list[dict[str, Any]] = Field(
        min_length=1,
        description="One dict of field overrides per copy, e.g. "
        "``[{content: 'Fast'}, {content: 'Secure'}]``. Use ``{}`` for a plain repeat.",
    )
    delay: float = Field(default=0.15, ge=0.0, description="Seconds between two copies.")
    columns: int = Field(default=1, ge=1, le=64)
    spacing: list[float] = Field(
        default_factory=lambda: [0.0, 120.0],
        description="[dx, dy] in pixels between grid cells.",
    )
    reverse: bool = Field(default=False, description="Cascade from the last item backwards.")

    @field_validator("spacing")
    @classmethod
    def _len2(cls, v: list[float]) -> list[float]:
        if len(v) != 2:
            raise ValueError("Stagger.spacing must be [dx, dy].")
        return v


class Sequence(_StrictBase):
    """Chain existing layers one after the other with an optional overlap and
    crossfade — an auto slideshow without hand-computed in/out points."""

    layers: list[str] = Field(min_length=2, description="Layer ids, in play order.")
    start: float = Field(default=0.0, ge=0.0)
    duration: float = Field(default=3.0, gt=0.0, description="On-screen time per layer.")
    overlap: float = Field(default=0.0, ge=0.0, description="Seconds two layers share.")
    fade: float = Field(
        default=0.0,
        ge=0.0,
        description="Crossfade length (seconds). Injects opacity keyframes.",
    )


class LowerThird(_StrictBase):
    """A broadcast lower-third (or a pinned callout) expanded into real layers.

    One block yields the surface card, the accent bar, the title, the optional
    subtitle and a rule that draws itself in — with matching in/out animations
    on all of them. Bind ``title``/``subtitle`` to a JSON file through
    ``title_binding`` / ``subtitle_binding`` to drive the copy from data.

    ``style: callout`` swaps the card for a compact pill and draws a leader
    line to ``point``, which pairs naturally with a ``tracker`` on the
    generated layers.
    """

    id: str = Field(min_length=1, description="Prefix for the generated layer ids.")
    title: str = Field(default="Title", min_length=1)
    subtitle: str | None = None
    start: TimeRef = Field(default=0.0, description="Seconds, or a ``@beat[n]`` marker.")
    duration: float = Field(default=4.0, gt=0.0)
    style: Literal["bar", "minimal", "callout"] = "bar"
    position: list[float] = Field(
        default_factory=lambda: [140.0, 860.0],
        description="Left edge / vertical centre of the block, in canvas pixels.",
    )
    point: list[float] | None = Field(
        default=None,
        description="``style: callout`` only — the point the leader line aims at.",
    )
    width: float = Field(default=760.0, gt=0.0)
    height: float = Field(default=132.0, gt=0.0)
    accent: str = Field(default="#6366F1")
    surface: str = Field(default="#111827E6")
    title_color: str = Field(default="#FFFFFF")
    subtitle_color: str = Field(default="#9CA3AF")
    title_size: int = Field(default=46, gt=0)
    subtitle_size: int = Field(default=26, gt=0)
    font_family: str = "Inter"
    in_duration: float = Field(default=0.55, gt=0.0)
    out_duration: float = Field(default=0.4, gt=0.0)
    title_binding: DataBinding | None = Field(
        default=None,
        description="Fill the title from JSON. ``target`` is forced to ``content``.",
    )
    subtitle_binding: DataBinding | None = None

    @field_validator("start")
    @classmethod
    def _time_ref(cls, v: Any) -> Any:
        return _validate_time_ref(v)

    @field_validator("accent", "surface", "title_color", "subtitle_color")
    @classmethod
    def _color(cls, v: str) -> str:
        return _validate_css_color(v)

    @field_validator("position", "point")
    @classmethod
    def _len2(cls, v: list[float] | None) -> list[float] | None:
        if v is not None and len(v) != 2:
            raise ValueError("LowerThird position/point must be [x, y].")
        return v

    @model_validator(mode="after")
    def _callout_needs_a_point(self) -> LowerThird:
        if self.style == "callout" and self.point is None:
            raise ValueError("style: callout requires a 'point' to aim the leader line at.")
        return self

    def expand(self) -> list[Any]:
        """Build the concrete layers for this preset."""
        x, y = float(self.position[0]), float(self.position[1])
        start = self.start
        dur = self.duration
        fade_out_at = max(self.in_duration, dur - self.out_duration)
        has_sub = bool(self.subtitle or self.subtitle_binding)
        bar_w = 6.0
        text_x = x + 34.0
        title_y = y - (20.0 if has_sub else 0.0)

        def life(delay: float = 0.0) -> list[Keyframe]:
            """Fade in after ``delay``, hold, fade out before the out-point."""
            rise = min(self.in_duration, max(0.05, fade_out_at - delay - 0.01))
            return [
                Keyframe(t=delay, v=0.0, ease="ease-out"),
                Keyframe(t=delay + rise, v=1.0, ease="linear"),
                Keyframe(t=fade_out_at, v=1.0, ease="ease-in"),
                Keyframe(t=dur, v=0.0),
            ]

        def slide(delay: float, from_dx: float) -> PropertyTrack:
            return PropertyTrack(
                property="position_x",
                keyframes=[
                    Keyframe(t=delay, v=text_x + from_dx, ease="ease-out"),
                    Keyframe(t=delay + self.in_duration, v=text_x),
                ],
            )

        layers: list[Any] = []
        card_w = self.width if self.style == "bar" else self.width * 0.62

        if self.style == "callout" and self.point is not None:
            # Leave from the edge facing the target, and draw under the card.
            px = float(self.point[0])
            anchor_x = x + card_w if px > x + card_w else x
            layers.append(
                PolylineLayer(
                    type="polyline",
                    id=f"{self.id}_leader",
                    points=[[anchor_x, y], [px, float(self.point[1])]],
                    stroke=self.accent,
                    stroke_width=3.0,
                    start=start,
                    duration=dur,
                    trim_end_kfs=[
                        Keyframe(t=0.0, v=0.0, ease="ease-out"),
                        Keyframe(t=self.in_duration, v=1.0),
                    ],
                    animators=[PropertyTrack(property="opacity", keyframes=life())],
                )
            )

        if self.style in ("bar", "callout"):
            layers.append(
                ShapeLayer(
                    type="shape",
                    id=f"{self.id}_bg",
                    shape="rectangle",
                    width=card_w,
                    height=self.height,
                    fill=self.surface,
                    corner_radius=14.0,
                    start=start,
                    duration=dur,
                    transform=Transform(position=[x, y], anchor=[0.0, 0.5]),
                    animators=[PropertyTrack(property="opacity", keyframes=life())],
                    fx=LayerFX(
                        reveal=Reveal(
                            type="linear",
                            duration=self.in_duration,
                            feather=12.0,
                        )
                    ),
                )
            )

        layers.append(
            ShapeLayer(
                type="shape",
                id=f"{self.id}_accent",
                shape="rectangle",
                width=bar_w,
                height=self.height * 0.62,
                fill=self.accent,
                corner_radius=bar_w / 2.0,
                start=start,
                duration=dur,
                transform=Transform(position=[x + 16.0, y], anchor=[0.5, 0.5]),
                animators=[
                    PropertyTrack(property="opacity", keyframes=life(0.05)),
                    PropertyTrack(
                        property="scale",
                        keyframes=[
                            Keyframe(t=0.05, v=0.05, ease="ease-out"),
                            Keyframe(t=0.05 + self.in_duration, v=1.0),
                        ],
                    ),
                ],
            )
        )

        title = TextLayer(
            type="text",
            id=f"{self.id}_title",
            content=self.title,
            font_family=self.font_family,
            font_size=self.title_size,
            color=self.title_color,
            align="left",
            start=start,
            duration=dur,
            transform=Transform(position=[text_x, title_y], anchor=[0.0, 0.5]),
            animators=[
                PropertyTrack(property="opacity", keyframes=life(0.12)),
                slide(0.12, -36.0),
            ],
        )
        if self.title_binding is not None:
            title.data_bindings = [self.title_binding.model_copy(update={"target": "content"})]
        layers.append(title)

        if has_sub:
            sub = TextLayer(
                type="text",
                id=f"{self.id}_subtitle",
                content=self.subtitle or " ",
                font_family=self.font_family,
                font_size=self.subtitle_size,
                font_weight="normal",
                color=self.subtitle_color,
                align="left",
                start=start,
                duration=dur,
                transform=Transform(position=[text_x, y + 28.0], anchor=[0.0, 0.5]),
                animators=[
                    PropertyTrack(property="opacity", keyframes=life(0.2)),
                    slide(0.2, -28.0),
                ],
            )
            if self.subtitle_binding is not None:
                sub.data_bindings = [self.subtitle_binding.model_copy(update={"target": "content"})]
            layers.append(sub)

        rule_y = y + self.height * 0.5 - 10.0
        layers.append(
            PolylineLayer(
                type="polyline",
                id=f"{self.id}_rule",
                points=[[text_x, rule_y], [text_x + self.width * 0.52, rule_y]],
                stroke=self.accent,
                stroke_width=3.0,
                line_cap="round",
                start=start,
                duration=dur,
                trim_end_kfs=[
                    Keyframe(t=0.18, v=0.0, ease="ease-out"),
                    Keyframe(t=0.18 + self.in_duration * 1.4, v=1.0),
                ],
                animators=[PropertyTrack(property="opacity", keyframes=life(0.18))],
            )
        )
        return layers


class Timeline(_StrictBase):
    """An After-Effects-style overlay timeline composited on top of the
    captured browser video."""

    fps: int = Field(
        default=30,
        gt=0,
        le=120,
        description="Sampling rate for animator interpolation. Independent of "
        "the underlying video FPS (which is preserved by the compositor).",
    )
    layers: list[Layer] = Field(default_factory=list)
    camera_3d: Camera3D | None = Field(
        default=None,
        description="Optional perspective camera (Phase 8). When defined, "
        "layers with non-zero ``position_z`` are projected and z-sorted.",
    )
    precomps: dict[str, Precomp] = Field(
        default_factory=dict,
        description="Named pre-compositions referenceable by ``PrecompLayer``. "
        "Precomps may nest other precomps as long as there is no cycle.",
    )
    staggers: list[Stagger] = Field(
        default_factory=list,
        description="Data-driven layer generators: one template × N items, laid "
        "out on a grid with an incremental delay. Expanded into real layers.",
    )
    lower_thirds: list[LowerThird] = Field(
        default_factory=list,
        description="Broadcast lower-third / callout presets. Each one expands "
        "into a card + accent bar + title + subtitle + a rule that draws in.",
    )
    sequences: list[Sequence] = Field(
        default_factory=list,
        description="Auto-chain existing layers with overlap + crossfade.",
    )
    beat_sync: BeatSync | None = Field(
        default=None,
        description="Beat grid that ``@beat[n]`` start markers resolve against.",
    )

    @field_validator("layers")
    @classmethod
    def _unique_ids(cls, v: list[Any]) -> list[Any]:
        ids = [layer.id for layer in v]
        if len(ids) != len(set(ids)):
            raise ValueError("Layer ids must be unique within a timeline.")
        # Validate parent references and no cycles
        id_set = set(ids)
        for layer in v:
            if layer.parent and layer.parent not in id_set:
                raise ValueError(f"Layer '{layer.id}' has unknown parent '{layer.parent}'.")
        # Cycle detection
        parents = {layer.id: layer.parent for layer in v}
        for start_id in ids:
            seen: set[str] = set()
            cur: str | None = start_id
            while cur is not None:
                if cur in seen:
                    raise ValueError(f"Parent cycle detected involving layer '{cur}'.")
                seen.add(cur)
                cur = parents.get(cur)
        # Track-matte references must point to other existing layers
        for layer in v:
            if layer.track_matte is not None:
                if layer.track_matte.source == layer.id:
                    raise ValueError(f"Layer '{layer.id}' cannot use itself as track matte.")
                if layer.track_matte.source not in id_set:
                    raise ValueError(
                        f"Layer '{layer.id}' track_matte references unknown "
                        f"layer '{layer.track_matte.source}'."
                    )
        return v

    @model_validator(mode="after")
    def _resolve_beat_markers(self) -> Timeline:
        """Turn every ``@beat[n]`` start into real seconds.

        Runs before the controllers expand so generated layers inherit plain
        numbers — nothing downstream ever sees a token.
        """
        holders: list[Any] = [*self.layers, *self.lower_thirds]
        holders += [st.template for st in self.staggers]
        for pc in self.precomps.values():
            holders += pc.layers
        pending = [h for h in holders if _parse_beat_ref(h.start) is not None]
        if not pending:
            return self
        if self.beat_sync is None:
            raise ValueError(
                "A layer uses a '@beat[...]' marker but the timeline has no "
                "'beat_sync' block (needs an audio 'source' or a 'bpm')."
            )
        grid = self._beat_grid()
        for holder in pending:
            index, nudge = _parse_beat_ref(holder.start)  # type: ignore[misc]
            holder.start = max(0.0, _sample_beat_grid(grid, index) + nudge)
        return self

    def _beat_grid(self) -> list[float]:
        from demodsl.effects.timeline.beats import beat_grid, detect_beats

        bs = self.beat_sync
        assert bs is not None
        if bs.source is None:
            return beat_grid(bs.bpm or 120.0, bs.grid_duration, bs.offset or 0.0, bs.subdivision)
        path = Path(bs.source)
        if not path.is_file():
            raise ValueError(
                f"beat_sync source not found: {bs.source!r} (resolved to "
                f"{path.resolve()}). Use an absolute path, or set 'bpm' to build "
                "the grid without analysing audio."
            )
        return detect_beats(
            path,
            bpm=bs.bpm,
            offset=bs.offset,
            subdivision=bs.subdivision,
            max_duration=bs.grid_duration,
        )

    @model_validator(mode="after")
    def _expand_controllers(self) -> Timeline:
        """Materialise ``staggers`` into real layers, then apply ``sequences``."""
        for lt in self.lower_thirds:
            self.layers.extend(lt.expand())
        for st in self.staggers:
            n = len(st.items)
            existing = {layer.id for layer in self.layers}
            for i, item in enumerate(st.items):
                order = (n - 1 - i) if st.reverse else i
                data = st.template.model_dump()
                data.update(item)
                data["id"] = f"{st.template.id}_{i}"
                if data["id"] in existing:
                    raise ValueError(
                        f"Stagger generated a duplicate layer id '{data['id']}' — "
                        "rename the template or the conflicting layer."
                    )
                existing.add(data["id"])
                tr = dict(data.get("transform") or {})
                pos = list(tr.get("position") or [960.0, 540.0])
                dx = (i % st.columns) * st.spacing[0]
                dy = (i // st.columns) * st.spacing[1]
                tr["position"] = [pos[0] + dx, pos[1] + dy]
                data["transform"] = tr
                # Position animators are absolute, so they would drag every copy
                # back onto the template's cell — shift their values too.
                for track in data.get("animators") or []:
                    prop = track.get("property")
                    if prop not in ("position", "position_x", "position_y"):
                        continue
                    for kf in track.get("keyframes") or []:
                        v = kf.get("v")
                        if prop == "position" and isinstance(v, list) and len(v) >= 2:
                            kf["v"] = [v[0] + dx, v[1] + dy]
                        elif prop == "position_x":
                            kf["v"] = float(v) + dx
                        elif prop == "position_y":
                            kf["v"] = float(v) + dy
                data["start"] = float(data.get("start") or 0.0) + order * st.delay
                self.layers.append(type(st.template)(**data))

        if self.sequences:
            by_id = {layer.id: layer for layer in self.layers}
            for seq in self.sequences:
                step = max(1e-3, seq.duration - seq.overlap)
                fade = min(seq.fade, seq.duration / 2.0)
                for i, lid in enumerate(seq.layers):
                    layer = by_id.get(lid)
                    if layer is None:
                        raise ValueError(f"Sequence references unknown layer '{lid}'.")
                    layer.start = seq.start + i * step
                    layer.duration = seq.duration
                    if fade <= 0.0:
                        continue
                    times = [0.0, fade, seq.duration - fade, seq.duration]
                    values = [0.0, 1.0, 1.0, 0.0]
                    kfs = [
                        Keyframe(t=t, v=v, ease="ease-in-out")
                        for t, v in zip(times, values)
                        if t == times[0] or t > 0
                    ]
                    # Drop duplicate times (short clips where fade == duration/2).
                    deduped: list[Keyframe] = []
                    for kf in kfs:
                        if deduped and abs(kf.t - deduped[-1].t) < 1e-6:
                            deduped[-1] = kf
                        else:
                            deduped.append(kf)
                    layer.animators = [a for a in layer.animators if a.property != "opacity"] + [
                        PropertyTrack(property="opacity", keyframes=deduped)
                    ]

        ids = [layer.id for layer in self.layers]
        if len(ids) != len(set(ids)):
            raise ValueError("Layer ids must be unique within a timeline.")
        id_set = set(ids)
        for layer in self.layers:
            if layer.parent and layer.parent not in id_set:
                raise ValueError(f"Layer '{layer.id}' has unknown parent '{layer.parent}'.")
            flip = getattr(layer, "flip", None)
            if flip is not None and flip.back and flip.back not in id_set:
                raise ValueError(
                    f"Layer '{layer.id}' flip.back references unknown layer '{flip.back}'."
                )
            fx = getattr(layer, "fx", None)
            if fx is not None and fx.displacement is not None:
                if fx.displacement.source == layer.id:
                    raise ValueError(f"Layer '{layer.id}' cannot displace itself.")
                if fx.displacement.source not in id_set:
                    raise ValueError(
                        f"Layer '{layer.id}' displacement references unknown "
                        f"layer '{fx.displacement.source}'."
                    )
            if fx is not None and fx.reveal is not None and fx.reveal.map_source:
                if fx.reveal.map_source == layer.id:
                    raise ValueError(f"Layer '{layer.id}' cannot use itself as a wipe map.")
                if fx.reveal.map_source not in id_set:
                    raise ValueError(
                        f"Layer '{layer.id}' gradient wipe references unknown "
                        f"layer '{fx.reveal.map_source}'."
                    )
        return self

    @model_validator(mode="after")
    def _validate_precomps(self) -> Timeline:
        precomp_ids = set(self.precomps)

        def _check_layer_refs(layers: list[Any], scope: str) -> None:
            for layer in layers:
                if getattr(layer, "type", None) == "precomp":
                    if layer.source not in precomp_ids:
                        raise ValueError(
                            f"{scope} layer '{layer.id}' references unknown "
                            f"precomp '{layer.source}'. Defined precomps: "
                            f"{sorted(precomp_ids) or '∅'}."
                        )

        _check_layer_refs(self.layers, "Top-level")
        for name, pc in self.precomps.items():
            _check_layer_refs(pc.layers, f"Precomp '{name}'")

        # Detect precomp cycles via DFS over precomp references.
        graph: dict[str, set[str]] = {
            name: {layer.source for layer in pc.layers if getattr(layer, "type", None) == "precomp"}
            for name, pc in self.precomps.items()
        }
        WHITE, GRAY, BLACK = 0, 1, 2
        color = dict.fromkeys(graph, WHITE)

        def dfs(n: str) -> None:
            color[n] = GRAY
            for m in graph.get(n, ()):
                if color.get(m) == GRAY:
                    raise ValueError(f"Precomp reference cycle detected involving '{m}'.")
                if color.get(m) == WHITE:
                    dfs(m)
            color[n] = BLACK

        for n in graph:
            if color[n] == WHITE:
                dfs(n)
        return self
