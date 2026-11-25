"""Pydantic v2 models for the DemoDSL DSL."""

from __future__ import annotations

import re
import warnings
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from demodsl.validators import (
    _validate_safe_path,
    _validate_url,
)

# ── Strict base ──────────────────────────────────────────────────────────────


class _StrictBase(BaseModel):
    model_config = ConfigDict(extra="forbid")


# ── Color validation ─────────────────────────────────────────────────────────

_HEX_COLOR = re.compile(r"^#(?:[0-9a-fA-F]{3,4}|[0-9a-fA-F]{6}|[0-9a-fA-F]{8})$")
_RGB_RGBA = re.compile(r"^rgba?\(\s*\d{1,3}\s*,\s*\d{1,3}\s*,\s*\d{1,3}\s*(?:,\s*[\d.]+\s*)?\)$")
_HSL_HSLA = re.compile(r"^hsla?\(\s*\d{1,3}\s*,\s*\d{1,3}%\s*,\s*\d{1,3}%\s*(?:,\s*[\d.]+\s*)?\)$")
_CSS_COLOR_NAMES = frozenset(
    {
        "aliceblue",
        "antiquewhite",
        "aqua",
        "aquamarine",
        "azure",
        "beige",
        "bisque",
        "black",
        "blanchedalmond",
        "blue",
        "blueviolet",
        "brown",
        "burlywood",
        "cadetblue",
        "chartreuse",
        "chocolate",
        "coral",
        "cornflowerblue",
        "cornsilk",
        "crimson",
        "cyan",
        "darkblue",
        "darkcyan",
        "darkgoldenrod",
        "darkgray",
        "darkgreen",
        "darkkhaki",
        "darkmagenta",
        "darkolivegreen",
        "darkorange",
        "darkorchid",
        "darkred",
        "darksalmon",
        "darkseagreen",
        "darkslateblue",
        "darkslategray",
        "darkturquoise",
        "darkviolet",
        "deeppink",
        "deepskyblue",
        "dimgray",
        "dodgerblue",
        "firebrick",
        "floralwhite",
        "forestgreen",
        "fuchsia",
        "gainsboro",
        "ghostwhite",
        "gold",
        "goldenrod",
        "gray",
        "green",
        "greenyellow",
        "honeydew",
        "hotpink",
        "indianred",
        "indigo",
        "ivory",
        "khaki",
        "lavender",
        "lavenderblush",
        "lawngreen",
        "lemonchiffon",
        "lightblue",
        "lightcoral",
        "lightcyan",
        "lightgoldenrodyellow",
        "lightgray",
        "lightgreen",
        "lightpink",
        "lightsalmon",
        "lightseagreen",
        "lightskyblue",
        "lightslategray",
        "lightsteelblue",
        "lightyellow",
        "lime",
        "limegreen",
        "linen",
        "magenta",
        "maroon",
        "mediumaquamarine",
        "mediumblue",
        "mediumorchid",
        "mediumpurple",
        "mediumseagreen",
        "mediumslateblue",
        "mediumspringgreen",
        "mediumturquoise",
        "mediumvioletred",
        "midnightblue",
        "mintcream",
        "mistyrose",
        "moccasin",
        "navajowhite",
        "navy",
        "oldlace",
        "olive",
        "olivedrab",
        "orange",
        "orangered",
        "orchid",
        "palegoldenrod",
        "palegreen",
        "paleturquoise",
        "palevioletred",
        "papayawhip",
        "peachpuff",
        "peru",
        "pink",
        "plum",
        "powderblue",
        "purple",
        "rebeccapurple",
        "red",
        "rosybrown",
        "royalblue",
        "saddlebrown",
        "salmon",
        "sandybrown",
        "seagreen",
        "seashell",
        "sienna",
        "silver",
        "skyblue",
        "slateblue",
        "slategray",
        "snow",
        "springgreen",
        "steelblue",
        "tan",
        "teal",
        "thistle",
        "tomato",
        "turquoise",
        "violet",
        "wheat",
        "white",
        "whitesmoke",
        "yellow",
        "yellowgreen",
        "transparent",
        "inherit",
        "currentcolor",
    }
)


def _validate_css_color(v: str) -> str:
    """Validate a CSS color string, raise ValueError on invalid."""
    stripped = v.strip()
    if stripped.lower() in _CSS_COLOR_NAMES:
        return stripped
    if _HEX_COLOR.match(stripped):
        return stripped
    if _RGB_RGBA.match(stripped):
        return stripped
    if _HSL_HSLA.match(stripped):
        return stripped
    raise ValueError(
        f"Invalid CSS color: {v!r}. "
        f"Accepted formats: hex (#abc, #aabbcc), rgb(), rgba(), hsl(), hsla(), named colors."
    )


def _validate_css_color_list(v: list[str]) -> list[str]:
    """Validate each color in a list."""
    return [_validate_css_color(c) for c in v]


# ── Metadata ──────────────────────────────────────────────────────────────────


class Metadata(_StrictBase):
    title: str
    description: str | None = None
    author: str | None = None
    version: str | None = None


# ── Voice (TTS) ──────────────────────────────────────────────────────────────


class VoiceConfig(_StrictBase):
    engine: Literal[
        "elevenlabs",
        "google",
        "azure",
        "aws_polly",
        "openai",
        "gradium",
        "cosyvoice",
        "coqui",
        "piper",
        "local_openai",
        "espeak",
        "gtts",
        "voxtral",
        "custom",
    ] = "elevenlabs"
    voice_id: str = Field(default="josh", description="ElevenLabs voice preset name")
    speed: float = Field(default=1.0, gt=0, le=10.0)
    pitch: int = Field(default=0, ge=-100, le=100)
    reference_audio: str | None = None  # path to .wav/.mp3 for voice cloning
    narration_gap: float = Field(
        default=0.3,
        ge=0.0,
        le=10.0,
        description="Minimum gap in seconds between narration clips to prevent overlap.",
    )
    collision_strategy: Literal["warn", "shift", "truncate"] = Field(
        default="warn",
        description=(
            "How to handle narration collisions: "
            "'warn' logs only, 'shift' delays the next clip, "
            "'truncate' fades out the previous clip."
        ),
    )

    @field_validator("reference_audio")
    @classmethod
    def _safe_reference_audio(cls, v: str | None) -> str | None:
        if v is not None:
            return _validate_safe_path(v)
        return v


