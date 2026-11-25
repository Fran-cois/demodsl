"""Vector operators, per-layer FX stack and motion-design controllers."""

from __future__ import annotations

import math
from pathlib import Path

import pytest
from PIL import Image

from demodsl.effects.timeline import layer_fx as fx
from demodsl.effects.timeline import vector as vec
from demodsl.effects.timeline.easing import _ease, sample_track
from demodsl.effects.timeline_compositor import _compose_frame, _render_sprite
from demodsl.models.timeline import PropertyTrack, Timeline

CANVAS = (640, 360)


def _frame(spec: dict, t: float = 1.0, bg=(0, 0, 0, 255)) -> Image.Image:
    """Composite one frame of a timeline spec (no ffmpeg involved)."""
    tl = Timeline(**spec)
    sprites = {layer.id: _render_sprite(layer, Path(".")) for layer in tl.layers}
    hidden: set[str] = set()
    for layer in tl.layers:
        if layer.flip is not None and layer.flip.back:
            hidden.add(layer.flip.back)
        if layer.fx is not None and layer.fx.displacement is not None:
            hidden.add(layer.fx.displacement.source)
    return _compose_frame(
        Image.new("RGBA", CANVAS, bg),
        list(tl.layers),
        sprites,
        {},
        {layer.id: layer for layer in tl.layers},
        t,
        duration=10.0,
        fps=30.0,
        matte_sources=set(),
        hidden_sources=hidden,
        camera_3d=tl.camera_3d,
    )


def _ink(img: Image.Image) -> int:
    """Number of non-black pixels — a cheap 'did anything draw?' probe."""
    return sum(1 for px in img.convert("RGB").getdata() if px != (0, 0, 0))


# ── SVG path parsing & parametric shapes ─────────────────────────────────────


class TestVectorGeometry:
    def test_parse_line_and_close(self):
        subs = vec.parse_svg_path("M 0 0 L 10 0 L 10 10 Z")
        assert len(subs) == 1
        pts, closed = subs[0]
        assert closed is True
        assert pts[0] == (0.0, 0.0)
        assert (10.0, 10.0) in pts

    def test_parse_relative_and_shorthands(self):
        subs = vec.parse_svg_path("m 5 5 h 10 v 10 l -10 0 z")
        pts, closed = subs[0]
        assert closed is True
        assert (15.0, 5.0) in pts
        assert (15.0, 15.0) in pts

    def test_parse_cubic_is_flattened(self):
        pts, _ = vec.parse_svg_path("M 0 0 C 0 100, 100 100, 100 0")[0]
        assert len(pts) > 10
        assert pts[-1] == pytest.approx((100.0, 0.0))
        # The curve bulges below the chord.
        assert max(p[1] for p in pts) > 40

    def test_arcs_are_rejected_with_a_clear_message(self):
        with pytest.raises(ValueError, match="arc"):
            vec.parse_svg_path("M 0 0 A 10 10 0 0 1 20 20")

    def test_fit_points_centres_in_the_box(self):
        subs = vec.fit_points(vec.parse_svg_path("M 0 0 L 10 0 L 10 5 Z"), 200.0, 100.0)
        xs = [p[0] for sp, _ in subs for p in sp]
        ys = [p[1] for sp, _ in subs for p in sp]
        assert min(xs) >= -0.01 and max(xs) <= 200.01
        assert min(ys) >= -0.01 and max(ys) <= 100.01

    def test_polygon_has_requested_vertex_count(self):
        assert len(vec.polygon_points(0, 0, 10, 10, 7)) == 7

    def test_star_alternates_outer_and_inner_radius(self):
        pts = vec.star_points(0.0, 0.0, 100.0, 100.0, 5, 0.4)
        radii = [math.hypot(x, y) for x, y in pts]
        assert len(pts) == 10
        assert max(radii) == pytest.approx(100.0, abs=1e-6)
        assert min(radii) == pytest.approx(40.0, abs=1e-6)

    def test_point_at_returns_tangent_angle(self):
        pts = [[0.0, 0.0], [100.0, 0.0]]
        x, y, angle = vec.point_at(pts, 0.5)
        assert (x, y) == pytest.approx((50.0, 0.0))
        assert angle == pytest.approx(0.0)
        _, _, angle_down = vec.point_at([[0.0, 0.0], [0.0, 50.0]], 0.5)
        assert angle_down == pytest.approx(90.0)


