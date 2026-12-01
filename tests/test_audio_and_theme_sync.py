import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import MagicMock

from core.color import Color
from core.engine import LightingEngine
from effects.audio_pulse import AudioPulseEffect
from integrations.theme_sync import parse_caelestia_scheme, SystemThemeWatcher


class DummyAdapter:
    def __init__(self):
        self.device = MagicMock()
        self.device.name = "Test URX Core75"
        self._is_paused = False

    @property
    def is_paused(self):
        return self._is_paused

    @property
    def is_connected(self):
        return True

    def connect(self):
        return True

    def disconnect(self):
        pass

    def send_frame(self, frame, force=False):
        return True


class TestAudioAndThemeSync(unittest.TestCase):
    def test_calibrate_urx_white_and_primaries(self):
        # Pure sRGB white must map to empirically calibrated #FF3436
        self.assertEqual(Color(255, 255, 255).calibrate_urx(), Color(255, 52, 54))
        # Pure primaries stay pure
        self.assertEqual(Color(255, 0, 0).calibrate_urx(), Color(255, 0, 0))
        self.assertEqual(Color(0, 255, 0).calibrate_urx(), Color(0, 255, 0))
        self.assertEqual(Color(0, 0, 255).calibrate_urx(), Color(0, 0, 255))
        # Black stays black
        self.assertEqual(Color(0, 0, 0).calibrate_urx(), Color(0, 0, 0))

    def test_audio_pulse_modes(self):
        eff = AudioPulseEffect()
        self.assertEqual(eff.mode, "adaptive")

        for mode in ("center", "stereo", "spectrum", "wave", "pop", "classical", "ink", "adaptive"):
            self.assertTrue(eff.set_mode(mode))
            self.assertEqual(eff.mode, mode)

        for pal in ("auto", "fire", "cyber", "aurora", "white", "theme"):
            self.assertTrue(eff.set_palette(pal))
            self.assertEqual(eff.palette_name, pal)

        eff.set_palette("auto")
        eff.set_genre_hint("cyber")
        self.assertEqual(eff._auto_active_palette, "cyber")

        self.assertFalse(eff.set_mode("unknown_genre"))
        self.assertFalse(eff.set_palette("unknown_palette"))

    def test_goertzel_spectrum_bands(self):
        import math
        from integrations.audio_pulse import compute_goertzel_bands

        # Pure 210 Hz tone should peak near band 4 (210 Hz)
        samples = tuple(int(16000 * math.sin(2 * math.pi * 210 * i / 8000.0)) for i in range(160))
        bands = compute_goertzel_bands(samples, sample_rate=8000)
        self.assertEqual(len(bands), 16)
        self.assertGreater(bands[4], bands[15] * 4.0)

    def test_parse_caelestia_scheme_and_watcher(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            scheme_file = Path(tmpdir) / "scheme.json"
            scheme_file.write_text(
                json.dumps({
                    "name": "dynamic",
                    "mode": "dark",
                    "colours": {
                        "primaryPaletteKeyColor": "FFFFFF",
                        "term1": "FF0000",
                    },
                }),
                encoding="utf-8",
            )

            parsed = parse_caelestia_scheme(scheme_file)
            self.assertIsNotNone(parsed)
            base_col, ripple_col, name, mode = parsed
            self.assertEqual(base_col, Color(255, 52, 54))
            self.assertEqual(ripple_col, Color(255, 0, 0))
            self.assertEqual(name, "dynamic")
            self.assertEqual(mode, "dark")

            received = []
            watcher = SystemThemeWatcher(
                on_theme_change=lambda b, r, n, m: received.append((b, r, n, m)),
                scheme_path=scheme_file,
                poll_interval=0.05,
            )
            self.assertTrue(watcher.sync_now())
            self.assertEqual(len(received), 1)
            self.assertEqual(received[0][0], Color(255, 52, 54))

    def test_engine_ipc_audio_mode_and_theme_sync(self):
        layout_mock = MagicMock()
        layout_mock.led_count = 81
        engine = LightingEngine(layout=layout_mock, adapter=DummyAdapter(), enable_hyprland=False)

        resp = engine._handle_ipc_command({"action": "audio_pulse", "mode": "classical", "enabled": False})
        self.assertEqual(resp.get("status"), "ok")
        self.assertEqual(resp.get("mode"), "classical")

        resp2 = engine._handle_ipc_command({"action": "theme_sync", "enabled": False})
        self.assertEqual(resp2.get("status"), "ok")
        self.assertFalse(resp2.get("theme_sync"))


if __name__ == "__main__":
    unittest.main()