# ── Audio ─────────────────────────────────────────────────────────────────────


class BackgroundMusic(_StrictBase):
    file: str
    volume: float = Field(default=0.3, ge=0.0, le=1.0)
    ducking_mode: Literal["none", "light", "moderate", "heavy"] = "moderate"
    loop: bool = True

    @field_validator("file")
    @classmethod
    def _safe_file(cls, v: str) -> str:
        return _validate_safe_path(v)


class VoiceProcessing(_StrictBase):
    normalize: bool = True
    target_dbfs: int = -20
    remove_silence: bool = True
    silence_threshold: int = -40
    min_silence_duration: float = Field(
        default=0.5,
        ge=0.1,
        le=10.0,
        description="Minimum silence duration (seconds) to remove.",
    )
    enhance_clarity: bool = False
    enhance_warmth: bool = False
    noise_reduction: bool = False
    noise_reduction_strength: Literal["light", "moderate", "heavy", "auto"] = "moderate"
    de_ess: bool = False
    de_ess_intensity: float = Field(
        default=0.5,
        ge=0.0,
        le=1.0,
        description="De-esser intensity (0=subtle, 1=aggressive).",
    )


class Compression(_StrictBase):
    threshold: int = -20
    ratio: float = Field(default=3.0, gt=0)
    attack: int = Field(default=5, ge=0)
    release: int = Field(default=50, ge=0)
    preset: Literal["voice", "podcast", "broadcast", "gentle", "custom"] | None = None


class EQBand(_StrictBase):
    """Parametric EQ band for custom equalization."""

    frequency: int = Field(gt=20, le=20000, description="Center frequency in Hz")
    gain: float = Field(ge=-24.0, le=24.0, description="Gain in dB")
    q: float = Field(default=1.0, gt=0, le=10.0, description="Q factor (bandwidth)")


class AudioEffects(_StrictBase):
    eq_preset: (
        Literal["podcast", "warm", "bright", "telephone", "radio", "deep", "custom"] | None
    ) = None
    eq_bands: list[EQBand] | None = Field(
        default=None,
        description="Custom EQ bands (only used when eq_preset='custom').",
    )
    reverb_preset: (
        Literal["none", "small_room", "large_room", "hall", "cathedral", "plate"] | None
    ) = None
    compression: Compression | None = None


class AudioConfig(_StrictBase):
    background_music: BackgroundMusic | None = None
    voice_processing: VoiceProcessing | None = None
    effects: AudioEffects | None = None


# ── Device Rendering ──────────────────────────────────────────────────────────


_BACKGROUND_PRESETS = (
    "solid",
    "gradient",
    "studio_floor",
    "spotlight",
    "warm_gradient",
    "cool_gradient",
    "sunset",
    "abstract_noise",
    "space",
    "space_dark",
)


class DeviceRendering(_StrictBase):
    device: str = "iphone_15_pro"
    orientation: Literal["portrait", "landscape"] = "portrait"
    quality: Literal["low", "medium", "high", "cinematic"] = "high"
    render_engine: Literal["eevee", "cycles"] = "eevee"
    camera_animation: str = "orbit_smooth"
    lighting: str = "studio"
    background_preset: str = "space"
    background_color: str = "#1a1a1a"
    background_gradient_color: str | None = None
    background_hdri: str | None = None
    camera_distance: float = Field(default=1.5, gt=0, le=10.0)
    camera_height: float = Field(default=0.0, ge=-5.0, le=5.0)
    rotation_speed: float = Field(default=1.0, gt=0, le=5.0)
    shadow: bool = True
    depth_of_field: bool = False
    dof_aperture: float = Field(default=2.8, gt=0, le=22.0)
    motion_blur: bool = False
    bloom: bool = False
    film_grain: float = Field(default=0.0, ge=0.0, le=1.0)

    @field_validator("background_preset")
    @classmethod
    def _valid_bg_preset(cls, v: str) -> str:
        if v not in _BACKGROUND_PRESETS:
            raise ValueError(
                f"Invalid background_preset '{v}'. Must be one of: {', '.join(_BACKGROUND_PRESETS)}"
            )
        return v

    @field_validator("background_color", "background_gradient_color")
    @classmethod
    def _valid_bg_color(cls, v: str | None) -> str | None:
        if v is not None:
            return _validate_css_color(v)
        return v

    @field_validator("background_hdri")
    @classmethod
    def _safe_hdri(cls, v: str | None) -> str | None:
        if v is not None:
            return _validate_safe_path(v)
        return v


# ── Video ─────────────────────────────────────────────────────────────────────


class Intro(_StrictBase):
    duration: float = Field(default=3.0, ge=0)
    type: str = "fade_in"
    text: str | None = None
    subtitle: str | None = None
    font_size: int = Field(default=60, gt=0)
    font_color: str = "#FFFFFF"
    background_color: str = "#1a1a1a"

    @field_validator("font_color", "background_color")
    @classmethod
    def _valid_color(cls, v: str) -> str:
        return _validate_css_color(v)


class Transitions(_StrictBase):
    type: Literal["crossfade", "slide", "zoom", "dissolve"] = "crossfade"
    duration: float = Field(default=0.5, ge=0, le=10.0)


class Watermark(_StrictBase):
    image: str
    position: Literal["top_left", "top_right", "bottom_left", "bottom_right", "center"] = (
        "bottom_right"
    )
    opacity: float = Field(default=0.7, ge=0.0, le=1.0)
    size: int = Field(default=100, gt=0, le=2000)

    @field_validator("image")
    @classmethod
    def _safe_image(cls, v: str) -> str:
        return _validate_safe_path(v)


class Outro(_StrictBase):
    duration: float = Field(default=4.0, ge=0)
    type: str = "fade_out"
    text: str | None = None
    subtitle: str | None = None
    cta: str | None = None


class VideoOptimization(_StrictBase):
    target_size_mb: int | None = None
    web_optimized: bool = True
    compression_level: Literal["low", "balanced", "high"] = "balanced"


class ColorCorrection(_StrictBase):
    """Manual color correction controls."""

    brightness: float = Field(default=0.0, ge=-1.0, le=1.0)
    contrast: float = Field(default=0.0, ge=-1.0, le=1.0)
    saturation: float = Field(default=1.0, ge=0.0, le=3.0)
    gamma: float = Field(default=1.0, ge=0.1, le=3.0)
    white_balance: Literal["auto", "daylight", "tungsten", "fluorescent", "cloudy"] | None = None
    temperature: int | None = Field(
        default=None,
        ge=2000,
        le=10000,
        description="Color temperature in Kelvin (overrides white_balance).",
    )