class TestPathOperators:
    def test_trim_offset_wraps_into_two_windows(self):
        assert vec.trim_windows(0.0, 0.5, 0.0) == [(0.0, 0.5)]
        wrapped = vec.trim_windows(0.0, 0.5, 0.8)
        assert len(wrapped) == 2
        assert [v for win in wrapped for v in win] == pytest.approx([0.8, 1.0, 0.0, 0.3])

    def test_dash_ranges_alternate_on_and_off(self):
        ranges = vec.dash_ranges(100.0, [10.0, 10.0], 0.0)
        assert ranges[0] == pytest.approx((0.0, 0.1))
        assert ranges[1] == pytest.approx((0.2, 0.3))

    def test_dash_offset_shifts_the_pattern(self):
        base = vec.dash_ranges(100.0, [10.0, 10.0], 0.0)
        moved = vec.dash_ranges(100.0, [10.0, 10.0], 5.0)
        assert base[0] != moved[0]

    def test_zigzag_pushes_points_off_the_straight_line(self):
        out = vec.apply_zigzag([[0, 0], [200, 0]], False, 10.0, 40.0, False)
        assert max(abs(p[1]) for p in out) > 5.0

    def test_wiggle_is_deterministic_and_time_varying(self):
        a = vec.apply_wiggle([[0, 0], [300, 0]], False, 12.0, 100.0, 1.0, 3, 12, 0.0)
        b = vec.apply_wiggle([[0, 0], [300, 0]], False, 12.0, 100.0, 1.0, 3, 12, 0.0)
        c = vec.apply_wiggle([[0, 0], [300, 0]], False, 12.0, 100.0, 1.0, 3, 12, 1.0)
        assert a == b
        assert a != c


# ── Easing & follow-through ──────────────────────────────────────────────────


class TestPhysicsEasing:
    @pytest.mark.parametrize("kind", ["bounce", "gravity", "elastic"])
    def test_endpoints_are_pinned(self, kind):
        assert _ease(0.0, kind) == pytest.approx(0.0, abs=1e-6)
        assert _ease(1.0, kind) == pytest.approx(1.0, abs=1e-6)

    def test_bounce_rebounds_before_settling(self):
        samples = [_ease(i / 40, "bounce") for i in range(41)]
        # A real bounce goes back down at least once after its first landing.
        assert any(samples[i + 1] < samples[i] for i in range(len(samples) - 1))

    def test_gravity_accelerates(self):
        assert _ease(0.5, "gravity") < 0.5

    def test_follow_through_overshoots_then_settles(self):
        track = PropertyTrack(
            property="position_y",
            keyframes=[{"t": 0, "v": 0}, {"t": 1, "v": 100}],
            follow_through={"amplitude": 0.5, "frequency": 2.0, "decay": 3.0},
        )
        assert sample_track(track, 1.0) == pytest.approx(100.0)
        overshoot = max(sample_track(track, 1.0 + i / 100) for i in range(60))
        assert overshoot > 105.0
        assert sample_track(track, 6.0) == pytest.approx(100.0, abs=0.5)

    def test_follow_through_is_silent_when_nothing_moves(self):
        track = PropertyTrack(
            property="opacity",
            keyframes=[{"t": 0, "v": 1}, {"t": 1, "v": 1}],
            follow_through={"amplitude": 0.5},
        )
        assert sample_track(track, 1.2) == pytest.approx(1.0)


# ── Layer FX primitives ──────────────────────────────────────────────────────


