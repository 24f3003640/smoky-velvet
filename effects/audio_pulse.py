"""
Audio Visualizer Effects for URX Core75:
- spectrum: 16-band logarithmic Audio Spectrum / Peak-Meter EQ (Bass -> Mids -> Treble)
- adaptive / pop / classical / ink: Full-board swell & Spacebar beat ripples
Calibrated for URX Smoky Black casing & blue/green-dominant diodes.
"""
from __future__ import annotations
import math
import time
from typing import Dict, List, Optional, Tuple
from core.color import Color, Gradient
from core.layout import KeyboardLayout
from effects.base import Effect

# Curated, URX-calibrated audio visualization presets:
# Each entry: (swell_color, note_ripple_color, heartbeat_color, pulse_duration, swell_strength)
AUDIO_MODES: Dict[str, Tuple[Color, Color, Color, float, float]] = {
    "spectrum": (Color(0, 120, 255), Color(255, 52, 54), Color(255, 16, 130), 0.50, 0.0),
    "center": (Color(255, 42, 4), Color(255, 16, 4), Color(255, 0, 18), 0.50, 0.0),
    "adaptive": (Color(255, 38, 6), Color(255, 52, 54), Color(255, 52, 30), 0.58, 0.55),
    "pop": (Color(255, 10, 80), Color(0, 85, 255), Color(255, 20, 60), 0.45, 0.55),
    "classical": (Color(255, 42, 8), Color(255, 52, 54), Color(255, 60, 26), 0.78, 0.62),
    "ink": (Color(0, 0, 0), Color(0, 0, 0), Color(0, 0, 0), 0.60, 0.35),
}

# URX-calibrated vertical gradient for Spectrum EQ bars (Bottom -> Top)
# Cohesive warm Gold -> Coral -> Crimson palette with zero blue/green washout
SPECTRUM_GRADIENT = Gradient([
    (0.00, Color(255, 42, 4)),    # Warm Gold base
    (0.50, Color(255, 16, 4)),    # Fiery Coral-Orange
    (1.00, Color(255, 0, 18)),    # Deep Ruby Crimson peak
])
SPECTRUM_PEAK_CAP = Color(255, 52, 54)  # Calibrated Optical White peak dot


