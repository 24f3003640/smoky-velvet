"""
PipeWire Audio Beat, Melodic Onset & Dynamic Energy Monitor for Linux.
Resolves the active PipeWire sink via `pactl get-default-sink` and streams its
`.monitor` at 8000Hz mono (20ms low-latency chunks).
Adaptive dynamic range auto-calibrates to Pop, Classical, Jazz, and Ambient.
"""
from __future__ import annotations
from collections import deque
import logging
import math
import struct
import subprocess
import threading
import time
from typing import Callable, Deque, List, Optional, Tuple

logger = logging.getLogger(__name__)

# 16 logarithmically spaced center frequencies (Hz) for 8000Hz sample rate (Bass -> Treble)
SPECTRUM_FREQS = [
    65, 85, 115, 155,
    210, 280, 380, 510,
    680, 920, 1240, 1660,
    2200, 2750, 3250, 3750,
]


def compute_goertzel_bands(
    samples: tuple[int, ...],
    sample_rate: int = 8000,
    coeffs: Optional[List[float]] = None,
    window: Optional[List[float]] = None,
) -> List[float]:
    """Compute 16 normalized frequency band magnitudes using Hann-windowed Goertzel."""
    n = len(samples)
    if n == 0:
        return [0.0] * len(SPECTRUM_FREQS)

    if coeffs is None:
        coeffs = [2.0 * math.cos(2.0 * math.pi * f / sample_rate) for f in SPECTRUM_FREQS]
    if window is None:
        window = [0.5 * (1.0 - math.cos(2.0 * math.pi * i / max(1, n - 1))) for i in range(n)]

    # Normalize int16 samples to [-1.0, 1.0] and apply Hann window to prevent spectral leakage
    norm_samples = [(s / 32768.0) * w for s, w in zip(samples, window)]
    mags: List[float] = []
    for coeff in coeffs:
        s_prev = 0.0
        s_prev2 = 0.0
        for x in norm_samples:
            s = x + coeff * s_prev - s_prev2
            s_prev2 = s_prev
            s_prev = s
        power = s_prev2 * s_prev2 + s_prev * s_prev - coeff * s_prev * s_prev2
        mags.append(math.sqrt(max(0.0, power)) / (n * 0.25))
    return mags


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
        on_spectrum: Optional[Callable[[List[float]], None]] = None,
        on_stereo_spectrum: Optional[Callable[[List[float], List[float]], None]] = None,
        on_genre_hint: Optional[Callable[[str], None]] = None,
    ):
        self.on_beat = on_beat
        self.on_energy = on_energy
        self.on_spectrum = on_spectrum
        self.on_stereo_spectrum = on_stereo_spectrum
        self.on_genre_hint = on_genre_hint
        self._thread: Optional[threading.Thread] = None
        self._process: Optional[subprocess.Popen] = None
        self._stop_event = threading.Event()
        self._is_running = False
        self.delay_ms_override: Optional[int] = None  # None = auto (160ms on Bluetooth, 0ms wired)
        self.fixed_gain: Optional[float] = 1.0  # Fixed KeyboardVisualizer-style gain (None/0 = auto AGC)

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
            "--channels=2",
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
            logger.info(f"Audio energy monitor streaming from {source} (8kHz stereo, 20ms chunks).")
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

        # 160 stereo frames = 20ms at 8000Hz (320 int16 samples = 640 bytes)
        num_samples = 160
        chunk_size = num_samples * 4
        fmt = f"<{num_samples * 2}h"

        noise_floor = 0.002
        peak_rms = 0.020
        smooth_energy = 0.0
        last_rms = 0.0
        last_accent_time = 0.0
        last_sink_check = time.monotonic()

        # Precompute Hann window, Goertzel coefficients & per-band adaptive dB ceilings
        hann_window = [0.5 * (1.0 - math.cos(2.0 * math.pi * i / (num_samples - 1))) for i in range(num_samples)]
        goertzel_coeffs = [2.0 * math.cos(2.0 * math.pi * f / 8000.0) for f in SPECTRUM_FREQS]
        stereo_coeffs = goertzel_coeffs[::2]  # 8 log-spaced bands for L & R stereo channels
        n_bands = len(SPECTRUM_FREQS)
        band_db_peaks = [-24.0] * n_bands
        stereo_l_peaks = [-24.0] * 8
        stereo_r_peaks = [-24.0] * 8
        global_db_peak = -24.0

        # Real-time spectral genre classifier state (for --palette auto)
        bass_ema = 0.33
        mid_ema = 0.33
        treble_ema = 0.33
        beat_rate_ema = 0.0
        last_genre_check = time.monotonic()
        current_genre_palette = "fire"

        # Latency compensation ring buffer (20ms per chunk)
        # Auto-applies ~160ms delay on Bluetooth A2DP sinks (e.g. LDAC) to match acoustic arrival
        delay_queue: Deque[Tuple[float, Optional[List[float]], Optional[Tuple[List[float], List[float]]], bool, float]] = deque()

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

                # Read exact chunk_size bytes so stereo L/R framing stays aligned
                buf = bytearray()
                while len(buf) < chunk_size and not self._stop_event.is_set():
                    part = self._process.stdout.read(chunk_size - len(buf))
                    if not part:
                        break
                    buf.extend(part)
                if len(buf) < chunk_size:
                    time.sleep(0.02)
                    continue
                raw_bytes = bytes(buf)

                interleaved = struct.unpack(fmt, raw_bytes)
                left_samples = interleaved[0::2]
                right_samples = interleaved[1::2]
                samples = tuple((l + r) >> 1 for l, r in zip(left_samples, right_samples))
                rms = math.sqrt(sum(s * s for s in samples) / num_samples) / 32768.0

                # Silence gate: if practically silent, gently decay energy to 0
                if rms < 0.0005:
                    smooth_energy *= 0.85
                    if self.on_energy:
                        self.on_energy(smooth_energy)
                    if self.on_spectrum:
                        self.on_spectrum([0.0] * n_bands)
                    if self.on_stereo_spectrum:
                        self.on_stereo_spectrum([0.0] * 8, [0.0] * 8)
                    last_rms = rms
                    continue

                # Dynamic Auto-Calibration
                noise_floor = min(noise_floor * 0.998 + 0.002 * rms, rms)
                peak_rms = max(peak_rms * 0.994, rms, noise_floor + 0.008)
                dynamic_range = max(0.006, peak_rms - noise_floor)

                # 1. Continuous Loudness Envelope (Orchestral / Vocal Swell)
                instant_loudness = max(0.0, min(1.0, (rms - noise_floor) / dynamic_range))
                smooth_energy = 0.72 * smooth_energy + 0.28 * instant_loudness

                spec_payload: Optional[List[float]] = None
                stereo_payload: Optional[Tuple[List[float], List[float]]] = None

                # 1b. 16-Band Spectrum (Fixed KeyboardVisualizer-style Gain or Auto AGC)
                if self.on_spectrum:
                    raw_bands = compute_goertzel_bands(samples, 8000, goertzel_coeffs, hann_window)
                    if self.fixed_gain is not None and self.fixed_gain > 0.0:
                        # KeyboardVisualizer formula: deterministic nrml_ofst + nrml_scl * i, tuned so F-row is reserved for real peaks
                        gain_base = 7.5 * self.fixed_gain
                        norm_bands = [
                            max(0.0, min(1.0, (val * (1.0 + idx * 0.28) * gain_base) ** 1.15))
                            for idx, val in enumerate(raw_bands)
                        ]
                    else:
                        band_dbs = [
                            20.0 * math.log10(max(1e-6, val)) + idx * 0.85
                            for idx, val in enumerate(raw_bands)
                        ]
                        frame_peak_db = max(band_dbs)
                        if frame_peak_db > global_db_peak:
                            global_db_peak = 0.70 * global_db_peak + 0.30 * frame_peak_db
                        else:
                            global_db_peak = max(-24.0, global_db_peak - 0.04)
                        db_window = 24.0
                        floor_db = global_db_peak - db_window
                        norm_bands = [
                            max(0.0, min(1.0, (db - floor_db) / db_window)) ** 1.15
                            for db in band_dbs
                        ]

                    # 5-tap spatial smoothing across columns for a clean, cohesive wave
                    spatial_bands: List[float] = []
                    weights = (0.12, 0.22, 0.32, 0.22, 0.12)
                    for idx in range(n_bands):
                        acc = 0.0
                        for offset, w in zip((-2, -1, 0, 1, 2), weights):
                            j = max(0, min(n_bands - 1, idx + offset))
                            acc += norm_bands[j] * w
                        spatial_bands.append(acc)

                    spec_payload = spatial_bands

                # 1c. Stereo L/R 8-Band Spectrum
                if self.on_stereo_spectrum:
                    raw_l = compute_goertzel_bands(left_samples, 8000, stereo_coeffs, hann_window)
                    raw_r = compute_goertzel_bands(right_samples, 8000, stereo_coeffs, hann_window)
                    if self.fixed_gain is not None and self.fixed_gain > 0.0:
                        gain_base = 7.5 * self.fixed_gain
                        def _norm_channel(raw_ch: List[float], peaks: List[float]) -> List[float]:
                            return [
                                max(0.0, min(1.0, (val * (1.0 + idx * 0.56) * gain_base) ** 1.15))
                                for idx, val in enumerate(raw_ch)
                            ]
                    else:
                        min_st_peak = global_db_peak - 22.0
                        st_window = 22.0
                        def _norm_channel(raw_ch: List[float], peaks: List[float]) -> List[float]:
                            out: List[float] = []
                            for idx, val in enumerate(raw_ch):
                                db = 20.0 * math.log10(max(1e-6, val))
                                if db > peaks[idx]:
                                    peaks[idx] = 0.72 * peaks[idx] + 0.28 * db
                                else:
                                    peaks[idx] = max(min_st_peak, peaks[idx] - 0.04)
                                out.append(max(0.0, min(1.0, (db - (peaks[idx] - st_window)) / st_window)))
                            return out

                    stereo_payload = (
                        _norm_channel(raw_l, stereo_l_peaks),
                        _norm_channel(raw_r, stereo_r_peaks),
                    )

                # 2. Beat & Melodic Note Strike Detection
                delta = rms - last_rms
                last_rms = rms

                beat_fired = False
                accent_intensity = 0.0
                if delta > (dynamic_range * 0.14) and (now - last_accent_time) > 0.13:
                    accent_intensity = min(1.0, (delta / dynamic_range) * 2.4 + 0.35)
                    last_accent_time = now
                    beat_fired = True

                # Emit through latency-compensation queue
                effective_delay_ms = (
                    self.delay_ms_override
                    if self.delay_ms_override is not None
                    else (160 if "bluez_output" in current_source else 0)
                )
                target_chunks = max(1, (effective_delay_ms // 20) + 1)
                delay_queue.append((smooth_energy, spec_payload, stereo_payload, beat_fired, accent_intensity))
                while len(delay_queue) > target_chunks + 4:
                    delay_queue.popleft()
                if len(delay_queue) >= target_chunks:
                    d_energy, d_spec, d_stereo, d_beat, d_acc = delay_queue.popleft()
                    if self.on_energy:
                        self.on_energy(d_energy)
                    if d_spec is not None and self.on_spectrum:
                        self.on_spectrum(d_spec)
                    if d_stereo is not None and self.on_stereo_spectrum:
                        self.on_stereo_spectrum(d_stereo[0], d_stereo[1])
                    if d_beat:
                        self.on_beat(d_acc)

                # 3. Spectral Genre Classifier (updates smoothly every ~2s)
                if self.on_genre_hint and self.on_spectrum:
                    b_sum = sum(raw_bands[:4]) + 1e-6
                    m_sum = sum(raw_bands[4:11]) + 1e-6
                    t_sum = sum(raw_bands[11:]) + 1e-6
                    tot = b_sum + m_sum + t_sum
                    bass_ema = 0.96 * bass_ema + 0.04 * (b_sum / tot)
                    mid_ema = 0.96 * mid_ema + 0.04 * (m_sum / tot)
                    treble_ema = 0.96 * treble_ema + 0.04 * (t_sum / tot)
                    beat_rate_ema = 0.97 * beat_rate_ema + (0.03 if beat_fired else 0.0)

                    if (now - last_genre_check) > 2.0:
                        last_genre_check = now
                        if bass_ema > 0.43 and beat_rate_ema > 0.024:
                            # Strong rhythmic kick/bass -> Pop / EDM / Hip-Hop
                            target_pal = "cyber"
                        elif treble_ema > 0.075 and beat_rate_ema <= 0.024:
                            # Airy / sparkling highs, relaxed tempo -> Ambient / Lo-Fi / Synth
                            target_pal = "aurora"
                        else:
                            # Mid-focused harmonic warmth -> Classical / Acoustic / Piano
                            target_pal = "fire"

                        if target_pal != current_genre_palette:
                            current_genre_palette = target_pal
                            self.on_genre_hint(target_pal)

            except Exception as e:
                logger.debug(f"Audio monitor loop error: {e}")
                time.sleep(0.1)

        if self._process:
            try:
                self._process.terminate()
            except Exception:
                pass
            self._process = None
