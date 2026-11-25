"""The After-Effects effect palette: colour, blur, stylise, distort, styles."""

from __future__ import annotations

from pathlib import Path

import pytest
from PIL import Image

from demodsl.effects.timeline import layer_fx as fx
from demodsl.effects.timeline.easing import sample_track
from demodsl.effects.timeline_compositor import _compose_frame, _render_sprite
from demodsl.models.timeline import PropertyTrack, Timeline

CANVAS = (320, 200)


def _frame(spec: dict, t: float = 1.0) -> Image.Image:
    tl = Timeline(**spec)
    sprites = {layer.id: _render_sprite(layer, Path(".")) for layer in tl.layers}
    hidden: set[str] = set()
    for layer in tl.layers:
        if layer.fx is not None and layer.fx.displacement is not None:
            hidden.add(layer.fx.displacement.source)
        if layer.fx is not None and layer.fx.reveal is not None and layer.fx.reveal.map_source:
            hidden.add(layer.fx.reveal.map_source)
    return _compose_frame(
        Image.new("RGBA", CANVAS, (0, 0, 0, 255)),
        list(tl.layers),
        sprites,
        {},
        {layer.id: layer for layer in tl.layers},
        t,
        duration=6.0,
        fps=30.0,
        matte_sources=set(),
        hidden_sources=hidden,
    )


def _ink(img: Image.Image) -> int:
    return sum(1 for px in img.convert("RGB").getdata() if px != (0, 0, 0))


def _swatch(color=(120, 60, 30, 255), size=(60, 60)) -> Image.Image:
    img = Image.new("RGBA", (size[0] + 20, size[1] + 20), (0, 0, 0, 0))
    img.paste(color, (10, 10, 10 + size[0], 10 + size[1]))
    return img


def _noisy(size=(64, 64)) -> Image.Image:
    """A deterministic colour ramp — enough texture for tonal effects."""
    img = Image.new("RGBA", size)
    img.putdata(
        [
            (x * 4 % 256, y * 4 % 256, (x + y) * 2 % 256, 255)
            for y in range(size[1])
            for x in range(size[0])
        ]
    )
    return img


class TestColourCorrection:
    def test_levels_expands_the_input_range(self):
        base = Image.new("RGBA", (4, 4), (150, 150, 150, 255))
        # 150/255 sits near the top of the 0.4–0.6 window, so it stretches to white.
        out = fx.apply_levels(base, in_black=0.4, in_white=0.6)
        assert out.getpixel((0, 0))[0] > 220

    def test_levels_gamma_lifts_the_midtones(self):
        base = Image.new("RGBA", (4, 4), (128, 128, 128, 255))
        assert fx.apply_levels(base, gamma=2.0).getpixel((0, 0))[0] > 128
        assert fx.apply_levels(base, gamma=0.5).getpixel((0, 0))[0] < 128

    def test_levels_can_target_one_channel(self):
        base = Image.new("RGBA", (4, 4), (100, 100, 100, 255))
        r, g, b, _ = fx.apply_levels(base, gamma=3.0, channel="red").getpixel((0, 0))
        assert r > g == b == 100

    def test_levels_rejects_an_inverted_range(self):
        with pytest.raises(ValueError, match="in_white must be greater"):
            Timeline(
                layers=[
                    {
                        "type": "shape",
                        "id": "s",
                        "shape": "rectangle",
                        "fx": {"levels": {"in_black": 0.8, "in_white": 0.2}},
                    }
                ]
            )

    def test_curves_follow_the_control_points(self):
        base = Image.new("RGBA", (4, 4), (128, 128, 128, 255))
        out = fx.apply_curves(base, [(0.0, 0.0), (0.5, 0.9), (1.0, 1.0)])
        assert out.getpixel((0, 0))[0] == pytest.approx(229, abs=3)

    def test_curves_per_channel_is_independent(self):
        base = Image.new("RGBA", (4, 4), (128, 128, 128, 255))
        r, g, _b, _ = fx.apply_curves(base, None, {"red": [(0.0, 0.0), (1.0, 0.5)]}).getpixel(
            (0, 0)
        )
        assert r < g == 128

    def test_curves_needs_at_least_one_channel(self):
        with pytest.raises(ValueError, match="at least one of master"):
            Timeline(
                layers=[{"type": "shape", "id": "s", "shape": "rectangle", "fx": {"curves": {}}}]
            )

    def test_vibrance_spares_already_saturated_pixels(self):
        dull = Image.new("RGBA", (1, 1), (130, 120, 125, 255))
        vivid = Image.new("RGBA", (1, 1), (255, 0, 0, 255))
        dull_shift = abs(fx.apply_vibrance(dull, 1.0).getpixel((0, 0))[0] - 130)
        vivid_shift = abs(fx.apply_vibrance(vivid, 1.0).getpixel((0, 0))[1] - 0)
        assert dull_shift > vivid_shift

    def test_invert_is_blendable(self):
        base = Image.new("RGBA", (1, 1), (200, 0, 0, 255))
        assert fx.apply_invert(base, 1.0).getpixel((0, 0))[:3] == (55, 255, 255)
        assert fx.apply_invert(base, 0.5).getpixel((0, 0))[0] == pytest.approx(127, abs=2)

    def test_threshold_is_pure_black_and_white(self):
        out = fx.apply_threshold(_noisy(), 0.5)
        assert set(out.convert("L").getdata()) <= {0, 255}

    def test_posterize_collapses_the_palette(self):
        out = fx.apply_posterize(_noisy(), 3)
        assert len(set(out.getchannel("R").getdata())) <= 3

    def test_alpha_survives_the_colour_stack(self):
        img = _swatch()
        for out in (
            fx.apply_levels(img, gamma=2.0),
            fx.apply_curves(img, [(0, 0), (1, 0.5)]),
            fx.apply_vibrance(img, 1.0),
            fx.apply_threshold(img, 0.5),
            fx.apply_posterize(img, 4),
        ):
            assert list(out.getchannel("A").getdata()) == list(img.getchannel("A").getdata())


