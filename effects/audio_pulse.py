"""
Audio Beat Pulse & Orchestral Swell Effect for URX Core75.
Tailored for Pop (snappy beat transients) and Classical (silky crescendo swells & melodic notes).
Calibrated for URX Smoky Black casing & blue/green-dominant diodes.
"""
from __future__ import annotations
import math
import time
from typing import Dict, List, Optional, Tuple
from core.color import Color
from core.layout import KeyboardLayout
from effects.base import Effect

# Curated, URX-calibrated audio visualization presets:
# Each entry: (swell_color, note_ripple_color, heartbeat_color, pulse_duration, swell_strength)
AUDIO_MODES: Dict[str, Tuple[Color, Color, Color, float, float]] = {
    # Balanced for both Pop & Classical: Warm Amber swell + Calibrated White beat/note ripples
    "adaptive": (Color(255, 38, 6), Color(255, 52, 54), Color(255, 52, 30), 0.58, 0.55),
    # Pop / Electronic: Vivid Magenta swell + Electric Sapphire punchy beat ripples
    "pop": (Color(255, 10, 80), Color(0, 85, 255), Color(255, 20, 60), 0.45, 0.55),
    # Classical / Piano / Strings: Warm Candlelight Gold swell + Soft White melodic ripples
    "classical": (Color(255, 42, 8), Color(255, 52, 54), Color(255, 60, 26), 0.78, 0.62),
    # Daytime Ink (pairs with pure_white): Dark ink beat ripples & subtle shadow swell
    "ink": (Color(0, 0, 0), Color(0, 0, 0), Color(0, 0, 0), 0.60, 0.35),
}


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

    def trigger_beat(self, energy: float = 1.0, timestamp: Optional[float] = None) -> None:
        """Called on melodic note onsets, staccato strikes, or percussive beats."""
        if not self.enabled:
            return
        t = timestamp if timestamp is not None else time.monotonic()
        self._last_beat_time = t
        self._beat_energy = max(0.35, min(1.0, energy))

    def update(self, dt: float, current_time: float) -> None:
        pass

    def is_finished(self) -> bool:
        return False

    def render(self, layout: KeyboardLayout, buffer: List[Optional[Tuple[Color, float]]]) -> None:
        if not self.enabled:
            return

        now = time.monotonic()

        # 1. Orchestral / Vocal Volume Swell (Full Matrix Dynamics)
        if self._smooth_energy > 0.05:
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
                radius = p * 6.5  # Expands outward ~6.5 keys from Spacebar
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