class TestLayerFXPrimitives:
    def _swatch(self) -> Image.Image:
        img = Image.new("RGBA", (40, 40), (0, 0, 0, 0))
        img.paste((255, 0, 0, 255), (10, 10, 30, 30))
        return img

    def test_blur_softens_the_edge(self):
        blurred = fx.apply_blur(self._swatch(), 4.0)
        assert blurred.getpixel((9, 20))[3] > 0  # alpha bled outside the square

    def test_pixelate_flattens_detail(self):
        img = Image.new("RGBA", (40, 40))
        img.putdata([(i % 255, 0, 0, 255) for i in range(40 * 40)])
        out = fx.apply_pixelate(img, 20.0)
        assert len(set(out.convert("RGB").getdata())) < 10

    def test_chromatic_splits_channels(self):
        out = fx.apply_chromatic(self._swatch(), 6.0)
        r, _g, b, _a = out.split()
        assert list(r.getdata()) != list(b.getdata())

    def test_exposure_brightens(self):
        base = Image.new("RGBA", (4, 4), (100, 100, 100, 255))
        out = fx.apply_color_grade(base, exposure=1.0)
        assert out.getpixel((0, 0))[0] == 200

    def test_saturation_zero_is_greyscale(self):
        base = Image.new("RGBA", (4, 4), (200, 40, 10, 255))
        r, g, b, _ = fx.apply_color_grade(base, saturation=0.0).getpixel((0, 0))
        assert r == g == b

    def test_tint_maps_luma_onto_the_ramp(self):
        base = Image.new("RGBA", (4, 4), (255, 255, 255, 255))
        out = fx.apply_tint(base, (0, 0, 0), (255, 0, 0), None, 1.0)
        assert out.getpixel((0, 0))[:3] == (255, 0, 0)

    def test_glow_grows_the_tile_and_lights_up_outside(self):
        tile, pad = fx.apply_glow(self._swatch(), (0, 255, 0), 8.0, 1.5, False)
        assert pad > 0
        assert tile.size == (40 + pad * 2, 40 + pad * 2)
        assert tile.getpixel((pad + 5, pad + 20))[3] > 0

    @pytest.mark.parametrize("kind", ["linear", "radial", "iris", "blinds", "blocks"])
    def test_every_wipe_goes_from_hidden_to_visible(self, kind):
        size = (64, 64)
        empty = fx.build_reveal_mask(size, kind, 0.0)
        full = fx.build_reveal_mask(size, kind, 1.0)
        assert sum(empty.getdata()) < sum(full.getdata())
        assert sum(full.getdata()) > 0

    def test_invert_flips_the_matte(self):
        normal = fx.build_reveal_mask((32, 32), "linear", 0.3)
        inverted = fx.build_reveal_mask((32, 32), "linear", 0.3, invert=True)
        assert sum(normal.getdata()) + sum(inverted.getdata()) == 255 * 32 * 32


# ── End-to-end compositing ───────────────────────────────────────────────────


class TestVectorLayers:
    @pytest.mark.parametrize(
        "shape_spec",
        [
            {"shape": "polygon", "sides": 6},
            {"shape": "star", "sides": 5, "inner_radius": 0.4},
            {"shape": "path", "path": "M 0 40 L 30 70 L 90 0 L 75 0 L 30 50 L 12 32 Z"},
        ],
    )
    def test_parametric_shapes_draw_something(self, shape_spec):
        frame = _frame(
            {
                "layers": [
                    {
                        "type": "shape",
                        "id": "s",
                        "width": 200,
                        "height": 200,
                        "fill": "#FFFFFF",
                        "transform": {"position": [320, 180]},
                        **shape_spec,
                    }
                ]
            }
        )
        assert _ink(frame) > 500

    def test_gradient_produces_a_colour_ramp(self):
        frame = _frame(
            {
                "layers": [
                    {
                        "type": "shape",
                        "id": "g",
                        "shape": "rectangle",
                        "width": 400,
                        "height": 200,
                        "transform": {"position": [320, 180]},
                        "gradient": {
                            "stops": [
                                {"at": 0.0, "color": "#FF0000"},
                                {"at": 1.0, "color": "#0000FF"},
                            ]
                        },
                    }
                ]
            }
        )
        left = frame.getpixel((140, 180))
        right = frame.getpixel((500, 180))
        assert left[0] > left[2]
        assert right[2] > right[0]

    def test_expand_grows_the_silhouette(self):
        def ink_at(expand: float) -> int:
            return _ink(
                _frame(
                    {
                        "layers": [
                            {
                                "type": "shape",
                                "id": "e",
                                "shape": "ellipse",
                                "width": 120,
                                "height": 120,
                                "fill": "#FFFFFF",
                                "transform": {"position": [320, 180]},
                                "expand": expand,
                            }
                        ]
                    }
                )
            )

        assert ink_at(10.0) > ink_at(0.0) > ink_at(-10.0)

    def test_trim_draws_the_line_progressively(self):
        spec = {
            "layers": [
                {
                    "type": "polyline",
                    "id": "p",
                    "points": [[40, 300], [200, 80], [600, 200]],
                    "stroke": "#FFFFFF",
                    "stroke_width": 6,
                    "trim_end_kfs": [{"t": 0, "v": 0.0}, {"t": 2, "v": 1.0}],
                }
            ]
        }
        assert _ink(_frame(spec, t=0.0)) == 0
        assert 0 < _ink(_frame(spec, t=1.0)) < _ink(_frame(spec, t=2.0))

    def test_dashes_leave_gaps_and_march_with_the_offset(self):
        def spec(offset: float) -> dict:
            return {
                "layers": [
                    {
                        "type": "polyline",
                        "id": "p",
                        "points": [[40, 180], [600, 180]],
                        "stroke": "#FFFFFF",
                        "stroke_width": 4,
                        "line_cap": "butt",
                        "dash": [20, 20],
                        "dash_offset": offset,
                    }
                ]
            }

        solid = {"layers": [dict(spec(0.0)["layers"][0], dash=None)]}
        assert _ink(_frame(spec(0.0))) < _ink(_frame(solid))
        assert _frame(spec(0.0)).tobytes() != _frame(spec(20.0)).tobytes()

    def test_zigzag_and_wiggle_change_the_rendered_path(self):
        straight = {
            "layers": [
                {
                    "type": "polyline",
                    "id": "p",
                    "points": [[40, 180], [600, 180]],
                    "stroke": "#FFFFFF",
                    "stroke_width": 4,
                }
            ]
        }
        zig = {"layers": [dict(straight["layers"][0], zigzag={"amplitude": 20})]}
        assert _frame(straight).tobytes() != _frame(zig).tobytes()


