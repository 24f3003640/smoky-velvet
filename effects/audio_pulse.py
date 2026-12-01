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
    "adaptive": (Color(255, 38, 6), Color(255, 52, 54), Color(255, 52, 30), 0.58, 0.55),
    "pop": (Color(255, 10, 80), Color(0, 85, 255), Color(255, 20, 60), 0.45, 0.55),
    "classical": (Color(255, 42, 8), Color(255, 52, 54), Color(255, 60, 26), 0.78, 0.62),
    "ink": (Color(0, 0, 0), Color(0, 0, 0), Color(0, 0, 0), 0.60, 0.35),
}

# URX-calibrated vertical gradient for Spectrum EQ bars (Bottom -> Top)
SPECTRUM_GRADIENT = Gradient([
    (0.00, Color(0, 115, 255)),   # Deep Electric Sapphire (Bass/Foundation)
    (0.45, Color(160, 18, 255)),  # Luminous Amethyst (Mids)
    (0.80, Color(255, 10, 90)),   # Neon Rose Magenta
    (1.00, Color(255, 28, 0)),    # Molten Amber/Crimson Peak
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
            self._band_peaks = [0.0] * 16
            return
        for idx in range(min(16, len(bands))):
            val = max(0.0, min(1.0, bands[idx]))
            self._bands[idx] = val
            if val >= self._band_peaks[idx]:
                self._band_peaks[idx] = val

    def trigger_beat(self, energy: float = 1.0, timestamp: Optional[float] = None) -> None:
        """Called on melodic note onsets, staccato strikes, or percussive beats."""
        if not self.enabled:
            return
        t = timestamp if timestamp is not None else time.monotonic()
        self._last_beat_time = t
        self._beat_energy = max(0.35, min(1.0, energy))

    def update(self, dt: float, current_time: float) -> None:
        if not self.enabled or self.mode != "spectrum":
            return
        # Smooth gravity falloff for floating peak-hold caps
        decay = 0.55 * dt
        for idx in range(16):
            if self._band_peaks[idx] > self._bands[idx]:
                self._band_peaks[idx] = max(self._bands[idx], self._band_peaks[idx] - decay)

    def is_finished(self) -> bool:
        return False

    def _render_spectrum(self, layout: KeyboardLayout, buffer: List[Optional[Tuple[Color, float]]]) -> None:
        """Render 16-column Audio Spectrum / Peak-Meter EQ across the keyboard matrix."""
        keys = getattr(layout, "keys", None)
        if not keys:
            return
        for i in range(layout.led_count):
            key = keys.get(i)
            if key is None:
                continue

            band_idx = max(0, min(15, int(round(key.x - 0.5))))
            level = self._bands[band_idx]
            peak = self._band_peaks[band_idx]

            # Normalize vertical position: bottom row (y=5.5) -> 0.08, top F-row (y=0.5) -> 0.95
            row_pos = max(0.05, min(0.95, ((5.5 - key.y) / 5.0) * 0.87 + 0.08))

            if level >= row_pos:
                col = SPECTRUM_GRADIENT.sample(row_pos)
                buffer[i] = (col, 0.95)
            elif peak > 0.14 and abs(peak - row_pos) < 0.095:
                buffer[i] = (SPECTRUM_PEAK_CAP, 0.90)
            else:
                # Dim unlit keys above the bars so the EQ columns stand out cleanly
                buffer[i] = (Color(0, 0, 0), 0.85)

    def render(self, layout: KeyboardLayout, buffer: List[Optional[Tuple[Color, float]]]) -> None:
        if not self.enabled:
            return

        if self.mode == "spectrum":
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