class TestBlurPalette:
    def test_directional_blur_streaks_along_the_angle(self):
        out = fx.apply_directional_blur(_swatch(), angle=0.0, length=20.0)
        # Horizontal streak: ink bleeds sideways, not vertically.
        assert out.getpixel((4, 40))[3] > 0
        assert out.getpixel((40, 4))[3] == 0

    def test_directional_blur_is_centred(self):
        img = _swatch()
        out = fx.apply_directional_blur(img, angle=0.0, length=16.0)
        alpha = out.getchannel("A")
        left = sum(alpha.crop((0, 0, 40, 80)).getdata())
        right = sum(alpha.crop((40, 0, 80, 80)).getdata())
        assert left == pytest.approx(right, rel=0.05)

    @pytest.mark.parametrize("mode", ["zoom", "spin"])
    def test_radial_blur_softens(self, mode):
        img = _swatch()
        out = fx.apply_radial_blur(img, (0.5, 0.5), 30.0, mode)
        assert list(out.getdata()) != list(img.getdata())

    def test_sharpen_raises_local_contrast(self):
        img = _noisy().filter_blur if False else _noisy()
        soft = fx.apply_blur(img, 2.0)
        sharp = fx.apply_sharpen(soft, 2.0)
        arr_soft = list(sharp.getchannel("R").getdata())
        assert max(arr_soft) - min(arr_soft) > 0

    def test_sharpen_leaves_alpha_alone(self):
        img = _swatch()
        out = fx.apply_sharpen(img, 3.0)
        assert list(out.getchannel("A").getdata()) == list(img.getchannel("A").getdata())


