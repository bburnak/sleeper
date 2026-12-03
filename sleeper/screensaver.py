"""Turn the LCD dark after a period without input; any input wakes it.

The tft35a panel's backlight is hard-wired on (the fbtft driver rejects
FBIOBLANK), so "off" means drawing a fully black frame. The input that wakes
the screen is swallowed so a tap in the dark can't hit Stop or Next.
"""
from __future__ import annotations

import logging
import threading
import time
from typing import Callable

from sleeper.display.base import DisplayBackend

log = logging.getLogger(__name__)


class ScreenSaver:
    def __init__(
        self,
        display: DisplayBackend,
        timeout_minutes: float,
        keep_awake: Callable[[], bool] = lambda: False,
    ) -> None:
        self._display = display
        self._timeout = timeout_minutes * 60
        self._keep_awake = keep_awake  # e.g. "there are health warnings to show"
        self._lock = threading.Lock()
        self._last_activity = time.monotonic()
        self._asleep = False
        self._stop = threading.Event()

    @property
    def enabled(self) -> bool:
        return self._timeout > 0

    def on_input(self) -> bool:
        """Record user input. Return True if it woke the screen (caller should swallow it)."""
        with self._lock:
            self._last_activity = time.monotonic()
            was_asleep = self._asleep
            self._asleep = False
        if was_asleep:
            log.info("Screen woken by input")
            self._display.set_sleeping(False)
        return was_asleep

    def run(self) -> None:
        if not self.enabled:
            return
        while not self._stop.wait(5):
            with self._lock:
                idle = time.monotonic() - self._last_activity
                should_sleep = (
                    not self._asleep and idle >= self._timeout and not self._keep_awake()
                )
                should_wake = self._asleep and self._keep_awake()
                if should_sleep:
                    self._asleep = True
                elif should_wake:
                    self._asleep = False
            if should_sleep:
                log.info("No input for %.0f min, turning screen off", idle / 60)
                self._display.set_sleeping(True)
            elif should_wake:
                log.info("Waking screen to show a warning")
                self._display.set_sleeping(False)

    def stop(self) -> None:
        self._stop.set()