class SpeedRamp(_StrictBase):
    """Speed ramp configuration for a step."""

    start_speed: float = Field(default=1.0, gt=0, le=10.0)
    end_speed: float = Field(default=1.0, gt=0, le=10.0)
    ease: Literal["linear", "ease-in", "ease-out", "ease-in-out"] = "ease-in-out"


class PictureInPicture(_StrictBase):
    """Picture-in-Picture overlay configuration."""

    source: str  # path to video file
    position: Literal["top-left", "top-right", "bottom-left", "bottom-right"] = "bottom-right"
    size: float = Field(
        default=0.25,
        gt=0,
        le=1.0,
        description="Size as fraction of main video width.",
    )
    shape: Literal["rectangle", "circle", "rounded"] = "rounded"
    border_color: str = "#FFFFFF"
    border_width: int = Field(default=2, ge=0, le=20)
    opacity: float = Field(default=1.0, ge=0.0, le=1.0)

    @field_validator("source")
    @classmethod
    def _safe_source(cls, v: str) -> str:
        return _validate_safe_path(v)

    @field_validator("border_color")
    @classmethod
    def _valid_color(cls, v: str) -> str:
        return _validate_css_color(v)


class ChapterMarker(_StrictBase):
    """Manual chapter marker for video."""

    title: str
    timestamp: float = Field(ge=0)


class VideoConfig(_StrictBase):
    intro: Intro | None = None
    transitions: Transitions | None = None
    watermark: Watermark | None = None
    outro: Outro | None = None
    optimization: VideoOptimization | None = None
    color_correction: ColorCorrection | None = None
    pip: PictureInPicture | None = None
    frame_rate: int | None = Field(
        default=None,
        gt=0,
        le=120,
        description="Target frame rate (24, 30, 60).",
    )
    chapters: list[ChapterMarker] | None = None
    speed: float | None = Field(
        default=None,
        gt=0,
        le=10.0,
        description="Global playback speed multiplier.",
    )


# ── Scenarios ─────────────────────────────────────────────────────────────────


class Viewport(_StrictBase):
    width: int = Field(default=1920, gt=0)
    height: int = Field(default=1080, gt=0)


class Locator(_StrictBase):
    type: Literal[
        "css",
        "id",
        "xpath",
        "text",
        # Mobile-specific locator strategies
        "accessibility_id",
        "class_name",
        "android_uiautomator",
        "ios_predicate",
        "ios_class_chain",
    ] = "css"
    value: str


EffectType = Literal[
    "spotlight",
    "highlight",
    "confetti",
    "typewriter",
    "glow",
    "shockwave",
    "sparkle",
    "parallax",
    "cursor_trail",
    "cursor_trail_rainbow",
    "cursor_trail_comet",
    "cursor_trail_glow",
    "cursor_trail_line",
    "cursor_trail_particles",
    "cursor_trail_fire",
    "zoom_pulse",
    "ripple",
    "fade_in",
    "fade_out",
    "glitch",
    "neon_glow",
    "slide_in",
    "success_checkmark",
    "vignette",
    # Fun / celebration effects
    "emoji_rain",
    "fireworks",
    "bubbles",
    "snow",
    "star_burst",
    "party_popper",
    # Camera movement effects
    "drone_zoom",
    "ken_burns",
    "zoom_to",
    "dolly_zoom",
    "elastic_zoom",
    "camera_shake",
    "whip_pan",
    "rotate",
    # Cinematic effects
    "letterbox",
    "film_grain",
    "color_grade",
    "focus_pull",
    "tilt_shift",
    # New browser effects — text / interaction / visual
    "text_highlight",
    "text_scramble",
    "magnetic_hover",
    "tooltip_annotation",
    "morphing_background",
    "matrix_rain",
    "frosted_glass",
    # New post-effects — retro / stylised
    "crt_scanlines",
    "chromatic_aberration",
    "vhs_distortion",
    "pixel_sort",
    # New post-effects — depth & light
    "bloom",
    "bokeh_blur",
    "light_leak",
    # New post-effects — transitions
    "wipe",
    "iris",
    "dissolve_noise",
    # Speed / timing effects
    "speed_ramp",
    "freeze_frame",
    "reverse",
    # New overlays — utility
    "progress_bar",
    "countdown_timer",
    "callout_arrow",
]


# ── Effect parameter validation mapping ───────────────────────────────────────

EFFECT_VALID_PARAMS: dict[str, set[str]] = {
    # Browser effects
    "spotlight": {"intensity"},
    "highlight": {"color", "intensity"},
    "confetti": {"duration"},
    "typewriter": set(),
    "glow": {"color"},
    "shockwave": set(),
    "sparkle": {"duration"},
    "cursor_trail": {"simulate_mouse"},
    "cursor_trail_rainbow": {"simulate_mouse"},
    "cursor_trail_comet": {"simulate_mouse"},
    "cursor_trail_glow": {"color", "simulate_mouse"},
    "cursor_trail_line": {"simulate_mouse"},
    "cursor_trail_particles": {"simulate_mouse"},
    "cursor_trail_fire": {"simulate_mouse"},
    "ripple": set(),
    "neon_glow": {"color"},
    "success_checkmark": set(),
    "emoji_rain": {"duration"},
    "fireworks": {"duration"},
    "bubbles": {"duration"},
    "snow": {"duration"},
    "star_burst": {"duration"},
    "party_popper": {"duration"},
    "text_highlight": {"color"},
    "text_scramble": {"speed"},
    "magnetic_hover": {"intensity"},
    "tooltip_annotation": {"text", "color"},
    "morphing_background": {"colors"},
    "matrix_rain": {"color", "density", "speed", "duration"},
    "frosted_glass": {"intensity"},
    "progress_bar": {"color", "position", "intensity"},
    "countdown_timer": {"duration", "color", "position"},
    "callout_arrow": {"text", "color", "target_x", "target_y"},
    # Post effects
    "parallax": {"depth"},
    "zoom_pulse": {"scale"},
    "fade_in": {"duration"},
    "fade_out": {"duration"},
    "vignette": {"intensity"},
    "glitch": {"intensity"},
    "slide_in": {"duration"},
    "drone_zoom": {"scale", "target_x", "target_y"},
    "ken_burns": {"scale", "direction"},
    "zoom_to": {"scale", "target_x", "target_y"},
    "dolly_zoom": {"intensity"},
    "elastic_zoom": {"scale"},
    "camera_shake": {"intensity", "speed"},
    "whip_pan": {"direction"},
    "rotate": {"angle", "speed"},
    "letterbox": {"ratio"},
    "film_grain": {"intensity"},
    "color_grade": {"preset"},
    "focus_pull": {"direction", "intensity"},
    "tilt_shift": {"intensity", "focus_position"},
    "crt_scanlines": {"intensity", "line_spacing"},
    "chromatic_aberration": {"offset"},
    "vhs_distortion": {"intensity"},
    "pixel_sort": {"threshold", "direction"},
    "bloom": {"threshold", "radius", "intensity"},
    "bokeh_blur": {"focus_area", "radius"},
    "light_leak": {"color", "intensity", "speed"},
    "wipe": {"direction", "style"},
    "iris": {"direction"},
    "dissolve_noise": {"grain_size"},
    "speed_ramp": {"start_speed", "end_speed", "ease"},
    "freeze_frame": {"freeze_duration"},
    "reverse": set(),
}