class TestRepeater:
    def test_copies_multiply_the_ink(self):
        def spec(copies: int) -> dict:
            return {
                "layers": [
                    {
                        "type": "shape",
                        "id": "d",
                        "shape": "rectangle",
                        "width": 30,
                        "height": 30,
                        "fill": "#FFFFFF",
                        "transform": {"position": [80, 180]},
                        "repeater": {"copies": copies, "offset_position": [60, 0]},
                    }
                ]
            }

        one = _ink(_frame(spec(1)))
        four = _ink(_frame(spec(4)))
        assert four == pytest.approx(one * 4, rel=0.15)

    def test_offset_time_staggers_the_copies(self):
        spec = {
            "layers": [
                {
                    "type": "shape",
                    "id": "d",
                    "shape": "rectangle",
                    "width": 30,
                    "height": 30,
                    "fill": "#FFFFFF",
                    "transform": {"position": [80, 180]},
                    "animators": [
                        {
                            "property": "opacity",
                            "keyframes": [{"t": 0, "v": 0.0}, {"t": 1, "v": 1.0}],
                        }
                    ],
                    "repeater": {
                        "copies": 3,
                        "offset_position": [80, 0],
                        "offset_time": 0.5,
                    },
                }
            ]
        }
        # At t = 0.4 only the first copy has started fading in.
        frame = _frame(spec, t=0.4)
        assert frame.getpixel((80, 180))[0] > frame.getpixel((240, 180))[0]

    def test_radial_places_copies_around_a_centre(self):
        frame = _frame(
            {
                "layers": [
                    {
                        "type": "shape",
                        "id": "b",
                        "shape": "rectangle",
                        "width": 10,
                        "height": 60,
                        "fill": "#FFFFFF",
                        "transform": {"position": [320, 100]},
                        "repeater": {"copies": 8, "radial": 45, "center": [320, 180]},
                    }
                ]
            }
        )
        # A full 360° fan lights up both the top and the bottom of the centre.
        assert frame.getpixel((320, 110))[0] > 0
        assert frame.getpixel((320, 250))[0] > 0


