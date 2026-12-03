"""Startup / periodic checks of what Sleeper depends on.

Each check returns a short, human-readable warning (fits the LCD header)
or nothing when everything is fine. Checks must be cheap and must never
raise: they run at boot and then periodically while the app is idle.
"""
from __future__ import annotations

import logging
import os
import subprocess
from pathlib import Path

from sleeper.config import Config

log = logging.getLogger(__name__)


def _fstab_mountpoints() -> list[str]:
    try:
        lines = Path("/etc/fstab").read_text().splitlines()
    except OSError:
        return []
    points = []
    for line in lines:
        parts = line.split()
        if len(parts) >= 2 and not parts[0].startswith("#"):
            points.append(parts[1])
    return points


def check_stories(config: Config, story_count: int) -> str | None:
    path = config.stories_path
    if story_count > 0:
        return None
    # Is the stories dir (or a parent) supposed to be a network mount?
    expected_mount = next(
        (m for m in _fstab_mountpoints()
         if m != "/" and (str(path) == m or str(path).startswith(m.rstrip("/") + "/"))),
        None,
    )
    if expected_mount:
        # With x-systemd.automount the mountpoint always looks mounted, so
        # don't trust ismount(): no stories on a network share = NAS problem.
        return "NAS unreachable - no stories"
    if not path.is_dir():
        return f"Stories folder missing: {path}"
    return "No stories found (.mp3)"


def check_audio(config: Config) -> str | None:
    device = config.audio_output
    if config.alsa_card is not None and not Path(f"/proc/asound/card{config.alsa_card}").exists():
        return f"Audio card {config.alsa_card} not found"
    if device == "default":
        return None
    try:
        out = subprocess.run(
            ["aplay", "-L"], capture_output=True, text=True, timeout=5,
        ).stdout
    except (OSError, subprocess.SubprocessError) as exc:
        log.debug("aplay -L failed: %s", exc)
        return "Audio check failed (aplay missing?)"
    names = {line.strip() for line in out.splitlines() if line and not line[0].isspace()}
    if device not in names:
        return f"Audio device '{device}' not configured"
    return None


def check_input(config: Config) -> str | None:
    if config.input_backend == "touchscreen" and not Path(config.display_touch_device).exists():
        return "Touchscreen not detected"
    return None


def check_history(config: Config) -> str | None:
    directory = config.history_path.parent
    if not directory.is_dir() or not os.access(directory, os.W_OK):
        return "Play history not writable"
    return None


def run_checks(config: Config, story_count: int) -> list[str]:
    """Run every check; return warnings in priority order (most important first)."""
    warnings: list[str] = []
    for check in (
        lambda: check_stories(config, story_count),
        lambda: check_audio(config),
        lambda: check_input(config),
        lambda: check_history(config),
    ):
        try:
            result = check()
        except Exception:  # a broken check must never take the app down
            log.exception("Health check crashed")
            continue
        if result:
            warnings.append(result)
    return warnings