class Effect(_StrictBase):
    type: EffectType
    duration: float | None = Field(default=None, ge=0)
    intensity: float | None = Field(default=None, ge=0, le=1.0)
    color: str | None = None
    speed: float | None = Field(default=None, gt=0)
    scale: float | None = Field(default=None, gt=0)
    depth: int | None = Field(default=None, ge=0)
    direction: str | None = None
    target_x: float | None = None
    target_y: float | None = None
    angle: float | None = None
    ratio: float | None = Field(default=None, gt=0)
    preset: str | None = None
    focus_position: float | None = Field(default=None, ge=0, le=1.0)
    threshold: float | None = None
    line_spacing: int | None = Field(default=None, gt=0)
    offset: int | None = None
    grain_size: int | None = Field(default=None, gt=0)
    focus_area: float | None = Field(default=None, ge=0, le=1.0)
    radius: float | None = Field(default=None, gt=0)
    text: str | None = None
    position: str | None = None
    style: str | None = None
    density: float | None = Field(default=None, gt=0)
    colors: list[str] | None = None
    # Speed/timing effect params
    start_speed: float | None = Field(default=None, gt=0, le=10.0)
    end_speed: float | None = Field(default=None, gt=0, le=10.0)
    ease: str | None = None
    freeze_duration: float | None = Field(default=None, ge=0, le=30.0)
    # Cursor trail: auto-dispatch mousemove events for demo/debug
    simulate_mouse: bool | None = Field(
        default=None,
        description="Auto-dispatch mousemove events along a sinusoidal path "
        "(useful for cursor trail demos without real user input).",
    )

    @field_validator("color")
    @classmethod
    def _valid_color(cls, v: str | None) -> str | None:
        if v is not None:
            return _validate_css_color(v)
        return v

    @field_validator("colors")
    @classmethod
    def _valid_colors(cls, v: list[str] | None) -> list[str] | None:
        if v is not None:
            return _validate_css_color_list(v)
        return v

    @model_validator(mode="after")
    def _warn_irrelevant_params(self) -> Effect:
        valid = EFFECT_VALID_PARAMS.get(self.type)
        if valid is None:
            return self
        # "duration" is always allowed (even if not in valid set) — it controls wait time
        allowed = valid | {"duration"}
        set_fields = {
            name
            for name in type(self).model_fields
            if name != "type" and getattr(self, name) is not None
        }
        extra = set_fields - allowed
        if extra:
            warnings.warn(
                f"Effect '{self.type}': parameters {sorted(extra)} are not used "
                f"by this effect type and will be ignored.",
                UserWarning,
                stacklevel=1,
            )
        return self

    @model_validator(mode="after")
    def _warn_parameter_ranges(self) -> Effect:
        """Warn when parameters are outside tested working ranges."""
        # Canvas-based effects need duration >= 2.0s to be visible
        _CANVAS_EFFECTS = {
            "confetti",
            "sparkle",
            "bubbles",
            "snow",
            "fireworks",
            "party_popper",
            "emoji_rain",
            "star_burst",
            "matrix_rain",
        }
        if self.type in _CANVAS_EFFECTS and self.duration is not None:
            if self.duration < 2.0:
                warnings.warn(
                    f"Effect '{self.type}': duration={self.duration}s is below the "
                    f"minimum working threshold of 2.0s. The effect may not render "
                    f"visibly. Recommended: duration >= 2.0",
                    UserWarning,
                    stacklevel=1,
                )
        # text_scramble needs speed >= 50
        if self.type == "text_scramble" and self.speed is not None:
            if self.speed < 50:
                warnings.warn(
                    f"Effect 'text_scramble': speed={self.speed} is below the "
                    f"minimum working threshold of 50. Text may not animate "
                    f"visibly. Recommended: speed >= 50",
                    UserWarning,
                    stacklevel=1,
                )
        return self


class CardContent(_StrictBase):
    """Content for a popup card displayed during a step."""

    title: str | None = None
    body: str | None = None
    items: list[str] | None = None
    icon: str | None = None  # emoji or short text


class StopCondition(_StrictBase):
    """Condition that aborts the demo when met after a step executes."""

    selector: str | None = None
    js: str | None = Field(
        default=None,
        description=(
            "Arbitrary JS expression evaluated in the browser. "
            "Trusted: the YAML author controls this value just as they "
            "control all Playwright actions. Never accept from untrusted input."
        ),
    )
    url_contains: str | None = None
    message: str = "Demo stopped: condition met"

    @model_validator(mode="after")
    def _at_least_one(self) -> StopCondition:
        if not self.selector and not self.js and not self.url_contains:
            raise ValueError(
                "StopCondition requires at least one of: 'selector', 'js', 'url_contains'"
            )
        return self


class DemoStoppedError(RuntimeError):
    """Raised when a stop_if condition matches during demo execution."""


class ZoomInputConfig(_StrictBase):
    """Configuration for zooming into an input element during organic typing."""

    scale: float = Field(
        default=1.5,
        gt=1.0,
        le=4.0,
        description="Zoom scale factor applied to the viewport around the input.",
    )
    padding: int = Field(
        default=50,
        ge=0,
        le=500,
        description="Pixel padding around the input element when zooming.",
    )


