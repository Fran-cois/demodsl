"""NarrationOrchestrator — voice generation, timing, and audio mixing."""

from __future__ import annotations

import logging
import time
from pathlib import Path
from typing import Any, Literal

from demodsl.models import DemoConfig
from demodsl.models.voice import VoiceConfig
from demodsl.orchestrators.ui_sounds import click_sound, keystroke_sound
from demodsl.pipeline.workspace import Workspace
from demodsl.providers.base import VoiceProvider, VoiceProviderFactory
from demodsl.providers.tts_cache import TTSCache

logger = logging.getLogger(__name__)

# Type alias for collision tuples: (step_i, step_j, overlap_seconds)
Collision = tuple[int, int, float]

_TTS_THROTTLE_DELAY = 0.5  # seconds between consecutive TTS API calls

# Below this, speeding a clip up costs more in artefacts than it buys in fit.
_MIN_COMPRESS_RATIO = 1.01


def _time_compress(clip: AudioSegment, ratio: float) -> AudioSegment:  # noqa: F821
    """Shorten *clip* by *ratio* without altering its pitch.

    Uses ffmpeg's ``atempo``; falls back to pydub's chop-and-splice ``speedup``
    when ffmpeg is unavailable, which is rougher but keeps the render going.
    """
    import tempfile

    from pydub import AudioSegment

    from demodsl.effects._ffmpeg import run_ffmpeg

    with tempfile.TemporaryDirectory() as tmp:
        src = Path(tmp) / "in.wav"
        dst = Path(tmp) / "out.wav"
        clip.export(str(src), format="wav")
        try:
            run_ffmpeg(
                [
                    "ffmpeg",
                    "-y",
                    "-loglevel",
                    "error",
                    "-i",
                    str(src),
                    "-filter:a",
                    f"atempo={ratio:.4f}",
                    str(dst),
                ],
                timeout=120,
                context="narration_compress",
            )
            return AudioSegment.from_file(str(dst))
        except Exception as exc:  # noqa: BLE001 — never lose a narration clip
            logger.warning("atempo unavailable (%s), falling back to pydub speedup", exc)
            from pydub.effects import speedup

            return speedup(clip, playback_speed=ratio, chunk_size=100, crossfade=20)