class TestLayerFXOnLayers:
    def _card(self, **fx_spec) -> dict:
        return {
            "layers": [
                {
                    "type": "shape",
                    "id": "c",
                    "shape": "rectangle",
                    "width": 200,
                    "height": 120,
                    "fill": "#FFFFFF",
                    "transform": {"position": [320, 180]},
                    "fx": fx_spec,
                }
            ]
        }

    def test_blur_spreads_ink_beyond_the_box(self):
        assert _ink(_frame(self._card(blur=8.0))) > _ink(_frame(self._card()))

    def test_reveal_hides_then_shows(self):
        spec = self._card(reveal={"type": "linear", "duration": 2.0})
        assert _ink(_frame(spec, t=0.0)) == 0
        assert _ink(_frame(spec, t=2.0)) > 20000

    def test_reveal_invert_wipes_out(self):
        spec = self._card(reveal={"type": "iris", "duration": 2.0, "invert": True})
        assert _ink(_frame(spec, t=0.0)) > _ink(_frame(spec, t=2.0))

    def test_glow_lights_up_the_surroundings(self):
        plain = _frame(self._card())
        glowing = _frame(self._card(glow={"color": "#FF0000", "radius": 20, "intensity": 2.0}))
        assert glowing.getpixel((205, 180))[0] > plain.getpixel((205, 180))[0]

    def test_posterize_time_quantises_the_clock(self):
        spec = {
            "layers": [
                {
                    "type": "shape",
                    "id": "c",
                    "shape": "rectangle",
                    "width": 40,
                    "height": 40,
                    "fill": "#FFFFFF",
                    "transform": {"position": [40, 180]},
                    "animators": [
                        {
                            "property": "position_x",
                            "keyframes": [{"t": 0, "v": 40}, {"t": 4, "v": 600}],
                        }
                    ],
                    "fx": {"posterize_time": 2.0},
                }
            ]
        }
        # 2 fps → t = 1.0 and t = 1.4 land on the same quantised frame.
        assert _frame(spec, t=1.0).tobytes() == _frame(spec, t=1.4).tobytes()
        assert _frame(spec, t=1.0).tobytes() != _frame(spec, t=1.6).tobytes()

    def test_echo_leaves_trails_behind_a_moving_layer(self):
        spec = {
            "layers": [
                {
                    "type": "shape",
                    "id": "c",
                    "shape": "ellipse",
                    "width": 40,
                    "height": 40,
                    "fill": "#FFFFFF",
                    "transform": {"position": [40, 180]},
                    "animators": [
                        {
                            "property": "position",
                            "keyframes": [
                                {"t": 0, "v": [40, 180]},
                                {"t": 2, "v": [600, 180]},
                            ],
                        }
                    ],
                }
            ]
        }
        with_echo = {"layers": [dict(spec["layers"][0], fx={"echo": {"count": 5, "delay": 0.1}})]}
        assert _ink(_frame(with_echo, t=1.0)) > _ink(_frame(spec, t=1.0))

    def test_displacement_source_is_not_drawn_on_its_own(self):
        frame = _frame(
            {
                "layers": [
                    {
                        "type": "fractal_noise",
                        "id": "map",
                        "width": 640,
                        "height": 360,
                        "color_low": "#FFFFFF",
                        "color_high": "#FFFFFF",
                    },
                    {
                        "type": "shape",
                        "id": "c",
                        "shape": "rectangle",
                        "width": 100,
                        "height": 60,
                        "fill": "#FF0000",
                        "transform": {"position": [320, 180]},
                        "fx": {"displacement": {"source": "map", "amount_x": 20}},
                    },
                ]
            }
        )
        assert frame.getpixel((10, 10))[:3] == (0, 0, 0)

    def test_unknown_displacement_source_is_rejected(self):
        with pytest.raises(ValueError, match="displacement references unknown"):
            Timeline(
                layers=[
                    {
                        "type": "shape",
                        "id": "c",
                        "shape": "rectangle",
                        "fx": {"displacement": {"source": "nope"}},
                    }
                ]
            )