class AudioPulseEffect(Effect):
    def __init__(self, origin_led: int = 75, mode: str = "adaptive"):
        self.origin_led = origin_led
        self.enabled = False
        self.mode = "adaptive"
        self.swell_color, self.note_color, self.heartbeat_color, self.pulse_duration, self.swell_strength = AUDIO_MODES["adaptive"]
        self.set_mode(mode)

        self._last_beat_time: float = 0.0
        self._beat_energy: float = 0.0
        self._smooth_energy: float = 0.0
        self._bands: List[float] = [0.0] * 16
        self._target_bands: List[float] = [0.0] * 16
        self._fall_vel: List[float] = [0.0] * 16
        self._band_peaks: List[float] = [0.0] * 16

    def set_mode(self, mode: str) -> bool:
        key = mode.lower().strip()
        if key not in AUDIO_MODES:
            return False
        self.mode = key
        (
            self.swell_color,
            self.note_color,
            self.heartbeat_color,
            self.pulse_duration,
            self.swell_strength,
        ) = AUDIO_MODES[key]
        return True

    def set_energy(self, energy: float) -> None:
        """Called continuously by audio monitor with normalized loudness envelope [0.0, 1.0]."""
        if not self.enabled:
            self._smooth_energy = 0.0
            return
        self._smooth_energy = max(0.0, min(1.0, energy))

    def set_spectrum(self, bands: List[float]) -> None:
        """Called continuously with 16 normalized frequency bands [0.0, 1.0]."""
        if not self.enabled:
            self._bands = [0.0] * 16
            self._target_bands = [0.0] * 16
            self._fall_vel = [0.0] * 16
            self._band_peaks = [0.0] * 16
            return
        for idx in range(min(16, len(bands))):
            self._target_bands[idx] = max(0.0, min(1.0, bands[idx]))

    def trigger_beat(self, energy: float = 1.0, timestamp: Optional[float] = None) -> None:
        """Called on melodic note onsets, staccato strikes, or percussive beats."""
        if not self.enabled:
            return
        t = timestamp if timestamp is not None else time.monotonic()
        self._last_beat_time = t
        self._beat_energy = max(0.35, min(1.0, energy))

    def update(self, dt: float, current_time: float) -> None:
        if not self.enabled or self.mode not in ("spectrum", "center"):
            return
        # CAVA-style: Noise Reduction (integral) + Quadratic Gravity + Monstercat Cascade
        dt_clamped = max(0.001, min(0.1, dt))
        noise_reduction = 0.72
        gravity_accel = 3.2

        raw_bars = [0.0] * 16
        for idx in range(16):
            target = self._target_bands[idx]
            cur = self._bands[idx]
            # Integral smoothing (CAVA noise_reduction)
            filtered = cur * noise_reduction + target * (1.0 - noise_reduction)

            if filtered >= cur:
                raw_bars[idx] = filtered
                self._fall_vel[idx] = 0.0
            else:
                self._fall_vel[idx] += gravity_accel * dt_clamped
                raw_bars[idx] = max(filtered, cur - self._fall_vel[idx] * dt_clamped)

        # Monstercat smoothing: peaks cascade into smooth neighboring slopes (1.60 skirt)
        for j in range(16):
            best = raw_bars[j]
            for i in range(16):
                if i != j:
                    skirt = raw_bars[i] / (1.60 ** abs(i - j))
                    if skirt > best:
                        best = skirt
            self._bands[j] = best
            self._band_peaks[j] = max(best, self._band_peaks[j] - 0.4 * dt_clamped)

    def is_finished(self) -> bool:
        return False

    def _render_spectrum(self, layout: KeyboardLayout, buffer: List[Optional[Tuple[Color, float]]]) -> None:
        """Render 16-column Audio Spectrum / Peak-Meter EQ with smooth vertical anti-aliasing."""
        keys = getattr(layout, "keys", None)
        if not keys:
            return
        # If audio is silent, let the underlying base theme shine through cleanly
        activity = max(max(self._bands), max(self._band_peaks))
        if activity < 0.03:
            return
        dim_alpha = min(0.92, activity * 2.5)
        for i in range(layout.led_count):
            key = keys.get(i)
            if key is None:
                continue

            # Cut off only the top F-row (y=0.5) so it stays clean in your base theme
            if key.y < 1.0:
                continue

            if i == self.origin_led:
                # Spacebar spans central columns: average mid-bass/vocal bands (3..8)
                level = sum(self._bands[3:9]) / 6.0
            elif self.mode == "center":
                # Center-out mirror: Bass at center (x=7.75), Mids -> Treble mirrored symmetrically outward
                dist_from_center = abs(key.x - 7.75)
                band_idx = max(0, min(15, int(round((dist_from_center / 7.5) * 15.0))))
                level = self._bands[band_idx]
            else:
                band_idx = max(0, min(15, int(round(key.x - 0.5))))
                level = self._bands[band_idx]

            # Map lower 5 rows (y=5.5 Bottom .. y=1.75 Num row) across [0.0 .. 1.0]
            row_idx = max(0.0, min(4.0, (5.5 - key.y) / 0.9375))
            row_floor = row_idx / 5.0
            row_span = 1.0 / 5.0

            fill = max(0.0, min(1.0, (level - row_floor) / row_span))
            if fill > 0.04:
                # LED Gamma Correction (gamma = 2.2) for perceptual brightness smoothness
                gamma_fill = fill ** 2.2
                col = SPECTRUM_GRADIENT.sample(min(1.0, row_floor + row_span * 0.5))
                lit = Color(0, 0, 0).lerp(col, gamma_fill)
                buffer[i] = (lit, 1.0)
            else:
                # Dim unlit keys in the EQ zone proportionally so bars stand out cleanly
                buffer[i] = (Color(0, 0, 0), dim_alpha)

    def render(self, layout: KeyboardLayout, buffer: List[Optional[Tuple[Color, float]]]) -> None:
        if not self.enabled:
            return

        if self.mode in ("spectrum", "center"):
            self._render_spectrum(layout, buffer)
            return

        now = time.monotonic()

        # 1. Orchestral / Vocal Volume Swell (Full Matrix Dynamics)
        if self._smooth_energy > 0.05 and self.swell_strength > 0.0:
            swell_intensity = self._smooth_energy * self.swell_strength
            for i in range(layout.led_count):
                existing = buffer[i]
                if existing is not None:
                    ex_col, ex_a = existing
                    buffer[i] = (self.swell_color.blend_alpha(ex_col, ex_a), min(1.0, swell_intensity + ex_a))
                else:
                    buffer[i] = (self.swell_color, swell_intensity)

        # 2. Spacebar Real-Time Audio Heartbeat Indicator (LED 75)
        if self._smooth_energy > 0.02 and self.origin_led < layout.led_count:
            heart_intensity = min(1.0, self._smooth_energy * 0.95 + 0.15)
            existing = buffer[self.origin_led]
            if existing is not None:
                ex_col, ex_a = existing
                buffer[self.origin_led] = (self.heartbeat_color.blend_alpha(ex_col, ex_a), max(ex_a, heart_intensity))
            else:
                buffer[self.origin_led] = (self.heartbeat_color, heart_intensity)

        # 3. Melodic Note Strike / Beat Transient Ripple (Expanding wave from Spacebar)
        if self._last_beat_time > 0.0:
            elapsed = now - self._last_beat_time
            if elapsed < self.pulse_duration:
                p = elapsed / self.pulse_duration
                radius = p * 6.5
                envelope = math.cos(0.5 * math.pi * p) ** 2.0 * self._beat_energy

                for i in range(layout.led_count):
                    dist = layout.distance(self.origin_led, i)
                    diff = abs(dist - radius)
                    if diff < 1.6:
                        intensity = max(0.0, (1.0 - (diff / 1.6)) * envelope * 0.85)
                        if intensity > 0.02:
                            existing = buffer[i]
                            if existing is not None:
                                ex_col, ex_a = existing
                                buffer[i] = (self.note_color.blend_alpha(ex_col, ex_a), min(1.0, intensity + ex_a))
                            else:
                                buffer[i] = (self.note_color, intensity)