class NarrationOrchestrator:
    """Handles all narration-related work: TTS generation, duration measurement,
    text extraction, and combined audio track building."""

    def __init__(
        self,
        config: DemoConfig,
        *,
        skip_voice: bool = False,
        tts_cache: bool = True,
        language: str | None = None,
    ) -> None:
        self.config = config
        self.skip_voice = skip_voice
        self._tts_cache = TTSCache(enabled=tts_cache)
        self._language = language

    # ── Public API ────────────────────────────────────────────────────────

    def generate_narrations(
        self,
        ws: Workspace,
        *,
        dry_run: bool = False,
    ) -> dict[int, Path]:
        if self.skip_voice or dry_run:
            if not dry_run:
                logger.info("Voice skipped (--skip-voice)")
            return self._dry_run_narrations()

        voice_config = self.config.voice
        engine = voice_config.engine if voice_config else "dummy"

        import demodsl.providers.voice  # noqa: F401

        try:
            voice: VoiceProvider = VoiceProviderFactory.create(
                engine,
                output_dir=ws.audio_clips,
            )
        except (OSError, ValueError):
            logger.warning("Cannot create '%s' provider, falling back to dummy", engine)
            voice = VoiceProviderFactory.create("dummy", output_dir=ws.audio_clips)

        narration_map: dict[int, Path] = {}
        step_idx = 0
        ref_audio: Path | None = None
        if voice_config and voice_config.reference_audio:
            ref_audio = Path(voice_config.reference_audio)
            if not ref_audio.is_file():
                logger.warning("reference_audio '%s' not found, ignoring", ref_audio)
                ref_audio = None
        call_count = 0
        cache_hits = 0
        clip_counter = 0
        provider_extra = voice.cache_extra()
        for scenario in self.config.scenarios:
            for step in scenario.steps:
                if step.narration:
                    clip_counter += 1
                    v_id = voice_config.voice_id if voice_config else "josh"
                    v_speed = voice_config.speed if voice_config else 1.0
                    v_pitch = voice_config.pitch if voice_config else 0

                    dest_path = ws.audio_clips / f"narration_{clip_counter:03d}.mp3"

                    cached = self._tts_cache.lookup(
                        engine=engine,
                        text=step.narration,
                        voice_id=v_id,
                        speed=v_speed,
                        pitch=v_pitch,
                        reference_audio=ref_audio,
                        extra=provider_extra,
                        dest_path=dest_path,
                    )
                    if cached is not None:
                        narration_map[step_idx] = cached
                        cache_hits += 1
                    else:
                        if call_count > 0:
                            time.sleep(_TTS_THROTTLE_DELAY)
                        path = voice.generate(
                            text=step.narration,
                            voice_id=v_id,
                            speed=v_speed,
                            pitch=v_pitch,
                            reference_audio=ref_audio,
                        )
                        self._tts_cache.store(
                            engine=engine,
                            text=step.narration,
                            voice_id=v_id,
                            speed=v_speed,
                            pitch=v_pitch,
                            reference_audio=ref_audio,
                            extra=provider_extra,
                            generated_path=path,
                        )
                        narration_map[step_idx] = path
                        call_count += 1
                step_idx += 1

        voice.close()
        logger.info(
            "Generated %d narration clips (%d from cache, %d freshly generated)",
            len(narration_map),
            cache_hits,
            call_count,
        )
        return narration_map

    def _humanize_by_step(self) -> dict[int, Any]:
        """Map each narrated step index to its scenario's operator, if any."""
        from demodsl.humanize import build_state

        out: dict[int, Any] = {}
        step_idx = 0
        root_seed = getattr(self.config, "seed", None)
        for scenario in self.config.scenarios:
            state = build_state(scenario.humanize, root_seed=root_seed)
            for step in scenario.steps:
                if step.narration and state is not None and step.humanize is not False:
                    out[step_idx] = state
                step_idx += 1
        return out

    def apply_breathing(self, narration_map: dict[int, Path], ws: Workspace) -> dict[int, Path]:
        """Widen the pauses a TTS engine leaves between sentences.

        Synthesised speech breathes on a metronome: every comma is the same
        120 ms, every full stop the same 250 ms. A person's pauses are longer
        and uneven, and that is most of what makes a voice-over sound recorded
        rather than generated.

        Works on the rendered audio (no text, no engine-specific SSML), and
        writes new files so the TTS cache keeps the pristine synthesis.
        """
        states = self._humanize_by_step()
        if not states:
            return narration_map

        from pydub import AudioSegment

        out = dict(narration_map)
        widened = 0
        for step_idx, state in states.items():
            clip_path = narration_map.get(step_idx)
            if clip_path is None or not clip_path.exists():
                continue
            try:
                clip = AudioSegment.from_file(str(clip_path))
                breathed = self._breathe(clip, state, step_idx)
                if breathed is None:
                    continue
                dest = ws.audio_clips / f"{clip_path.stem}_breath{clip_path.suffix}"
                breathed.export(str(dest), format=clip_path.suffix.lstrip(".") or "mp3")
                out[step_idx] = dest
                widened += 1
            except Exception as exc:  # noqa: BLE001 — narration must never abort a render
                logger.debug("Breathing skipped for step %d: %s", step_idx, exc)

        if widened:
            logger.info("Narration: widened the pauses of %d clip(s)", widened)
        return out

    @staticmethod
    def _breathe(clip: Any, state: Any, step_idx: int) -> Any | None:
        """Return *clip* with its internal silences stretched, or ``None``."""
        from pydub import AudioSegment
        from pydub.silence import detect_silence

        state.begin_step(step_idx)
        rng = state.rng("voice")
        intensity = state.intensity
        # Anything quieter than this, for at least this long, is a sentence
        # boundary rather than a gap between two words.
        spans = detect_silence(clip, min_silence_len=110, silence_thresh=clip.dBFS - 16)
        inner = [(a, b) for a, b in spans if a > 150 and b < len(clip) - 150]
        if not inner:
            return None

        budget_ms = int(len(clip) * 0.15)  # never balloon a clip
        added = 0
        out = AudioSegment.empty()
        cursor = 0
        for a, b in inner:
            extra = int(rng.uniform(70, 260) * intensity)
            if added + extra > budget_ms:
                break
            out += clip[cursor:b] + AudioSegment.silent(duration=extra)
            added += extra
            cursor = b
        if not added:
            return None
        out += clip[cursor:]
        return out

    @staticmethod
    def measure_narration_durations(narration_map: dict[int, Path]) -> dict[int, float]:
        """Return the duration in seconds of each narration clip."""
        if not narration_map:
            return {}

        from pydub import AudioSegment

        durations: dict[int, float] = {}
        for step_idx, clip_path in narration_map.items():
            if clip_path.exists():
                clip = AudioSegment.from_file(str(clip_path))
                durations[step_idx] = len(clip) / 1000.0
        return durations

    def build_narration_texts(self) -> dict[int, str]:
        """Build a mapping of step_index → narration text."""
        texts: dict[int, str] = {}
        step_idx = 0
        for scenario in self.config.scenarios:
            for step in scenario.steps:
                if step.narration:
                    texts[step_idx] = step.narration
                step_idx += 1
        return texts

    # ── Multi-language helpers ────────────────────────────────────────────

    def build_narration_texts_for_lang(
        self,
        lang: str,
        default_lang: str,
    ) -> dict[int, str]:
        """Resolve per-step narration text for *lang*.

        For the default language, use ``step.narration``.
        For target languages, use ``step.narrations[lang]`` if available,
        otherwise fall back to ``step.narration`` (so audio/subs are still
        produced — the user is warned via logs).
        """
        texts: dict[int, str] = {}
        missing = 0
        step_idx = 0
        for scenario in self.config.scenarios:
            for step in scenario.steps:
                if step.narration or step.narrations:
                    if lang == default_lang:
                        text = step.narration
                    else:
                        translations = step.narrations or {}
                        text = translations.get(lang) or step.narration
                        if step.narration and not (step.narrations or {}).get(lang):
                            missing += 1
                    if text:
                        texts[step_idx] = text
                step_idx += 1
        if missing and lang != default_lang:
            logger.warning(
                "Language '%s': %d step(s) missing translation, "
                "falling back to default-language narration text.",
                lang,
                missing,
            )
        return texts

    def _voice_config_for_lang(self, lang: str, default_lang: str) -> VoiceConfig | None:
        """Return the VoiceConfig to use for *lang* (with fallbacks)."""
        languages = self.config.languages
        if languages and languages.voices and lang in languages.voices:
            return languages.voices[lang]
        return self.config.voice

    def generate_narrations_for_lang(
        self,
        ws: Workspace,
        lang: str,
        default_lang: str,
        *,
        dry_run: bool = False,
    ) -> dict[int, Path]:
        """Generate narration clips for a single language.

        Output filenames are suffixed with the language code so multiple
        languages can coexist in ``ws.audio_clips``.
        """
        if self.skip_voice or dry_run:
            if not dry_run:
                logger.info("Voice skipped (--skip-voice) for lang=%s", lang)
            texts = self.build_narration_texts_for_lang(lang, default_lang)
            return {idx: ws.audio_clips / f"_dry_{lang}_{idx}.mp3" for idx in texts}

        voice_config = self._voice_config_for_lang(lang, default_lang)
        engine = voice_config.engine if voice_config else "dummy"

        import demodsl.providers.voice  # noqa: F401

        try:
            voice: VoiceProvider = VoiceProviderFactory.create(
                engine,
                output_dir=ws.audio_clips,
            )
        except (OSError, ValueError):
            logger.warning(
                "Cannot create '%s' provider for lang=%s, falling back to dummy",
                engine,
                lang,
            )
            voice = VoiceProviderFactory.create("dummy", output_dir=ws.audio_clips)

        narration_map: dict[int, Path] = {}
        ref_audio: Path | None = None
        if voice_config and voice_config.reference_audio:
            ref_audio = Path(voice_config.reference_audio)
            if not ref_audio.is_file():
                logger.warning("reference_audio '%s' not found, ignoring", ref_audio)
                ref_audio = None
        call_count = 0
        cache_hits = 0
        clip_counter = 0
        provider_extra = dict(voice.cache_extra() or {})
        # Tag cache entries with the language so multi-lang renders don't
        # collide when the same source text exists in different languages.
        provider_extra["_lang"] = lang
        v_id = voice_config.voice_id if voice_config else "josh"
        v_speed = voice_config.speed if voice_config else 1.0
        v_pitch = voice_config.pitch if voice_config else 0

        step_idx = 0
        for scenario in self.config.scenarios:
            for step in scenario.steps:
                text: str | None = None
                if step.narration or step.narrations:
                    if lang == default_lang:
                        text = step.narration
                    else:
                        translations = step.narrations or {}
                        text = translations.get(lang) or step.narration
                if text:
                    clip_counter += 1
                    dest_path = ws.audio_clips / f"narration_{lang}_{clip_counter:03d}.mp3"
                    cached = self._tts_cache.lookup(
                        engine=engine,
                        text=text,
                        voice_id=v_id,
                        speed=v_speed,
                        pitch=v_pitch,
                        reference_audio=ref_audio,
                        extra=provider_extra,
                        dest_path=dest_path,
                    )
                    if cached is not None:
                        narration_map[step_idx] = cached
                        cache_hits += 1
                    else:
                        if call_count > 0:
                            time.sleep(_TTS_THROTTLE_DELAY)
                        path = voice.generate(
                            text=text,
                            voice_id=v_id,
                            speed=v_speed,
                            pitch=v_pitch,
                            reference_audio=ref_audio,
                        )
                        self._tts_cache.store(
                            engine=engine,
                            text=text,
                            voice_id=v_id,
                            speed=v_speed,
                            pitch=v_pitch,
                            reference_audio=ref_audio,
                            extra=provider_extra,
                            generated_path=path,
                        )
                        narration_map[step_idx] = path
                        call_count += 1
                step_idx += 1

        voice.close()
        logger.info(
            "Lang '%s': generated %d narration clips (%d from cache, %d fresh)",
            lang,
            len(narration_map),
            cache_hits,
            call_count,
        )
        return narration_map

    def build_narration_track(
        self,
        narration_map: dict[int, Path],
        output: Path,
        step_timestamps: list[float],
        pauses: list[dict[str, Any]] | None = None,
        ui_sound_events: list[tuple[float, str]] | None = None,
    ) -> Path | None:
        """Combine narration clips into a single audio track aligned to step timestamps.

        *pauses* is an optional list of ``{"after_step": int, "duration": float}``
        dicts.  Each pause shifts all subsequent clips forward by *duration* seconds,
        inserting silence at the boundary.
        """
        from pydub import AudioSegment

        if not narration_map:
            return None

        if not step_timestamps:
            logger.warning("No step timestamps recorded, cannot build narration track")
            return None

        voice_config = self.config.voice
        strategy: Literal["warn", "shift", "truncate"] = (
            voice_config.collision_strategy if voice_config else "warn"
        )
        gap_s = voice_config.narration_gap if voice_config else 0.3

        total_ms = int((step_timestamps[-1] + 10) * 1000)
        combined = AudioSegment.silent(duration=total_ms)

        # Pre-load clips and detect collisions
        clips: dict[int, AudioSegment] = {}
        for step_idx, clip_path in sorted(narration_map.items()):
            if clip_path.exists():
                clips[step_idx] = AudioSegment.from_file(str(clip_path))

        durations = {idx: len(clip) / 1000.0 for idx, clip in clips.items()}
        collisions = self.detect_collisions(step_timestamps, durations)

        if collisions:
            for step_a, step_b, overlap in collisions:
                logger.warning(
                    "Narration collision: step %d overlaps step %d by %.2fs",
                    step_a,
                    step_b,
                    overlap,
                )

        # Build offset map (may be adjusted by strategy)
        offsets: dict[int, int] = {}
        sorted_indices = sorted(clips.keys())
        for step_idx in sorted_indices:
            if step_idx < len(step_timestamps):
                offsets[step_idx] = int(step_timestamps[step_idx] * 1000)
            else:
                offsets[step_idx] = total_ms - len(clips[step_idx])

        if collisions and strategy == "shift":
            gap_ms = int(gap_s * 1000)
            for step_a, step_b, _overlap in collisions:
                if step_a in offsets and step_b in offsets and step_a in clips:
                    min_start = offsets[step_a] + len(clips[step_a]) + gap_ms
                    if offsets[step_b] < min_start:
                        shift_ms = min_start - offsets[step_b]
                        logger.warning(
                            "Shifting narration step %d by %dms to avoid collision",
                            step_b,
                            shift_ms,
                        )
                        offsets[step_b] = min_start

        if collisions and strategy == "compress":
            self._fit_by_compression(
                clips,
                offsets,
                gap_ms=int(gap_s * 1000),
                max_ratio=voice_config.max_compress_ratio if voice_config else 1.15,
            )

        if collisions and strategy == "truncate":
            _FADE_MS = 200
            for step_a, step_b, _overlap in collisions:
                if step_a in clips and step_b in offsets:
                    max_len_ms = offsets[step_b] - offsets.get(step_a, 0)
                    if max_len_ms > _FADE_MS:
                        clip_a = clips[step_a]
                        if len(clip_a) > max_len_ms:
                            clips[step_a] = clip_a[:max_len_ms].fade_out(_FADE_MS)
                            logger.warning(
                                "Truncated narration step %d to %dms with %dms fade-out",
                                step_a,
                                max_len_ms,
                                _FADE_MS,
                            )

        # Apply pause offsets — shift clips after each pause boundary
        if pauses:
            sorted_pauses = sorted(
                pauses,
                key=lambda p: int(p["after_step"]),
            )
            for pause in sorted_pauses:
                boundary = int(pause["after_step"])
                shift_ms = int(float(pause["duration"]) * 1000)
                for step_idx in sorted_indices:
                    if step_idx > boundary and step_idx in offsets:
                        offsets[step_idx] += shift_ms
                logger.info(
                    "Pause after step %d: shifted subsequent clips by %dms",
                    boundary,
                    shift_ms,
                )

        # Place clips
        for step_idx in sorted_indices:
            clip = clips[step_idx]
            offset_ms = offsets[step_idx]

            end_ms = offset_ms + len(clip)
            if end_ms > len(combined):
                combined += AudioSegment.silent(duration=end_ms - len(combined))

            combined = combined.overlay(clip, position=offset_ms)
            logger.debug(
                "Narration step %d at %.1fs (%.1fs long)",
                step_idx,
                offset_ms / 1000,
                len(clip) / 1000,
            )

        ui_sounds_enabled = self.config.audio.ui_sounds if self.config.audio is not None else True
        if ui_sounds_enabled and ui_sound_events:
            for timestamp, action in ui_sound_events:
                sfx = click_sound() if action == "click" else keystroke_sound()
                # Quieter than narration by design: a subtle texture, not a foreground cue.
                sfx = sfx - 14
                offset_ms = int(timestamp * 1000)
                end_ms = offset_ms + len(sfx)
                if end_ms > len(combined):
                    combined += AudioSegment.silent(duration=end_ms - len(combined))
                combined = combined.overlay(sfx, position=offset_ms)
            logger.debug(
                "Mixed %d UI sound event(s) into the narration track", len(ui_sound_events)
            )

        combined.export(str(output), format="mp3")
        logger.info("Combined narration track: %s (%.1fs)", output.name, len(combined) / 1000)
        self._report_timing(output.name, clips, offsets, step_timestamps)
        return output

    @staticmethod
    def _report_timing(
        track_name: str,
        clips: dict[int, AudioSegment],  # noqa: F821
        offsets: dict[int, int],
        step_timestamps: list[float],
    ) -> None:
        """Log what the final placement actually does to the narration.

        Overlaps are detected before the collision strategy runs, so nothing
        told whether the strategy did its job. This reads the placement that
        was really written to disk, which is what a caller needs to assert on
        a translated track.
        """
        ordered = sorted(clips.keys())
        residual: list[tuple[int, int, float]] = []
        for pos in range(len(ordered) - 1):
            idx_a, idx_b = ordered[pos], ordered[pos + 1]
            end_a = offsets[idx_a] + len(clips[idx_a])
            if end_a > offsets[idx_b]:
                residual.append((idx_a, idx_b, (end_a - offsets[idx_b]) / 1000))

        drift = 0.0
        for idx in ordered:
            if idx < len(step_timestamps):
                drift = max(drift, abs(offsets[idx] / 1000 - step_timestamps[idx]))

        message = "Narration timing %s: %d clip(s), %d residual overlap(s), max drift %.2fs"
        args = (track_name, len(ordered), len(residual), drift)
        if residual:
            logger.error(message, *args)
            for idx_a, idx_b, overlap in residual:
                logger.error("  step %d still overlaps step %d by %.2fs", idx_a, idx_b, overlap)
        else:
            logger.info(message, *args)

    @staticmethod
    def _fit_by_compression(
        clips: dict[int, AudioSegment],  # noqa: F821
        offsets: dict[int, int],
        *,
        gap_ms: int,
        max_ratio: float,
    ) -> None:
        """Speed clips up so each fits before the next one starts.

        A translated narration is rarely the same length as its source, so the
        clip laid on the source timestamps runs into the next one. Compressing
        it keeps the narration aligned with what is on screen, where shifting
        would let the voice drift away from the visuals. Whatever overflow the
        ratio cap cannot absorb still shifts the next clip.
        """
        ordered = sorted(clips.keys())
        for pos in range(len(ordered) - 1):
            idx_a, idx_b = ordered[pos], ordered[pos + 1]
            if idx_a not in offsets or idx_b not in offsets:
                continue
            available = offsets[idx_b] - offsets[idx_a] - gap_ms
            clip = clips[idx_a]
            if available <= 0 or len(clip) <= available:
                continue

            ratio = min(len(clip) / available, max_ratio)
            if ratio >= _MIN_COMPRESS_RATIO:
                clips[idx_a] = _time_compress(clip, ratio)
                logger.info(
                    "Compressed narration step %d by %.2fx (%dms -> %dms) to fit its slot",
                    idx_a,
                    ratio,
                    len(clip),
                    len(clips[idx_a]),
                )

            min_start = offsets[idx_a] + len(clips[idx_a]) + gap_ms
            if offsets[idx_b] < min_start:
                logger.warning(
                    "Shifting narration step %d by %dms: %.2fx compression was not enough",
                    idx_b,
                    min_start - offsets[idx_b],
                    max_ratio,
                )
                offsets[idx_b] = min_start

    @staticmethod
    def detect_collisions(
        step_timestamps: list[float],
        narration_durations: dict[int, float],
    ) -> list[Collision]:
        """Detect overlapping narration clips.

        Returns a list of ``(step_a, step_b, overlap_seconds)`` for every pair
        of consecutive narrated steps where audio from *step_a* bleeds into
        *step_b*.
        """
        sorted_indices = sorted(narration_durations.keys())
        collisions: list[Collision] = []
        for pos in range(len(sorted_indices) - 1):
            idx_a = sorted_indices[pos]
            idx_b = sorted_indices[pos + 1]
            if idx_a >= len(step_timestamps) or idx_b >= len(step_timestamps):
                continue
            end_a = step_timestamps[idx_a] + narration_durations[idx_a]
            start_b = step_timestamps[idx_b]
            if end_a > start_b:
                collisions.append((idx_a, idx_b, end_a - start_b))
        return collisions

    # ── Private helpers ───────────────────────────────────────────────────

    def _dry_run_narrations(self) -> dict[int, Path]:
        step_idx = 0
        for scenario in self.config.scenarios:
            for step in scenario.steps:
                if step.narration:
                    logger.info(
                        "  [DRY-RUN] Narration step %d: %s...",
                        step_idx,
                        step.narration[:60].strip(),
                    )
                step_idx += 1
        return {}