class NaturalConfig(_StrictBase):
    """Scenario-level defaults for natural/human-like demo behaviour."""

    enabled: bool = True
    hover_delay: float = Field(
        default=0.2,
        ge=0,
        le=5.0,
        description="Seconds to pause between cursor arrival and click.",
    )
    smooth_scroll: bool = Field(
        default=True,
        description="Use smooth CSS scroll instead of instant scrollBy.",
    )
    jitter: float = Field(
        default=0.1,
        ge=0,
        le=0.5,
        description="Random timing variance fraction (±10% by default).",
    )
    typing_variance: float = Field(
        default=0.3,
        ge=0,
        le=1.0,
        description="Per-character delay variance for organic typing (0=uniform).",
    )
    bezier_cursor: bool = Field(
        default=True,
        description="Use Bézier curves for mouse movement instead of straight lines.",
    )


class Step(_StrictBase):
    action: Literal[
        "navigate",
        "click",
        "type",
        "scroll",
        "wait_for",
        "screenshot",
        # Mobile-specific actions
        "tap",
        "swipe",
        "pinch",
        "long_press",
        "back",
        "home",
        "notification",
        "app_switch",
        "rotate_device",
        "shake",
    ]

    # navigate
    url: str | None = None

    # click / type / wait_for
    locator: Locator | None = None

    # type
    value: str | None = None

    # scroll
    direction: Literal["up", "down", "left", "right"] | None = None
    pixels: int | None = Field(default=None, gt=0)

    # wait_for
    timeout: float | None = Field(default=None, gt=0)

    # screenshot
    filename: str | None = None

    # mobile: swipe / pinch / tap coordinates
    # x / y are accepted as aliases of start_x / start_y for tap convenience.
    start_x: float | None = Field(default=None, ge=0)
    start_y: float | None = Field(default=None, ge=0)
    end_x: float | None = Field(default=None, ge=0)
    end_y: float | None = Field(default=None, ge=0)
    duration_ms: int | None = Field(
        default=None,
        gt=0,
        description="Duration of the gesture in milliseconds.",
    )
    # mobile: pinch
    pinch_scale: float | None = Field(
        default=None,
        gt=0,
        description="Pinch scale factor (>1 zoom in, <1 zoom out).",
    )
    # mobile: rotate_device
    orientation: Literal["portrait", "landscape"] | None = None

    # common optional
    narration: str | None = None
    wait: float | None = Field(default=None, ge=0)
    effects: list[Effect] | None = None
    card: CardContent | None = None
    speed: float | None = Field(
        default=None,
        gt=0,
        le=10.0,
        description="Playback speed for this step (0.25=slow-mo, 2.0=fast).",
    )
    speed_ramp: SpeedRamp | None = None
    freeze_duration: float | None = Field(
        default=None,
        ge=0,
        le=30.0,
        description="Freeze the last frame of this step for N seconds.",
    )
    audio_offset: float | None = Field(
        default=None,
        ge=-10.0,
        le=10.0,
        description="Audio offset: negative=J-cut (audio early), positive=L-cut (audio late).",
    )
    stop_if: list[StopCondition] | None = None

    # click – natural interaction
    hover_delay: float | None = Field(
        default=None,
        ge=0,
        le=5.0,
        description="Seconds to wait between cursor arrival and click (simulates hover).",
    )

    # scroll – smoothing
    smooth_scroll: bool | None = Field(
        default=None,
        description="Use smooth CSS scrolling instead of instant jump. "
        "None = use scenario natural config or False.",
    )

    # type – organic typing
    char_rate: float | None = Field(
        default=None,
        gt=0,
        le=100,
        description="Characters per second for organic (char-by-char) typing. "
        "None = instant fill (default behaviour).",
    )
    zoom_input: bool | ZoomInputConfig | None = Field(
        default=None,
        description="Zoom into the target input during typing. "
        "True uses defaults (scale=1.5, padding=50). "
        "Pass a ZoomInputConfig object for custom values.",
    )
    typing_variance: float | None = Field(
        default=None,
        ge=0,
        le=1.0,
        description="Per-character delay variance for organic typing "
        "(0=uniform, 0.3=±30% natural). Requires char_rate.",
    )

    @model_validator(mode="before")
    @classmethod
    def _normalise_coordinate_aliases(cls, data: Any) -> Any:
        """Accept ``x``/``y`` as aliases of ``start_x``/``start_y`` for tap."""
        if isinstance(data, dict):
            if "x" in data and "start_x" not in data:
                data["start_x"] = data.pop("x")
            elif "x" in data:
                data.pop("x")  # start_x takes precedence
            if "y" in data and "start_y" not in data:
                data["start_y"] = data.pop("y")
            elif "y" in data:
                data.pop("y")  # start_y takes precedence
        return data

    @field_validator("url")
    @classmethod
    def _safe_url(cls, v: str | None) -> str | None:
        if v is not None:
            return _validate_url(v)
        return v

    @model_validator(mode="after")
    def _validate_action_fields(self) -> Step:
        """Ensure each action has the fields it requires at parse time."""
        a = self.action
        if a == "navigate" and not self.url:
            raise ValueError("'navigate' requires 'url'")
        if a in ("click", "wait_for") and not self.locator:
            raise ValueError(f"'{a}' requires 'locator'")
        if a == "type" and (not self.locator or self.value is None):
            raise ValueError("'type' requires 'locator' and 'value'")
        if a == "swipe" and (
            self.start_x is None or self.start_y is None or self.end_x is None or self.end_y is None
        ):
            raise ValueError("'swipe' requires 'start_x', 'start_y', 'end_x', 'end_y'")
        if a == "pinch" and self.pinch_scale is None:
            raise ValueError("'pinch' requires 'pinch_scale'")
        if a == "rotate_device" and self.orientation is None:
            raise ValueError("'rotate_device' requires 'orientation'")
        # Warn on irrelevant fields for an action
        _STEP_RELEVANT: dict[str, set[str]] = {
            "navigate": {"url"},
            "click": {"locator", "hover_delay"},
            "type": {"locator", "value", "char_rate", "zoom_input", "typing_variance"},
            "scroll": {"direction", "pixels", "smooth_scroll"},
            "wait_for": {"locator", "timeout"},
            "screenshot": {"filename"},
            # Mobile actions
            "tap": {"locator", "start_x", "start_y", "duration_ms"},
            "swipe": {"start_x", "start_y", "end_x", "end_y", "duration_ms"},
            "pinch": {"locator", "pinch_scale", "duration_ms"},
            "long_press": {"locator", "start_x", "start_y", "duration_ms"},
            "back": set(),
            "home": set(),
            "notification": set(),
            "app_switch": set(),
            "rotate_device": {"orientation"},
            "shake": set(),
        }
        _COMMON = {
            "narration",
            "wait",
            "effects",
            "card",
            "action",
            "speed",
            "speed_ramp",
            "freeze_duration",
            "audio_offset",
            "stop_if",
        }
        relevant = _STEP_RELEVANT.get(a, set()) | _COMMON
        set_fields = {name for name in type(self).model_fields if getattr(self, name) is not None}
        extra = set_fields - relevant
        if extra:
            warnings.warn(
                f"Step '{a}': fields {sorted(extra)} are not relevant "
                f"for this action and will be ignored.",
                UserWarning,
                stacklevel=1,
            )
        return self


