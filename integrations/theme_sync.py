"""
System Wallpaper / Desktop Theme Sync for Smoky Velvet.
Watches Caelestia's dynamic scheme (~/.local/state/caelestia/scheme.json)
and maps the wallpaper-derived palette onto the URX Core75 using optical diode calibration.
"""
from __future__ import annotations
import json
import logging
import threading
from pathlib import Path
from typing import Callable, Optional, Tuple
from core.color import Color

logger = logging.getLogger(__name__)

DEFAULT_SCHEME_PATH = Path.home() / ".local" / "state" / "caelestia" / "scheme.json"

ThemeCallback = Callable[[Color, Color, str, str], None]


def parse_caelestia_scheme(scheme_path: Path) -> Optional[Tuple[Color, Color, str, str]]:
    """
    Parse Caelestia scheme.json and return calibrated (base_color, ripple_color, name, mode).
    Applies URX Core75 optical diode calibration so colors match the screen.
    """
    if not scheme_path.exists():
        return None

    try:
        data = json.loads(scheme_path.read_text(encoding="utf-8"))
    except Exception as e:
        logger.debug(f"Failed to read theme scheme {scheme_path}: {e}")
        return None

    colours = data.get("colours", {})
    if not colours:
        return None

    name = str(data.get("name", "dynamic"))
    mode = str(data.get("mode", "dark"))

    # Prefer rich palette key color for base illumination, falling back to primary
    raw_base_hex = (
        colours.get("primaryPaletteKeyColor")
        or colours.get("primary_paletteKeyColor")
        or colours.get("primary")
    )
    raw_ripple_hex = (
        colours.get("term1")
        or colours.get("tertiary")
        or colours.get("secondary")
        or colours.get("primary")
    )

    if not raw_base_hex:
        return None

    base_srgb = Color.from_hex(raw_base_hex)
    ripple_srgb = Color.from_hex(raw_ripple_hex) if raw_ripple_hex else Color(255, 255, 255)

    # Calibrate for URX Core75's strong Green/Blue diodes so colors match screen visually
    base_cal = base_srgb.calibrate_urx()
    ripple_cal = ripple_srgb.calibrate_urx()

    return (base_cal, ripple_cal, name, mode)


class SystemThemeWatcher:
    """Watches Caelestia scheme.json for wallpaper/system theme changes."""

    def __init__(
        self,
        on_theme_change: ThemeCallback,
        scheme_path: Optional[Path] = None,
        poll_interval: float = 1.0,
    ):
        self.on_theme_change = on_theme_change
        self.scheme_path = scheme_path or DEFAULT_SCHEME_PATH
        self.poll_interval = poll_interval

        self._stop_event = threading.Event()
        self._thread: Optional[threading.Thread] = None
        self._is_running = False
        self._last_mtime: Optional[float] = None

    @property
    def is_running(self) -> bool:
        return self._is_running

    @property
    def is_available(self) -> bool:
        return self.scheme_path.exists()

    def sync_now(self) -> bool:
        """Immediately read scheme.json and apply if valid."""
        parsed = parse_caelestia_scheme(self.scheme_path)
        if not parsed:
            return False
        base_col, ripple_col, name, mode = parsed
        try:
            self._last_mtime = self.scheme_path.stat().st_mtime
        except Exception:
            pass
        self.on_theme_change(base_col, ripple_col, name, mode)
        return True

    def _watch_loop(self) -> None:
        while not self._stop_event.wait(timeout=self.poll_interval):
            try:
                if not self.scheme_path.exists():
                    continue
                mtime = self.scheme_path.stat().st_mtime
                if self._last_mtime is None or mtime != self._last_mtime:
                    self._last_mtime = mtime
                    parsed = parse_caelestia_scheme(self.scheme_path)
                    if parsed:
                        base_col, ripple_col, name, mode = parsed
                        self.on_theme_change(base_col, ripple_col, name, mode)
            except Exception as e:
                logger.debug(f"Theme watcher error: {e}")

    def start(self) -> bool:
        if self._is_running:
            return True
        self._stop_event.clear()
        self._is_running = True
        self.sync_now()
        self._thread = threading.Thread(
            target=self._watch_loop,
            daemon=True,
            name="SystemThemeWatcher",
        )
        self._thread.start()
        logger.info(f"System theme watcher started on {self.scheme_path}")
        return True

    def stop(self) -> None:
        self._stop_event.set()
        self._is_running = False
        if self._thread and self._thread.is_alive():
            self._thread.join(timeout=0.5)
            self._thread = None
        logger.info("System theme watcher stopped.")
