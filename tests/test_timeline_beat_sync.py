"""Beat markers (`@beat[n]`) and the lower-third / callout presets."""

from __future__ import annotations

import wave
from pathlib import Path

import numpy as np
import pytest

from demodsl.effects.timeline import beats
from demodsl.models.timeline import Timeline

BPM = 124.0
PHASE = 0.31


@pytest.fixture(scope="module")
def click_track(tmp_path_factory) -> Path:
    """A 20 s metronome at 124 BPM with a downbeat every 4 clicks."""
    sr = 22050
    duration = 20.0
    samples = np.zeros(int(sr * duration), dtype=np.float32)
    step = 60.0 / BPM
    click = np.exp(-np.arange(int(0.04 * sr)) / (0.008 * sr))
    k = 0
    while PHASE + k * step < duration:
        at = int((PHASE + k * step) * sr)
        tone = 2200 if k % 4 == 0 else 1400
        wave_ = np.sin(2 * np.pi * tone * np.arange(click.size) / sr)
        samples[at : at + click.size] += (click * wave_ * 0.8).astype(np.float32)
        k += 1
    samples += 0.02 * np.random.default_rng(0).standard_normal(samples.size).astype(np.float32)
    path = tmp_path_factory.mktemp("audio") / "click.wav"
    with wave.open(str(path), "wb") as wf:
        wf.setnchannels(1)
        wf.setsampwidth(2)
        wf.setframerate(sr)
        wf.writeframes((np.clip(samples, -1, 1) * 32767).astype("<i2").tobytes())
    return path


class TestBeatDetection:
    def test_grid_is_regular(self):
        grid = beats.beat_grid(120.0, 3.0, offset=0.5)
        assert grid == pytest.approx([0.5, 1.0, 1.5, 2.0, 2.5, 3.0])

    def test_subdivision_doubles_the_resolution(self):
        assert len(beats.beat_grid(120.0, 4.0, 0.0, subdivision=2)) == 17

    def test_tempo_is_recovered_from_audio(self, click_track):
        samples = beats._decode_mono(click_track)
        envelope, fps = beats.onset_envelope(samples)
        coarse = beats.estimate_tempo(envelope, fps)
        assert coarse == pytest.approx(BPM, rel=0.05)

    def test_detected_grid_stays_within_one_video_frame(self, click_track):
        grid = beats.detect_beats(click_track)
        expected = [PHASE + i * 60.0 / BPM for i in range(len(grid))]
        # 1/30 s — any tighter is invisible once composited at 30 fps.
        assert max(abs(a - b) for a, b in zip(grid, expected)) < 1 / 30

    def test_explicit_bpm_and_offset_skip_the_analysis(self, tmp_path):
        # A path that does not exist proves nothing was decoded.
        grid = beats.detect_beats(tmp_path / "nope.mp3", bpm=120.0, offset=0.0, max_duration=2.0)
        assert grid == pytest.approx([0.0, 0.5, 1.0, 1.5, 2.0])

    def test_decode_is_cached_per_file(self, click_track):
        beats._DECODE_CACHE.clear()
        beats._decode_mono(click_track)
        assert len(beats._DECODE_CACHE) == 1
        beats._decode_mono(click_track)
        assert len(beats._DECODE_CACHE) == 1

    def test_undecodable_file_raises(self, tmp_path):
        broken = tmp_path / "broken.mp3"
        broken.write_bytes(b"not audio")
        with pytest.raises(ValueError, match="Could not decode audio"):
            beats.detect_beats(broken)


class TestBeatMarkers:
    def _timeline(self, start, **beat_sync):
        return Timeline(
            beat_sync=beat_sync or {"bpm": 120.0, "offset": 0.5},
            layers=[{"type": "shape", "id": "a", "shape": "rectangle", "start": start}],
        )

    def test_integer_beat_resolves_to_seconds(self):
        assert self._timeline("@beat[4]").layers[0].start == pytest.approx(2.5)

    def test_fractional_beat_interpolates(self):
        assert self._timeline("@beat[4.5]").layers[0].start == pytest.approx(2.75)

    def test_nudge_is_applied(self):
        assert self._timeline("@beat[4] + 0.25").layers[0].start == pytest.approx(2.75)
        assert self._timeline("@beat[4] - 0.1").layers[0].start == pytest.approx(2.4)

    def test_index_past_the_grid_extrapolates(self):
        tl = self._timeline("@beat[6]", bpm=120.0, offset=0.0, grid_duration=1.0)
        assert tl.layers[0].start == pytest.approx(3.0)

    def test_plain_numbers_are_untouched(self):
        assert self._timeline(2.0).layers[0].start == pytest.approx(2.0)

    def test_marker_without_beat_sync_is_rejected(self):
        with pytest.raises(ValueError, match="no .*beat_sync"):
            Timeline(
                layers=[{"type": "shape", "id": "a", "shape": "rectangle", "start": "@beat[2]"}]
            )

    def test_malformed_marker_is_rejected(self):
        with pytest.raises(ValueError, match="Invalid time"):
            Timeline(
                beat_sync={"bpm": 120.0},
                layers=[{"type": "shape", "id": "a", "shape": "rectangle", "start": "@beat"}],
            )

    def test_negative_start_is_rejected(self):
        with pytest.raises(ValueError, match="start must be >= 0"):
            Timeline(layers=[{"type": "shape", "id": "a", "shape": "rectangle", "start": -1}])

    def test_beat_sync_needs_a_source_or_a_bpm(self):
        with pytest.raises(ValueError, match="either 'source'"):
            Timeline(beat_sync={"subdivision": 2})

    def test_missing_audio_source_points_at_bpm(self):
        with pytest.raises(ValueError, match="beat_sync source not found"):
            Timeline(
                beat_sync={"source": "definitely/not/here.mp3"},
                layers=[{"type": "shape", "id": "a", "shape": "rectangle", "start": "@beat[1]"}],
            )

    def test_markers_resolve_inside_staggers_and_precomps(self):
        tl = Timeline(
            beat_sync={"bpm": 120.0, "offset": 0.0},
            precomps={
                "inner": {
                    "layers": [
                        {"type": "null", "id": "p", "start": "@beat[2]"},
                    ]
                }
            },
            staggers=[
                {
                    "template": {"type": "null", "id": "n", "start": "@beat[4]"},
                    "items": [{}, {}],
                    "delay": 0.1,
                }
            ],
        )
        assert tl.precomps["inner"].layers[0].start == pytest.approx(1.0)
        # Stagger delays stack on top of the resolved beat time.
        assert [layer.start for layer in tl.layers] == pytest.approx([2.0, 2.1])

    def test_grid_from_real_audio_drives_the_layers(self, click_track):
        tl = Timeline(
            beat_sync={"source": str(click_track)},
            layers=[{"type": "shape", "id": "a", "shape": "rectangle", "start": "@beat[8]"}],
        )
        assert tl.layers[0].start == pytest.approx(PHASE + 8 * 60.0 / BPM, abs=1 / 30)