class CursorConfig(_StrictBase):
    visible: bool = True
    style: Literal["dot", "pointer", "xp", "magic"] = "dot"
    color: str = "#ef4444"
    size: int = Field(default=20, gt=0, le=500)
    click_effect: Literal["ripple", "pulse", "none"] = "ripple"
    smooth: float = Field(
        default=0.4,
        ge=0,
        le=1.0,
        description="Cursor movement smoothing factor (0=instant, 1=max smooth)",
    )
    bezier: bool = Field(
        default=True,
        description="Use Bézier curves for natural mouse movement (False=straight line).",
    )

    @field_validator("color")
    @classmethod
    def _valid_color(cls, v: str) -> str:
        return _validate_css_color(v)


class GlowSelectConfig(_StrictBase):
    enabled: bool = True
    colors: list[str] = Field(default_factory=lambda: ["#a855f7", "#6366f1", "#ec4899", "#a855f7"])
    duration: float = Field(default=0.8, gt=0)
    padding: int = Field(default=8, ge=0)
    border_radius: int = Field(default=12, ge=0)
    intensity: float = Field(default=0.9, ge=0, le=1.0)

    @field_validator("colors")
    @classmethod
    def _valid_colors(cls, v: list[str]) -> list[str]:
        return _validate_css_color_list(v)


# ── Avatar style registry ────────────────────────────────────────────────────

AVATAR_STYLES: frozenset[str] = frozenset(
    {
        "ai_hallucinated",
        "battery_low",
        "bit",
        "bluetooth",
        "bounce",
        "bsod",
        "bugdroid",
        "captcha",
        "chrome_dino",
        "clippy",
        "cloud",
        "cookie",
        "cursor_hand",
        "distracted_bf",
        "doge",
        "equalizer",
        "error_404",
        "esc_key",
        "expanding_brain",
        "fail_whale",
        "firewire",
        "floppy_disk",
        "google_blob",
        "gpu_sweat",
        "high_ping",
        "hourglass",
        "incognito",
        "kermit",
        "lasso_tool",
        "mac128k",
        "mario_block",
        "marvin",
        "matrix",
        "modem56k",
        "no_idea_dog",
        "nokia3310",
        "nyan_cat",
        "pacman",
        "pc_fan",
        "pickle_rick",
        "pulse",
        "qr_code",
        "rainbow_wheel",
        "registry_key",
        "rubber_duck",
        "sad_mac",
        "scratched_cd",
        "server_rack",
        "space_invader",
        "success_kid",
        "surprised_pikachu",
        "tamagotchi",
        "this_is_fine",
        "trollface",
        "usb_cable",
        "vhs_tape",
        "visualizer",
        "waveform",
        "wifi_low",
        "wiki_globe",
        "xp_bliss",
    }
)


class AvatarConfig(_StrictBase):
    enabled: bool = True
    provider: Literal["animated", "d-id", "heygen", "sadtalker"] = "animated"
    image: str | None = None  # path or preset name: "default", "robot", "circle"
    position: Literal["bottom-right", "bottom-left", "top-right", "top-left"] = "bottom-right"
    size: int = Field(default=120, gt=0, le=2000, description="Avatar size in pixels")
    style: str = "bounce"
    shape: Literal["circle", "rounded", "square"] = "circle"
    background: str = "rgba(0,0,0,0.5)"
    background_shape: Literal["square", "circle", "rounded"] = "square"
    api_key: str | None = Field(
        default=None,
        repr=False,
    )  # for paid providers, supports ${ENV_VAR}
    show_subtitle: bool = False  # render narration text below avatar box
    subtitle_font_size: int = Field(default=18, gt=0)
    subtitle_font_color: str = "#FFFFFF"
    subtitle_bg_color: str = "rgba(0,0,0,0.7)"

    @field_validator("image")
    @classmethod
    def _safe_image(cls, v: str | None) -> str | None:
        if v is not None:
            return _validate_safe_path(v)
        return v

    @field_validator("background", "subtitle_font_color", "subtitle_bg_color")
    @classmethod
    def _valid_color(cls, v: str) -> str:
        return _validate_css_color(v)

    @model_validator(mode="after")
    def _validate_style(self) -> AvatarConfig:
        if self.style not in AVATAR_STYLES:
            raise ValueError(
                f"Unknown avatar style '{self.style}'. "
                f"Valid styles: {sorted(AVATAR_STYLES)[:5]}... ({len(AVATAR_STYLES)} total)"
            )
        return self


class SubtitleConfig(_StrictBase):
    enabled: bool = True
    style: Literal[
        "classic",
        "tiktok",
        "color",
        "word_by_word",
        "typewriter",
        "karaoke",
        "bounce",
        "cinema",
        "highlight_line",
        "fade_word",
        "emoji_react",
    ] = "classic"
    speed: Literal["slow", "normal", "fast", "tiktok"] = "normal"
    font_size: int = Field(default=48, gt=0)
    font_family: str = "Arial"
    font_color: str = "#FFFFFF"
    background_color: str = "rgba(0,0,0,0.6)"
    position: Literal["bottom", "center", "top"] = "bottom"
    highlight_color: str = "#FFD700"
    max_words_per_line: int = Field(default=8, gt=0)
    animation: Literal["none", "fade", "pop", "slide"] = "none"

    @field_validator("font_color", "background_color", "highlight_color")
    @classmethod
    def _valid_color(cls, v: str) -> str:
        return _validate_css_color(v)