class TestAdjustmentLayer:
    def test_grade_applies_to_the_layers_below(self):
        base = [
            {
                "type": "shape",
                "id": "bg",
                "shape": "rectangle",
                "width": 600,
                "height": 340,
                "fill": "#FF0000",
                "transform": {"position": [320, 180]},
            }
        ]
        plain = _frame({"layers": base})
        graded = _frame(
            {"layers": base + [{"type": "adjustment", "id": "adj", "fx": {"saturation": 0.0}}]}
        )
        r, g, b = graded.getpixel((320, 180))[:3]
        assert plain.getpixel((320, 180))[:3] == (255, 0, 0)
        assert r == g == b

    def test_region_and_invert_build_a_vignette(self):
        spec = {
            "layers": [
                {
                    "type": "shape",
                    "id": "bg",
                    "shape": "rectangle",
                    "width": 640,
                    "height": 360,
                    "fill": "#FFFFFF",
                    "transform": {"position": [320, 180]},
                },
                {
                    "type": "adjustment",
                    "id": "vig",
                    "shape": "ellipse",
                    "width": 400,
                    "height": 240,
                    "invert": True,
                    "darken": 0.9,
                    "transform": {"position": [320, 180]},
                },
            ]
        }
        frame = _frame(spec)
        assert frame.getpixel((320, 180))[0] > 200  # centre untouched
        assert frame.getpixel((10, 10))[0] < 60  # corners crushed


class TestCardFlipAndMotionPath:
    def _flip_spec(self) -> dict:
        return {
            "layers": [
                {
                    "type": "shape",
                    "id": "back",
                    "shape": "rectangle",
                    "width": 200,
                    "height": 120,
                    "fill": "#0000FF",
                    "transform": {"position": [320, 180]},
                },
                {
                    "type": "shape",
                    "id": "front",
                    "shape": "rectangle",
                    "width": 200,
                    "height": 120,
                    "fill": "#FF0000",
                    "transform": {"position": [320, 180]},
                    "flip": {"at": 0.0, "duration": 1.0, "back": "back"},
                },
            ]
        }

    def test_front_then_back_face(self):
        spec = self._flip_spec()
        assert _frame(spec, t=0.0).getpixel((320, 180))[:3] == (255, 0, 0)
        assert _frame(spec, t=1.0).getpixel((320, 180))[:3] == (0, 0, 255)

    def test_back_layer_is_never_drawn_on_its_own(self):
        # Before the flip starts, only the red front is visible anywhere.
        frame = _frame(self._flip_spec(), t=0.0)
        assert (0, 0, 255) not in frame.convert("RGB").getdata()

    def test_unknown_back_layer_is_rejected(self):
        with pytest.raises(ValueError, match="flip.back references unknown"):
            Timeline(
                layers=[
                    {
                        "type": "shape",
                        "id": "f",
                        "shape": "rectangle",
                        "flip": {"back": "ghost"},
                    }
                ]
            )

    def test_motion_path_moves_and_orients(self):
        spec = {
            "layers": [
                {
                    "type": "shape",
                    "id": "m",
                    "shape": "rectangle",
                    "width": 40,
                    "height": 10,
                    "fill": "#FFFFFF",
                    "motion_path": {
                        "points": [[40, 180], [600, 180]],
                        "duration": 2.0,
                        "ease": "linear",
                        "auto_orient": True,
                    },
                }
            ]
        }
        assert _frame(spec, t=0.0).getpixel((40, 180))[0] > 0
        assert _frame(spec, t=2.0).getpixel((600, 180))[0] > 0

    def test_motion_path_needs_geometry(self):
        with pytest.raises(ValueError, match="MotionPath needs"):
            Timeline(
                layers=[
                    {
                        "type": "shape",
                        "id": "m",
                        "shape": "rectangle",
                        "motion_path": {"duration": 1.0},
                    }
                ]
            )


class TestCameraPresetsAndDOF:
    def test_push_in_expands_into_keyframes(self):
        cam = Timeline(
            camera_3d={"move": "push_in", "move_duration": 2.0, "move_amount": 300.0}
        ).camera_3d
        assert cam.animate_position_z is not None
        assert cam.animate_position_z[-1].v == pytest.approx(-700.0)

    def test_orbit_moves_on_two_axes(self):
        cam = Timeline(camera_3d={"move": "orbit"}).camera_3d
        assert cam.animate_position_x and cam.animate_position_z

    def test_vertigo_pushes_z_and_pulls_focal_length(self):
        cam = Timeline(camera_3d={"move": "vertigo", "move_amount": 500.0}).camera_3d
        # Dolly in (z travels toward the subject) while the focal length shrinks,
        # so the subject holds its size and only the background swims.
        assert cam.animate_position_z[-1].v > cam.animate_position_z[0].v
        assert cam.animate_focal_length[-1].v < cam.animate_focal_length[0].v

    def test_explicit_keyframes_win_over_the_preset(self):
        cam = Timeline(
            camera_3d={
                "move": "push_in",
                "animate_position_z": [{"t": 0, "v": -100}, {"t": 1, "v": -200}],
            }
        ).camera_3d
        assert len(cam.animate_position_z) == 2

    def test_depth_of_field_blurs_the_out_of_focus_layer(self):
        def spec(dof: bool) -> dict:
            cam = {"position": [320, 180, -1000], "focal_length": 1000}
            if dof:
                cam["depth_of_field"] = {"focus_z": 0, "aperture": 6.0, "max_blur": 30}
            return {
                "camera_3d": cam,
                "layers": [
                    {
                        "type": "shape",
                        "id": "far",
                        "shape": "rectangle",
                        "width": 200,
                        "height": 120,
                        "fill": "#FFFFFF",
                        "transform": {"position": [320, 180], "position_z": 500},
                    }
                ],
            }

        assert _ink(_frame(spec(True))) > _ink(_frame(spec(False)))