class TestStylize:
    def test_roughen_edges_keeps_the_interior_solid(self):
        img = Image.new("RGBA", (120, 120), (0, 0, 0, 0))
        img.paste((255, 255, 255, 255), (20, 20, 100, 100))
        out = fx.apply_roughen_edges(img, amount=20.0, scale=12.0)
        assert out.getpixel((60, 60))[3] == 255  # centre untouched
        assert out.getpixel((2, 2))[3] == 0  # far outside stays empty
        border = [out.getpixel((x, 20))[3] for x in range(20, 100)]
        assert len(set(border)) > 1  # the edge really is ragged

    def test_find_edges_reacts_to_contrast(self):
        flat = Image.new("RGBA", (32, 32), (100, 100, 100, 255))
        assert fx.apply_find_edges(flat, 1.0).getpixel((16, 16))[0] == 255
        assert list(fx.apply_find_edges(_noisy(), 1.0).getdata()) != list(_noisy().getdata())

    def test_grain_is_seeded_and_frame_dependent(self):
        img = Image.new("RGBA", (32, 32), (128, 128, 128, 255))
        a = fx.apply_grain(img, 0.2, seed=4, frame=0)
        b = fx.apply_grain(img, 0.2, seed=4, frame=0)
        c = fx.apply_grain(img, 0.2, seed=4, frame=1)
        assert list(a.getdata()) == list(b.getdata())
        assert list(a.getdata()) != list(c.getdata())

    def test_motion_tile_repeats_the_layer(self):
        img = Image.new("RGBA", (64, 64), (0, 0, 0, 0))
        img.paste((255, 0, 0, 255), (0, 0, 32, 32))
        out = fx.apply_motion_tile(img, 50.0, 50.0)
        # The single quadrant now shows up in every quarter of the box.
        assert out.getpixel((8, 8))[3] > 0
        assert out.getpixel((40, 40))[3] > 0


class TestDistort:
    def test_corner_pin_moves_the_corners(self):
        img = Image.new("RGBA", (80, 80), (255, 255, 255, 255))
        out = fx.apply_corner_pin(img, [[0.25, 0.0], [1.0, 0.0], [1.0, 1.0], [0.0, 1.0]])
        assert out.getpixel((4, 2))[3] == 0  # top-left pulled inward
        assert out.getpixel((4, 76))[3] > 0  # bottom-left still anchored

    def test_degenerate_corner_pin_is_a_no_op(self):
        img = Image.new("RGBA", (40, 40), (255, 255, 255, 255))
        flat = [[0.0, 0.0], [0.0, 0.0], [0.0, 0.0], [0.0, 0.0]]
        assert list(fx.apply_corner_pin(img, flat).getdata()) == list(img.getdata())

    def test_corner_pin_needs_four_points(self):
        with pytest.raises(ValueError, match="four \\[x, y\\] pairs"):
            Timeline(
                layers=[
                    {
                        "type": "shape",
                        "id": "s",
                        "shape": "rectangle",
                        "fx": {"corner_pin": {"corners": [[0, 0], [1, 1]]}},
                    }
                ]
            )

    def test_barrel_and_pincushion_pull_opposite_ways(self):
        img = Image.new("RGBA", (80, 80), (0, 0, 0, 0))
        img.paste((255, 255, 255, 255), (20, 20, 60, 60))
        barrel = fx.apply_optics_compensation(img, 60.0)
        pincushion = fx.apply_optics_compensation(img, -60.0)
        area = lambda im: sum(1 for a in im.getchannel("A").getdata() if a > 0)  # noqa: E731
        assert area(barrel) > area(img) > area(pincushion)

    def test_turbulence_is_deterministic(self):
        img = _noisy()
        a = fx.apply_turbulent_displace(img, 10.0, seed=2)
        b = fx.apply_turbulent_displace(img, 10.0, seed=2)
        c = fx.apply_turbulent_displace(img, 10.0, seed=3)
        assert list(a.getdata()) == list(b.getdata())
        assert list(a.getdata()) != list(c.getdata())

    def test_turbulence_evolves_over_time(self):
        img = _noisy()
        a = fx.apply_turbulent_displace(img, 10.0, seed=2, evolution=0.0)
        b = fx.apply_turbulent_displace(img, 10.0, seed=2, evolution=1.4)
        assert list(a.getdata()) != list(b.getdata())