class PopupCardConfig(_StrictBase):
    enabled: bool = True
    position: Literal[
        "bottom-right",
        "bottom-left",
        "top-right",
        "top-left",
        "bottom-center",
        "top-center",
    ] = "bottom-right"
    theme: Literal["glass", "dark", "light", "gradient"] = "glass"
    max_width: int = Field(default=420, gt=0)
    animation: Literal["slide", "fade", "scale"] = "slide"
    accent_color: str = "#818cf8"
    show_icon: bool = True
    show_progress: bool = True

    @field_validator("accent_color")
    @classmethod
    def _valid_color(cls, v: str) -> str:
        return _validate_css_color(v)


# ── Mobile ────────────────────────────────────────────────────────────────────


class MobileConfig(_StrictBase):
    """Configuration for native mobile app demos via Appium."""

    platform: Literal["android", "ios"]
    device_name: str = Field(
        description="Appium device/emulator name (e.g. 'Pixel 7', 'iPhone 15 Pro')."
    )
    app: str | None = Field(
        default=None,
        description="Path or URL to the .apk / .ipa to install.",
    )
    app_package: str | None = Field(
        default=None,
        description="Android app package (e.g. 'com.example.app').",
    )
    app_activity: str | None = Field(
        default=None,
        description="Android app launch activity.",
    )
    bundle_id: str | None = Field(
        default=None,
        description="iOS bundle identifier (e.g. 'com.example.app').",
    )
    udid: str | None = Field(
        default=None,
        description="Unique device ID (required for real devices).",
    )
    automation_name: Literal["UiAutomator2", "XCUITest"] | None = Field(
        default=None,
        description="Appium automation engine. Defaults based on platform.",
    )
    appium_server: str = Field(
        default="http://127.0.0.1:4723",
        description="Appium server URL.",
    )
    no_reset: bool = Field(
        default=True,
        description="Don't reset app state between sessions.",
    )
    full_reset: bool = Field(
        default=False,
        description="Uninstall app before session starts.",
    )
    orientation: Literal["portrait", "landscape"] = "portrait"

    @field_validator("app")
    @classmethod
    def _safe_app(cls, v: str | None) -> str | None:
        if v is not None and not v.startswith("http"):
            return _validate_safe_path(v)
        return v

    @model_validator(mode="after")
    def _validate_platform_fields(self) -> MobileConfig:
        if self.platform == "android" and not self.app and not self.app_package:
            raise ValueError("Android requires 'app' (path to APK) or 'app_package'.")
        if self.platform == "ios" and not self.app and not self.bundle_id:
            raise ValueError("iOS requires 'app' (path to IPA) or 'bundle_id'.")
        return self


# Browser-only actions that must not appear in mobile scenarios
_BROWSER_ONLY_ACTIONS: frozenset[str] = frozenset({"navigate"})


class Scenario(_StrictBase):
    name: str
    # Base URL for the scenario. The first step should typically be
    # action: "navigate" pointing to this URL.
    url: str | None = None
    browser: Literal["chrome", "firefox", "webkit"] = "chrome"
    fallback_browser: Literal["chrome", "firefox", "webkit"] | None = Field(
        default=None,
        description="Browser engine to fall back to when the primary browser "
        "crashes (e.g. 'webkit' when Chromium crashes on heavy sites).",
    )
    provider: Literal["playwright", "selenium"] = "playwright"
    viewport: Viewport = Field(default_factory=Viewport)
    color_scheme: Literal["light", "dark", "no-preference"] | None = None
    locale: str | None = None
    cursor: CursorConfig | None = None
    glow_select: GlowSelectConfig | None = None
    popup_card: PopupCardConfig | None = None
    avatar: AvatarConfig | None = None
    subtitle: SubtitleConfig | None = None
    natural: bool | NaturalConfig | None = Field(
        default=None,
        description="Enable natural/human-like demo behaviour. "
        "True uses defaults; pass NaturalConfig for custom values. "
        "Step-level fields (hover_delay, smooth_scroll, etc.) override.",
    )
    mobile: MobileConfig | None = None
    pre_steps: list[Step] | None = None
    steps: list[Step] = Field(default_factory=list)

    @field_validator("url")
    @classmethod
    def _safe_url(cls, v: str | None) -> str | None:
        if v is None:
            return v
        return _validate_url(v)

    @model_validator(mode="after")
    def _validate_mobile_or_browser(self) -> Scenario:
        """Mobile scenarios don't require a URL."""
        if not self.mobile and not self.url:
            raise ValueError(
                "Browser scenarios require 'url'. Set 'mobile' config for native app demos."
            )
        # Validate no browser-only actions in mobile scenarios
        if self.mobile:
            for i, step in enumerate(self.steps):
                if step.action in _BROWSER_ONLY_ACTIONS:
                    raise ValueError(
                        f"Step {i + 1}: '{step.action}' is a browser-only action "
                        f"and is not valid in mobile scenarios. "
                        f"Mobile scenarios launch the app automatically via "
                        f"bundle_id/app_package — no 'navigate' step is needed."
                    )
            for i, step in enumerate(self.pre_steps or []):
                if step.action in _BROWSER_ONLY_ACTIONS:
                    raise ValueError(
                        f"Pre-step {i + 1}: '{step.action}' is a browser-only "
                        f"action and is not valid in mobile scenarios. "
                        f"Mobile scenarios launch the app automatically via "
                        f"bundle_id/app_package — no 'navigate' step is needed."
                    )
        return self


# ── Pipeline ──────────────────────────────────────────────────────────────────


class PipelineStage(_StrictBase):
    """A single pipeline stage parsed from a one-key dict in the YAML list."""

    model_config = ConfigDict(extra="allow")  # params are free-form by design

    stage_type: str
    params: dict[str, Any] = Field(default_factory=dict)

    @model_validator(mode="before")
    @classmethod
    def _parse_from_dict(cls, data: Any) -> Any:
        """Accept ``{"restore_audio": {"denoise": true}}`` shorthand."""
        if isinstance(data, dict) and "stage_type" not in data:
            if len(data) != 1:
                raise ValueError(
                    f"Pipeline stage dict must have exactly 1 key, got {list(data.keys())}"
                )
            key, value = next(iter(data.items()))
            return {
                "stage_type": key,
                "params": value if isinstance(value, dict) else {},
            }
        return data


# ── Output ────────────────────────────────────────────────────────────────────


