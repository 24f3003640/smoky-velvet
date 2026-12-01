"""
PipeWire Audio Beat, Melodic Onset & Dynamic Energy Monitor for Linux.
Resolves the active PipeWire sink via `pactl get-default-sink` and streams its
`.monitor` at 8000Hz mono (20ms low-latency chunks).
Adaptive dynamic range auto-calibrates to Pop, Classical, Jazz, and Ambient.
"""
from __future__ import annotations
import logging
import math
import struct
import subprocess
import threading
import time
from typing import Callable, Optional

logger = logging.getLogger(__name__)


def get_default_monitor_source() -> str:
    """Resolve the active PipeWire/PulseAudio default sink monitor name."""
    try:
        sink = subprocess.check_output(
            ["pactl", "get-default-sink"],
            text=True,
            stderr=subprocess.DEVNULL,
            timeout=1.0,
        ).strip()
        if sink:
            return f"{sink}.monitor"
    except Exception as e:
        logger.debug(f"pactl get-default-sink failed: {e}")
    return "@DEFAULT_SINK@.monitor"


class AudioEnergyMonitor:
    def __init__(
        self,
        on_beat: Callable[[float], None],
        on_energy: Optional[Callable[[float], None]] = None,
    ):
        self.on_beat = on_beat
        self.on_energy = on_energy
        self._thread: Optional[threading.Thread] = None
        self._process: Optional[subprocess.Popen] = None
        self._stop_event = threading.Event()
        self._is_running = False

    @property
    def is_running(self) -> bool:
        return self._is_running

    def start(self) -> bool:
        if self._is_running:
            return True

        self._stop_event.clear()
        self._is_running = True
        self._thread = threading.Thread(
            target=self._monitor_loop, daemon=True, name="AudioBeatMonitor"
        )
        self._thread.start()
        return True

    def stop(self) -> None:
        self._stop_event.set()
        self._is_running = False
        if self._process:
            try:
                self._process.terminate()
            except Exception:
                pass
            self._process = None

        if self._thread and self._thread.is_alive():
            self._thread.join(timeout=0.5)
            self._thread = None
        logger.info("Audio energy monitor stopped.")

    def _spawn_parec(self, source: str) -> Optional[subprocess.Popen]:
        cmd = [
            "parec",
            "-d",
            source,
            "--rate=8000",
            "--channels=1",
            "--format=s16le",
            "--latency-msec=20",
        ]
        try:
            proc = subprocess.Popen(
                cmd,
                stdout=subprocess.PIPE,
                stderr=subprocess.DEVNULL,
                bufsize=0,
            )
            logger.info(f"Audio energy monitor streaming from {source} (8kHz, 20ms chunks).")
            return proc
        except Exception as e:
            logger.warning(f"Failed to launch parec on {source}: {e}")
            return None

    def _monitor_loop(self) -> None:
        current_source = get_default_monitor_source()
        self._process = self._spawn_parec(current_source)
        if not self._process or not self._process.stdout:
            self._is_running = False
            return

        # 160 samples = 20ms at 8000Hz (320 bytes)
        num_samples = 160
        chunk_size = num_samples * 2
        fmt = f"<{num_samples}h"

        noise_floor = 0.002
        peak_rms = 0.020
        smooth_energy = 0.0
        last_rms = 0.0
        last_accent_time = 0.0
        last_sink_check = time.monotonic()

        while not self._stop_event.is_set():
            try:
                now = time.monotonic()

                # Periodically check if default sink changed (e.g. Bluetooth <-> HDMI/Speakers)
                if (now - last_sink_check) > 3.0:
                    last_sink_check = now
                    new_source = get_default_monitor_source()
                    if new_source != current_source or (self._process and self._process.poll() is not None):
                        current_source = new_source
                        if self._process:
                            try:
                                self._process.terminate()
                            except Exception:
                                pass
                        self._process = self._spawn_parec(current_source)
                        if not self._process or not self._process.stdout:
                            time.sleep(0.5)
                            continue

                raw_bytes = self._process.stdout.read(chunk_size)
                if not raw_bytes or len(raw_bytes) < chunk_size:
                    time.sleep(0.02)
                    continue

                samples = struct.unpack(fmt, raw_bytes)
                rms = math.sqrt(sum(s * s for s in samples) / num_samples) / 32768.0

                # Silence gate: if practically silent, gently decay energy to 0
                if rms < 0.0005:
                    smooth_energy *= 0.85
                    if self.on_energy:
                        self.on_energy(smooth_energy)
                    last_rms = rms
                    continue

                # Dynamic Auto-Calibration
                noise_floor = min(noise_floor * 0.998 + 0.002 * rms, rms)
                peak_rms = max(peak_rms * 0.994, rms, noise_floor + 0.008)
                dynamic_range = max(0.006, peak_rms - noise_floor)

                # 1. Continuous Loudness Envelope (Orchestral / Vocal Swell)
                instant_loudness = max(0.0, min(1.0, (rms - noise_floor) / dynamic_range))
                smooth_energy = 0.72 * smooth_energy + 0.28 * instant_loudness
                if self.on_energy:
                    self.on_energy(smooth_energy)

                # 2. Beat & Melodic Note Strike Detection
                delta = rms - last_rms
                last_rms = rms

                if delta > (dynamic_range * 0.14) and (now - last_accent_time) > 0.13:
                    accent_intensity = min(1.0, (delta / dynamic_range) * 2.4 + 0.35)
                    self.on_beat(accent_intensity)
                    last_accent_time = now

            except Exception as e:
                logger.debug(f"Audio monitor loop error: {e}")
                time.sleep(0.1)

        if self._process:
            try:
                self._process.terminate()
            except Exception:
                pass
            self._process = None