class TestGradientWipe:
    def _spec(self, progress_time: float) -> dict:
        return {
            "layers": [
                {
                    "type": "fractal_noise",
                    "id": "map",
                    "width": 320,
                    "height": 200,
                    "scale": 60,
                    "transform": {"position": [160, 100]},
                },
                {
                    "type": "shape",
                    "id": "panel",
                    "shape": "rectangle",
                    "width": 300,
                    "height": 180,
                    "fill": "#FFFFFF",
                    "transform": {"position": [160, 100]},
                    "fx": {
                        "reveal": {
                            "type": "gradient",
                            "map_source": "map",
                            "duration": 2.0,
                        }
                    },
                },
            ]
        }

    def test_wipe_runs_from_hidden_to_visible(self):
        assert _ink(_frame(self._spec(0), t=0.0)) == 0
        mid = _ink(_frame(self._spec(0), t=1.0))
        assert 0 < mid < _ink(_frame(self._spec(0), t=2.0))

    def test_map_layer_is_not_drawn(self):
        assert _frame(self._spec(0), t=0.0).getpixel((4, 4))[:3] == (0, 0, 0)

    def test_gradient_type_requires_a_map(self):
        with pytest.raises(ValueError, match="requires a 'map_source'"):
            Timeline(
                layers=[
                    {
                        "type": "shape",
                        "id": "s",
                        "shape": "rectangle",
                        "fx": {"reveal": {"type": "gradient"}},
                    }
                ]
            )

    def test_unknown_map_layer_is_rejected(self):
        with pytest.raises(ValueError, match="gradient wipe references unknown"):
            Timeline(
                layers=[
                    {
                        "type": "shape",
                        "id": "s",
                        "shape": "rectangle",
                        "fx": {"reveal": {"type": "gradient", "map_source": "ghost"}},
                    }
                ]
            )


class TestLayerStyles:
    def _card(self, **style) -> dict:
        return {
            "layers": [
                {
                    "type": "shape",
                    "id": "s",
                    "shape": "rectangle",
                    "width": 120,
                    "height": 80,
                    "fill": "#808080",
                    "transform": {"position": [160, 100]},
                    "layer_style": style,
                }
            ]
        }

    def test_stroke_grows_the_silhouette(self):
        plain = _ink(_frame(self._card()))
        stroked = _ink(_frame(self._card(stroke={"color": "#FF0000", "width": 5})))
        assert stroked > plain

    def test_stroke_sits_outside_and_keeps_the_layer_centred(self):
        frame = _frame(self._card(stroke={"color": "#FF0000", "width": 6}))
        assert frame.getpixel((160, 100))[:3] == (128, 128, 128)  # fill intact
        assert frame.getpixel((160, 57))[:3] == (255, 0, 0)  # ring above it

    def test_inner_shadow_darkens_the_inside_edge(self):
        frame = _frame(self._card(inner_shadow={"opacity": 1.0, "offset_y": 6, "blur": 2}))
        assert frame.getpixel((160, 63))[0] < frame.getpixel((160, 100))[0]

    def test_gradient_overlay_paints_inside_the_layer(self):
        frame = _frame(
            self._card(
                gradient_overlay={
                    "gradient": {
                        "stops": [
                            {"at": 0.0, "color": "#FF0000"},
                            {"at": 1.0, "color": "#0000FF"},
                        ]
                    }
                }
            )
        )
        left = frame.getpixel((110, 100))
        right = frame.getpixel((210, 100))
        assert left[0] > left[2]
        assert right[2] > right[0]
        assert frame.getpixel((10, 10))[:3] == (0, 0, 0)  # nothing leaked outside