class TestLowerThirds:
    def test_bar_expands_into_the_full_block(self):
        tl = Timeline(lower_thirds=[{"id": "lt", "title": "Granit", "subtitle": "Automation"}])
        assert [layer.id for layer in tl.layers] == [
            "lt_bg",
            "lt_accent",
            "lt_title",
            "lt_subtitle",
            "lt_rule",
        ]

    def test_subtitle_is_dropped_when_absent(self):
        tl = Timeline(lower_thirds=[{"id": "lt", "title": "Granit"}])
        assert "lt_subtitle" not in [layer.id for layer in tl.layers]

    def test_minimal_style_has_no_card(self):
        tl = Timeline(lower_thirds=[{"id": "lt", "title": "Granit", "style": "minimal"}])
        assert "lt_bg" not in [layer.id for layer in tl.layers]

    def test_callout_draws_a_leader_under_the_card(self):
        tl = Timeline(
            lower_thirds=[
                {
                    "id": "c",
                    "title": "+38 %",
                    "style": "callout",
                    "point": [1600, 200],
                    "position": [900, 600],
                }
            ]
        )
        ids = [layer.id for layer in tl.layers]
        assert ids.index("c_leader") < ids.index("c_bg")
        leader = tl.layers[ids.index("c_leader")]
        # It leaves from the card edge facing the target, not from behind it.
        assert leader.points[0][0] > 900
        assert leader.points[1] == [1600.0, 200.0]

    def test_callout_requires_a_point(self):
        with pytest.raises(ValueError, match="requires a 'point'"):
            Timeline(lower_thirds=[{"id": "c", "title": "x", "style": "callout"}])

    def test_animations_stay_inside_the_layer_lifetime(self):
        tl = Timeline(
            lower_thirds=[
                {"id": "lt", "title": "Granit", "subtitle": "Automation", "duration": 3.0}
            ]
        )
        for layer in tl.layers:
            assert layer.duration == 3.0
            for track in layer.animators:
                assert track.keyframes[-1].t <= 3.0
                assert [kf.t for kf in track.keyframes] == sorted(kf.t for kf in track.keyframes)

    def test_opacity_fades_in_and_out(self):
        tl = Timeline(lower_thirds=[{"id": "lt", "title": "Granit"}])
        title = next(layer for layer in tl.layers if layer.id == "lt_title")
        opacity = next(t for t in title.animators if t.property == "opacity")
        assert opacity.keyframes[0].v == 0.0
        assert opacity.keyframes[-1].v == 0.0
        assert max(kf.v for kf in opacity.keyframes) == 1.0

    def test_bindings_are_forced_onto_the_content_target(self):
        tl = Timeline(
            lower_thirds=[
                {
                    "id": "lt",
                    "title": "placeholder",
                    "subtitle": "placeholder",
                    "title_binding": {
                        "source": "kpi.json",
                        "path": "name",
                        "target": "scale",
                    },
                    "subtitle_binding": {
                        "source": "kpi.json",
                        "path": "value",
                        "target": "content",
                        "format": "{value:,.0f} users",
                    },
                }
            ]
        )
        title = next(layer for layer in tl.layers if layer.id == "lt_title")
        sub = next(layer for layer in tl.layers if layer.id == "lt_subtitle")
        assert title.data_bindings[0].target == "content"
        assert sub.data_bindings[0].format == "{value:,.0f} users"

    def test_start_accepts_a_beat_marker(self):
        tl = Timeline(
            beat_sync={"bpm": 120.0, "offset": 0.0},
            lower_thirds=[{"id": "lt", "title": "Granit", "start": "@beat[8]"}],
        )
        assert all(layer.start == pytest.approx(4.0) for layer in tl.layers)

    def test_id_collision_with_a_hand_written_layer_is_rejected(self):
        with pytest.raises(ValueError, match="unique"):
            Timeline(
                layers=[{"type": "null", "id": "lt_title"}],
                lower_thirds=[{"id": "lt", "title": "Granit"}],
            )