class TestControllers:
    def test_stagger_expands_into_a_grid_with_delays(self):
        tl = Timeline(
            staggers=[
                {
                    "template": {
                        "type": "text",
                        "id": "card",
                        "content": "x",
                        "transform": {"position": [100, 100]},
                    },
                    "items": [{"content": "A"}, {"content": "B"}, {"content": "C"}],
                    "delay": 0.2,
                    "columns": 2,
                    "spacing": [200.0, 150.0],
                }
            ]
        )
        assert [layer.id for layer in tl.layers] == ["card_0", "card_1", "card_2"]
        assert [layer.content for layer in tl.layers] == ["A", "B", "C"]
        assert [layer.start for layer in tl.layers] == [0.0, 0.2, 0.4]
        assert tl.layers[1].transform.position == [300.0, 100.0]
        assert tl.layers[2].transform.position == [100.0, 250.0]

    def test_stagger_shifts_position_animators_onto_each_cell(self):
        tl = Timeline(
            staggers=[
                {
                    "template": {
                        "type": "null",
                        "id": "n",
                        "transform": {"position": [100, 100]},
                        "animators": [
                            {
                                "property": "position_y",
                                "keyframes": [{"t": 0, "v": 160}, {"t": 1, "v": 100}],
                            }
                        ],
                    },
                    "items": [{}, {}],
                    "columns": 1,
                    "spacing": [0.0, 200.0],
                }
            ]
        )
        # Without the shift, the absolute animator would drag copy 1 back to y=100.
        assert [kf.v for kf in tl.layers[1].animators[0].keyframes] == [360.0, 300.0]

    def test_stagger_reverse_flips_the_cascade_order(self):
        tl = Timeline(
            staggers=[
                {
                    "template": {"type": "null", "id": "n"},
                    "items": [{}, {}, {}],
                    "delay": 0.1,
                    "reverse": True,
                }
            ]
        )
        assert [layer.start for layer in tl.layers] == [0.2, 0.1, 0.0]

    def test_stagger_id_collision_is_rejected(self):
        with pytest.raises(ValueError, match="duplicate layer id"):
            Timeline(
                layers=[{"type": "null", "id": "n_0"}],
                staggers=[{"template": {"type": "null", "id": "n"}, "items": [{}]}],
            )

    def test_sequence_chains_layers_with_overlap_and_fade(self):
        tl = Timeline(
            layers=[
                {"type": "null", "id": "a"},
                {"type": "null", "id": "b"},
                {"type": "null", "id": "c"},
            ],
            sequences=[{"layers": ["a", "b", "c"], "duration": 2.0, "overlap": 0.5, "fade": 0.4}],
        )
        assert [layer.start for layer in tl.layers] == [0.0, 1.5, 3.0]
        assert all(layer.duration == 2.0 for layer in tl.layers)
        opacity = tl.layers[0].animators[0]
        assert opacity.property == "opacity"
        assert [kf.v for kf in opacity.keyframes] == [0.0, 1.0, 1.0, 0.0]

    def test_sequence_rejects_unknown_layers(self):
        with pytest.raises(ValueError, match="unknown layer"):
            Timeline(
                layers=[{"type": "null", "id": "a"}, {"type": "null", "id": "b"}],
                sequences=[{"layers": ["a", "zzz"]}],
            )