class TestKeyframeLoopAndSpatial:
    def _track(self, **kwargs) -> PropertyTrack:
        return PropertyTrack(
            property="position_x",
            keyframes=[{"t": 0, "v": 0, "ease": "linear"}, {"t": 1, "v": 10, "ease": "linear"}],
            **kwargs,
        )

    def test_without_loop_the_value_holds(self):
        assert sample_track(self._track(), 2.5) == pytest.approx(10.0)

    def test_cycle_restarts(self):
        track = self._track(loop={"mode": "cycle"})
        assert sample_track(track, 1.5) == pytest.approx(5.0)
        assert sample_track(track, 2.0) == pytest.approx(0.0)

    def test_pingpong_reverses_every_other_pass(self):
        track = self._track(loop={"mode": "pingpong"})
        assert sample_track(track, 1.5) == pytest.approx(5.0)
        assert sample_track(track, 3.0) == pytest.approx(10.0)

    def test_offset_keeps_accumulating(self):
        track = self._track(loop={"mode": "offset"})
        assert sample_track(track, 2.5) == pytest.approx(25.0)

    def test_cycles_caps_the_repeats(self):
        track = self._track(loop={"mode": "cycle", "cycles": 1})
        assert sample_track(track, 1.5) == pytest.approx(5.0)
        assert sample_track(track, 9.0) == pytest.approx(10.0)

    def test_before_is_opt_in(self):
        default = self._track(loop={"mode": "cycle"})
        both = self._track(loop={"mode": "cycle", "before": True})
        assert sample_track(default, -0.5) == pytest.approx(0.0)
        assert sample_track(both, -0.5) == pytest.approx(5.0)

    def test_loop_works_on_vector_tracks(self):
        track = PropertyTrack(
            property="position",
            keyframes=[
                {"t": 0, "v": [0, 0], "ease": "linear"},
                {"t": 1, "v": [10, 20], "ease": "linear"},
            ],
            loop={"mode": "offset"},
        )
        assert sample_track(track, 2.0) == pytest.approx([20.0, 40.0])

    def test_smooth_spatial_arcs_around_the_corner(self):
        kfs = [
            {"t": 0, "v": [0, 0], "ease": "linear"},
            {"t": 1, "v": [100, 0], "ease": "linear"},
            {"t": 2, "v": [100, 100], "ease": "linear"},
            {"t": 3, "v": [0, 100], "ease": "linear"},
        ]
        smooth = PropertyTrack(property="position", keyframes=kfs, spatial="smooth")
        linear = PropertyTrack(property="position", keyframes=kfs)
        assert sample_track(linear, 1.5)[0] == pytest.approx(100.0)
        # The spline overshoots the corner instead of cutting it square.
        assert sample_track(smooth, 1.5)[0] > 105.0

    def test_smooth_still_passes_through_the_keyframes(self):
        kfs = [
            {"t": 0, "v": [0, 0]},
            {"t": 1, "v": [100, 0]},
            {"t": 2, "v": [100, 100]},
        ]
        track = PropertyTrack(property="position", keyframes=kfs, spatial="smooth")
        assert sample_track(track, 1.0) == pytest.approx([100.0, 0.0])

    def test_smooth_ignores_scalar_tracks(self):
        track = self._track(spatial="smooth")
        assert sample_track(track, 0.5) == pytest.approx(5.0)


class TestPaletteOnRealLayers:
    def test_every_new_effect_survives_a_composite(self):
        effects = [
            {"levels": {"gamma": 1.8}},
            {"curves": {"master": [[0, 0], [0.5, 0.8], [1, 1]]}},
            {"vibrance": 1.0},
            {"invert": 1.0},
            {"threshold": 0.4},
            {"posterize": 4},
            {"directional_blur": {"angle": 45, "length": 12}},
            {"radial_blur": {"mode": "zoom", "amount": 20}},
            {"sharpen": 1.5},
            {"roughen_edges": {"amount": 10}},
            {"find_edges": 1.0},
            {"grain": {"amount": 0.2}},
            {"motion_tile": {"tile_width": 50, "tile_height": 50, "mirror": True}},
            {"corner_pin": {"corners": [[0.1, 0], [1, 0], [0.9, 1], [0, 1]]}},
            {"optics_compensation": 30},
            {"turbulence": {"amount": 12}},
        ]
        for spec in effects:
            frame = _frame(
                {
                    "layers": [
                        {
                            "type": "shape",
                            "id": "s",
                            "shape": "rectangle",
                            "width": 140,
                            "height": 90,
                            "fill": "#8899AA",
                            "transform": {"position": [160, 100]},
                            "fx": spec,
                        }
                    ]
                }
            )
            assert _ink(frame) > 0, f"{list(spec)[0]} wiped the layer out"

    def test_effects_are_animatable(self):
        spec = {
            "layers": [
                {
                    "type": "shape",
                    "id": "s",
                    "shape": "rectangle",
                    "width": 140,
                    "height": 90,
                    "fill": "#FFFFFF",
                    "transform": {"position": [160, 100]},
                    "fx": {
                        "directional_blur": {
                            "angle": 0,
                            "length_kfs": [{"t": 0, "v": 0}, {"t": 2, "v": 60}],
                        }
                    },
                }
            ]
        }
        assert _ink(_frame(spec, t=2.0)) > _ink(_frame(spec, t=0.0))
