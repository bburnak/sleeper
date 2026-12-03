from __future__ import annotations

import logging
import os
import shutil
import threading
import time
from pathlib import Path

from sleeper.history import PlayHistory
from sleeper.selector import StorySelector, pick_least_played

log = logging.getLogger(__name__)

# How long to wait before retrying a fill that could not finish (NAS down,
# copy error, ...).
_RETRY_SEC = 300.0


class StoryCache:
    """Keeps a local copy of ``size`` stories so playback never waits on the NAS.

    A background thread tops the cache up from the NAS whenever a story is
    released (played or skipped). Unplayed stories stay until they're played.
    """

    def __init__(
        self,
        cache_dir: Path,
        size: int,
        source: StorySelector,
        history: PlayHistory,
    ) -> None:
        self._dir = cache_dir
        self._size = size
        self._source = source
        self._history = history
        self._lock = threading.Lock()
        self._wake = threading.Event()
        self._stop = threading.Event()

    # ── Used by the session ──

    def files(self) -> list[str]:
        try:
            return sorted(p.name for p in self._dir.iterdir() if p.suffix.lower() == ".mp3")
        except OSError:
            return []

    def pick(self, exclude: str | None = None) -> str | None:
        stories = [s for s in self.files() if s != exclude]
        if not stories:
            return None
        choice = pick_least_played(stories, self._history)
        log.info("Selected cached story '%s' (%d cached)", choice, len(stories) + (exclude is not None))
        return choice

    def path(self, name: str) -> Path:
        return self._dir / name

    def release(self, name: str) -> None:
        """Delete a played/skipped story and let the filler replace it."""
        try:
            (self._dir / name).unlink()
            log.info("Removed played story from cache: %s", name)
        except FileNotFoundError:
            pass
        except OSError as e:
            log.warning("Could not remove cached story %s: %s", name, e)
        self._wake.set()

    # ── Background filler ──

    def run(self) -> None:
        self._dir.mkdir(parents=True, exist_ok=True)
        for part in self._dir.glob("*.part"):
            part.unlink(missing_ok=True)
        while not self._stop.is_set():
            try:
                complete = self._fill()
            except Exception:
                log.exception("Cache fill failed")
                complete = False
            # Sleep until a story is released, or retry later if the NAS failed.
            self._wake.wait(None if complete else _RETRY_SEC)
            self._wake.clear()

    def stop(self) -> None:
        self._stop.set()
        self._wake.set()

    def _fill(self) -> bool:
        """Copy stories in until the cache holds ``size`` fresh ones. True when done."""
        while not self._stop.is_set():
            cached = set(self.files())
            if len(cached) >= self._size:
                return True
            name = self._choose(cached)
            if name is None or not self._copy(name):
                return False
        return True

    def _choose(self, cached: set[str]) -> str | None:
        candidates = [s for s in self._source.list_stories() if s not in cached]
        if not candidates:
            log.warning("No NAS stories available to cache")
            return None
        return pick_least_played(candidates, self._history, quiet=True)

    def _copy(self, name: str) -> bool:
        src = self._source.story_path(name)
        tmp = self._dir / (name + ".part")
        t0 = time.monotonic()
        try:
            shutil.copyfile(src, tmp)
            os.replace(tmp, self._dir / name)
        except OSError as e:
            log.warning("Could not cache %s: %s", name, e)
            tmp.unlink(missing_ok=True)
            return False
        log.info("Cached %s in %.1fs", name, time.monotonic() - t0)
        return True
