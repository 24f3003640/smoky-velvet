"""
Audio Visualizer Effects for URX Core75:
- center: Symmetrical Center-Out Spectrum EQ (Bass at center -> Treble at edges)
- stereo: True Stereo L/R 8-band Spectrum EQ (Left half = Left speaker, Right half = Right speaker)
- spectrum: Classic Left-to-Right 16-band Spectrum EQ
- wave: OpenRGB-style AudioSine flowing wave synced to music energy
- adaptive / pop / classical / ink: Full-board swell & Spacebar beat ripples
Palettes: fire, cyber, white, theme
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
    "stereo": (Color(255, 42, 4), Color(255, 16, 4), Color(255, 0, 18), 0.50, 0.0),
    "wave": (Color(0, 115, 255), Color(255, 16, 130), Color(255, 52, 54), 0.50, 0.0),
    "adaptive": (Color(255, 38, 6), Color(255, 52, 54), Color(255, 52, 30), 0.58, 0.55),
    "pop": (Color(255, 10, 80), Color(0, 85, 255), Color(255, 20, 60), 0.45, 0.55),
    "classical": (Color(255, 42, 8), Color(255, 52, 54), Color(255, 60, 26), 0.78, 0.62),
    "ink": (Color(0, 0, 0), Color(0, 0, 0), Color(0, 0, 0), 0.60, 0.35),
}

# URX-calibrated vertical/wave color palettes
AUDIO_PALETTES: Dict[str, Gradient] = {
    "fire": Gradient([
        (0.00, Color(255, 42, 4)),    # Warm Gold
        (0.50, Color(255, 16, 4)),    # Fiery Coral-Orange
        (1.00, Color(255, 0, 18)),    # Deep Ruby Crimson
    ]),
    "cyber": Gradient([
        (0.00, Color(0, 95, 255)),    # Deep Electric Sapphire
        (0.50, Color(175, 10, 255)),  # Luminous Amethyst
        (1.00, Color(255, 0, 65)),    # Neon Rose Magenta
    ]),
    "aurora": Gradient([
        (0.00, Color(0, 125, 115)),   # Deep Emerald-Teal
        (0.50, Color(0, 95, 255)),    # Electric Sapphire
        (1.00, Color(165, 12, 255)),  # Luminous Violet
    ]),
    "white": Gradient([
        (0.00, Color(180, 36, 38)),   # Soft Daylight White
        (0.50, Color(255, 52, 54)),   # Calibrated Pure White (#FF3436)
        (1.00, Color(255, 60, 60)),   # Radiant Peak White
    ]),
}
SPECTRUM_PEAK_CAP = Color(255, 52, 54)


class AudioPulseEffect(Effect):
    def __init__(self, origin_led: int = 75, mode: str = "adaptive", palette: str = "fire"):
        self.origin_led = origin_led
        self.enabled = False
        self.mode = "adaptive"
        self.palette_name = "fire"
        self._auto_palette = False
        self._auto_active_palette = "fire"
        self._theme_gradient = AUDIO_PALETTES["fire"]
        self.swell_color, self.note_color, self.heartbeat_color, self.pulse_duration, self.swell_strength = AUDIO_MODES["adaptive"]
        self.set_mode(mode)
        self.set_palette(palette)

        self._last_beat_time: float = 0.0
        self._beat_energy: float = 0.0
        self._smooth_energy: float = 0.0
        self._wave_phase: float = 0.0

        self._bands: List[float] = [0.0] * 16
        self._target_bands: List[float] = [0.0] * 16
        self._fall_vel: List[float] = [0.0] * 16
        self._band_peaks: List[float] = [0.0] * 16

        self._stereo_l: List[float] = [0.0] * 8
        self._stereo_r: List[float] = [0.0] * 8
        self._target_stereo_l: List[float] = [0.0] * 8
        self._target_stereo_r: List[float] = [0.0] * 8
        self._stereo_vel_l: List[float] = [0.0] * 8
        self._stereo_vel_r: List[float] = [0.0] * 8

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

    def set_palette(self, palette: str) -> bool:
        key = palette.lower().strip()
        if key == "auto":
            self.palette_name = "auto"
            self._auto_palette = True
            return True
        if key not in ("fire", "cyber", "aurora", "white", "theme"):
            return False
        self.palette_name = key
        self._auto_palette = False
        return True

    def set_genre_hint(self, palette: str) -> None:
        """Called by AudioEnergyMonitor when spectral genre changes (used in 'auto' palette)."""
        if palette in AUDIO_PALETTES:
            self._auto_active_palette = palette

    def update_theme_colors(self, base_col: Color, ripple_col: Color) -> None:
        """Called when active profile or wallpaper theme changes so 'theme' palette stays synced."""
        mid = base_col.lerp(ripple_col, 0.5)
        self._theme_gradient = Gradient([
            (0.00, base_col),
            (0.50, mid),
            (1.00, ripple_col),
        ])

    def _active_gradient(self) -> Gradient:
        if self._auto_palette:
            return AUDIO_PALETTES.get(self._auto_active_palette, AUDIO_PALETTES["fire"])
        if self.palette_name == "theme":
            return self._theme_gradient
        return AUDIO_PALETTES.get(self.palette_name, AUDIO_PALETTES["fire"])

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

    def set_stereo_spectrum(self, left_bands: List[float], right_bands: List[float]) -> None:
        """Called continuously with 8-band Left and 8-band Right normalized channels."""
        if not self.enabled:
            self._stereo_l = [0.0] * 8
            self._stereo_r = [0.0] * 8
            self._target_stereo_l = [0.0] * 8
            self._target_stereo_r = [0.0] * 8
            self._stereo_vel_l = [0.0] * 8
            self._stereo_vel_r = [0.0] * 8
            return
        for idx in range(min(8, len(left_bands))):
            self._target_stereo_l[idx] = max(0.0, min(1.0, left_bands[idx]))
        for idx in range(min(8, len(right_bands))):
            self._target_stereo_r[idx] = max(0.0, min(1.0, right_bands[idx]))

    def trigger_beat(self, energy: float = 1.0, timestamp: Optional[float] = None) -> None:
        """Called on melodic note onsets, staccato strikes, or percussive beats."""
        if not self.enabled:
            return
        t = timestamp if timestamp is not None else time.monotonic()
        self._last_beat_time = t
        self._beat_energy = max(0.35, min(1.0, energy))

    def _step_cava_channel(
        self,
        targets: List[float],
        current: List[float],
        vels: List[float],
        dt: float,
        skirt_base: float = 1.60,
    ) -> List[float]:
        n = len(targets)
        noise_reduction = 0.72
        gravity_accel = 3.2
        raw_bars = [0.0] * n
        for idx in range(n):
            filtered = current[idx] * noise_reduction + targets[idx] * (1.0 - noise_reduction)
            if filtered >= current[idx]:
                raw_bars[idx] = filtered
                vels[idx] = 0.0
            else:
                vels[idx] += gravity_accel * dt
                raw_bars[idx] = max(filtered, current[idx] - vels[idx] * dt)

        out = [0.0] * n
        for j in range(n):
            best = raw_bars[j]
            for i in range(n):
                if i != j:
                    skirt = raw_bars[i] / (skirt_base ** abs(i - j))
                    if skirt > best:
                        best = skirt
            out[j] = best
        return out

    def update(self, dt: float, current_time: float) -> None:
        if not self.enabled:
            return

        dt_clamped = max(0.001, min(0.1, dt))

        if self.mode == "wave":
            # Advance sine wave phase faster when music energy is higher
            self._wave_phase += dt_clamped * (2.2 + self._smooth_energy * 4.5)
            return

        if self.mode in ("spectrum", "center"):
            self._bands = self._step_cava_channel(
                self._target_bands, self._bands, self._fall_vel, dt_clamped, skirt_base=1.60
            )
            for j in range(16):
                self._band_peaks[j] = max(self._bands[j], self._band_peaks[j] - 0.4 * dt_clamped)
        elif self.mode == "stereo":
            self._stereo_l = self._step_cava_channel(
                self._target_stereo_l, self._stereo_l, self._stereo_vel_l, dt_clamped, skirt_base=1.55
            )
            self._stereo_r = self._step_cava_channel(
                self._target_stereo_r, self._stereo_r, self._stereo_vel_r, dt_clamped, skirt_base=1.55
            )

    def is_finished(self) -> bool:
        return False

    def _render_spectrum(self, layout: KeyboardLayout, buffer: List[Optional[Tuple[Color, float]]]) -> None:
        """Render 16-column Spectrum EQ, Center-Out Mirror EQ, or Stereo L/R EQ."""
        keys = getattr(layout, "keys", None)
        if not keys:
            return

        if self.mode == "stereo":
            activity = max(max(self._stereo_l), max(self._stereo_r))
        else:
            activity = max(max(self._bands), max(self._band_peaks))

        if activity < 0.03:
            return

        dim_alpha = min(0.58, activity * 1.6)
        grad = self._active_gradient()

        for i in range(layout.led_count):
            key = keys.get(i)
            if key is None:
                continue

            # Keep top F-row clean in user's active base theme
            if key.y < 1.0:
                continue

            existing = buffer[i]

            if self.mode == "stereo":
                if i == self.origin_led:
                    level = (sum(self._stereo_l[:4]) + sum(self._stereo_r[:4])) / 8.0
                elif key.x < 7.75:
                    # Left half: Bass near center -> Treble toward left edge
                    dist_idx = max(0, min(7, int(round(7.5 - key.x))))
                    level = self._stereo_l[dist_idx]
                else:
                    # Right half: Bass near center -> Treble toward right edge
                    dist_idx = max(0, min(7, int(round(key.x - 8.0))))
                    level = self._stereo_r[dist_idx]
            elif i == self.origin_led:
                level = sum(self._bands[3:9]) / 6.0
            elif self.mode == "center":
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
                gamma_fill = fill ** 2.2
                col = grad.sample(min(1.0, row_floor + row_span * 0.5))
                lit = Color(0, 0, 0).lerp(col, gamma_fill)
                if existing is not None:
                    ex_col, ex_a = existing
                    lit = lit.blend_alpha(ex_col, min(1.0, ex_a * 0.85))
                buffer[i] = (lit, 1.0)
            else:
                if existing is not None:
                    ex_col, ex_a = existing
                    buffer[i] = (ex_col, ex_a)
                else:
                    buffer[i] = (Color(0, 0, 0), dim_alpha)

    def _render_wave(self, layout: KeyboardLayout, buffer: List[Optional[Tuple[Color, float]]]) -> None:
        """OpenRGB-style AudioSine flowing wave synced to loudness & bass."""
        keys = getattr(layout, "keys", None)
        if not keys or self._smooth_energy < 0.025:
            return

        grad = self._active_gradient()
        amp = 0.6 + self._smooth_energy * 2.1  # Wave amplitude in key rows
        center_y = 3.0  # Centered vertically across all 6 rows
        dim_alpha = min(0.88, self._smooth_energy * 2.2)

        for i in range(layout.led_count):
            key = keys.get(i)
            if key is None:
                continue

            wave_y = center_y + math.sin(key.x * 0.48 - self._wave_phase) * amp
            dist = abs(key.y - wave_y)
            glow = max(0.0, 1.0 - (dist / 1.35))
            if glow > 0.04:
                gamma_glow = (glow ** 2.2) * min(1.0, 0.45 + self._smooth_energy * 0.65)
                col = grad.sample(min(1.0, max(0.0, (5.5 - key.y) / 5.0)))
                lit = Color(0, 0, 0).lerp(col, gamma_glow)
                buffer[i] = (lit, 1.0)
            else:
                buffer[i] = (Color(0, 0, 0), dim_alpha)

    def render(self, layout: KeyboardLayout, buffer: List[Optional[Tuple[Color, float]]]) -> None:
        if not self.enabled:
            return

        if self.mode in ("spectrum", "center", "stereo"):
            self._render_spectrum(layout, buffer)
            return

        if self.mode == "wave":
            self._render_wave(layout, buffer)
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