class Thumbnail(_StrictBase):
    timestamp: float | None = Field(default=None, ge=0)
    auto: bool = Field(
        default=False,
        description="Auto-select best frame based on contrast/sharpness.",
    )
    overlay_text: str | None = None
    format: Literal["png", "jpeg", "webp"] = "png"


class SocialExport(_StrictBase):
    platform: Literal[
        "youtube",
        "instagram_reels",
        "tiktok",
        "twitter",
        "linkedin",
        "custom",
    ]
    resolution: str | None = None
    bitrate: str | None = None
    aspect_ratio: str | None = None
    max_duration: int | None = Field(default=None, gt=0)
    max_size_mb: int | None = Field(default=None, gt=0)
    crop_mode: Literal["center", "smart"] = "center"


class DeployConfig(_StrictBase):
    """Cloud deployment configuration for uploading output videos."""

    provider: Literal["s3", "gcs", "azure_blob", "r2", "custom"]
    bucket: str
    region: str | None = None
    prefix: str = ""
    acl: str | None = None
    content_type: str = "video/mp4"
    endpoint_url: str | None = None  # custom S3-compatible endpoint (R2, MinIO, etc.)
    # Credentials resolve via env vars — supports ${ENV_VAR} syntax
    access_key: str | None = Field(default=None, repr=False)  # ${AWS_ACCESS_KEY_ID}
    secret_key: str | None = Field(default=None, repr=False)  # ${AWS_SECRET_ACCESS_KEY}
    # GCS
    project: str | None = None
    credentials_file: str | None = None  # path to service account JSON
    # Azure
    connection_string: str | None = Field(
        default=None,
        repr=False,
    )  # ${AZURE_STORAGE_CONNECTION_STRING}
    container: str | None = None  # alias for bucket in Azure terminology


class OutputConfig(_StrictBase):
    filename: str = "output.mp4"
    directory: str = "output/"
    formats: list[str] = Field(default_factory=lambda: ["mp4"])
    branding: bool = Field(
        default=True,
        description="Burn '@demodsl' watermark on the final video. Set to false to disable.",
    )
    thumbnails: list[Thumbnail] | None = None
    social: list[SocialExport] | None = None
    deploy: DeployConfig | None = None


# ── Edit / Pauses ─────────────────────────────────────────────────────────────


class PauseEdit(_StrictBase):
    """A pause inserted after a given step."""

    after_step: int = Field(..., ge=0, description="Global step index (0-based).")
    duration: float = Field(..., gt=0, le=30.0, description="Pause duration in seconds.")
    type: Literal["audio", "freeze"] = Field(
        default="audio",
        description=(
            "'audio' inserts silence in the narration track; "
            "'freeze' also holds the last video frame."
        ),
    )


class EditConfig(_StrictBase):
    """Post-recording edit directives (pauses, timing adjustments)."""

    pauses: list[PauseEdit] = Field(default_factory=list)


# ── Analytics ─────────────────────────────────────────────────────────────────


class Analytics(_StrictBase):
    track_engagement: bool = False
    heatmap: bool = False
    click_tracking: bool = False


# ── Languages ─────────────────────────────────────────────────────────────────


class LanguagesConfig(_StrictBase):
    """Multi-language configuration for separate-audio rendering."""

    default: str = Field(
        default="fr",
        min_length=2,
        max_length=5,
        description="ISO 639-1 language code of the narrations in the YAML.",
    )
    targets: list[str] = Field(
        default_factory=list,
        description="Additional target languages (handled by backend, not demodsl).",
    )


# ── Root config ───────────────────────────────────────────────────────────────


class DemoConfig(_StrictBase):
    metadata: Metadata
    voice: VoiceConfig | None = None
    audio: AudioConfig | None = None
    device_rendering: DeviceRendering | None = None
    video: VideoConfig | None = None
    languages: LanguagesConfig | None = None
    # Root-level subtitle config. Takes priority over per-scenario subtitle.
    # Resolution order: root (if enabled) > first scenario (if enabled) > disabled.
    # See orchestrators/post_processing.py get_subtitle_config().
    subtitle: SubtitleConfig | None = None
    scenarios: list[Scenario] = Field(default_factory=list)
    pipeline: list[PipelineStage] = Field(default_factory=list)
    output: OutputConfig | None = None
    edit: EditConfig | None = None
    analytics: Analytics | None = None
    webinar: dict[str, Any] | None = Field(
        default=None,
        description=(
            "Raw webinar configuration passed through to the demodsl_webinar "
            "plugin. Validation is delegated to the plugin's own WebinarConfig "
            "model — the core engine treats this as an opaque dict."
        ),
    )
    appless: dict[str, Any] | None = Field(
        default=None,
        description=(
            "Raw AppLess configuration passed through to the demodsl-appless "
            "plugin. Validation is delegated to the plugin's own AppLessConfig "
            "model — the core engine treats this as an opaque dict."
        ),
    )
    fake_chat: dict[str, Any] | None = Field(
        default=None,
        description=(
            "Raw fake-chat configuration passed through to the demodsl-fake-chat "
            "plugin. Controls the built-in chat simulator server (port, "
            "conversations directory, inline conversations)."
        ),
    )


# ── Public API ───────────────────────────────────────────────────────────────

__all__ = [
    "Analytics",
    "AudioConfig",
    "AudioEffects",
    "AvatarConfig",
    "AVATAR_STYLES",
    "BackgroundMusic",
    "CardContent",
    "ChapterMarker",
    "ColorCorrection",
    "Compression",
    "CursorConfig",
    "DemoConfig",
    "DemoStoppedError",
    "DeployConfig",
    "EditConfig",
    "DeviceRendering",
    "EQBand",
    "Effect",
    "EFFECT_VALID_PARAMS",
    "EffectType",
    "GlowSelectConfig",
    "Intro",
    "LanguagesConfig",
    "Locator",
    "Metadata",
    "MobileConfig",
    "OutputConfig",
    "Outro",
    "PauseEdit",
    "PictureInPicture",
    "PipelineStage",
    "PopupCardConfig",
    "Scenario",
    "SocialExport",
    "SpeedRamp",
    "Step",
    "SubtitleConfig",
    "Thumbnail",
    "Transitions",
    "VideoConfig",
    "VideoOptimization",
    "Viewport",
    "VoiceConfig",
    "VoiceProcessing",
    "Watermark",
]
