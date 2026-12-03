from __future__ import annotations

import logging
import os
import random
import shutil
import threading
import time
from datetime import datetime, timedelta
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
    released (played or skipped), and once a day at ``refresh_time`` marks
    every cached story stale and swaps them all for fresh picks, one at a time,
    so the cache stays full while it turns over.
    """

    def __init__(
        self,
        cache_dir: Path,
        size: int,
        refresh_time: str,
        source: StorySelector,
        history: PlayHistory,
    ) -> None:
        self._dir = cache_dir
        self._size = size
        self._refresh_h, self._refresh_m = (int(p) for p in refresh_time.split(":"))
        self._source = source
        self._history = history
        self._lock = threading.Lock()
        self._wake = threading.Event()
        self._stop = threading.Event()
        self._stale: set[str] = set()
        self._in_use: str | None = None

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

    def set_in_use(self, name: str | None) -> None:
        """Protect the story mpv is playing from being deleted by a refresh."""
        with self._lock:
            self._in_use = name

    def release(self, name: str) -> None:
        """Delete a played/skipped story and let the filler replace it."""
        with self._lock:
            if self._in_use == name:
                self._in_use = None
            self._stale.discard(name)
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
        next_refresh = self._next_refresh()
        while not self._stop.is_set():
            if datetime.now() >= next_refresh:
                with self._lock:
                    self._stale = set(self.files())
                log.info("Daily cache refresh: replacing %d stories", len(self._stale))
                next_refresh = self._next_refresh()
            try:
                complete = self._fill()
            except Exception:
                log.exception("Cache fill failed")
                complete = False
            timeout = (next_refresh - datetime.now()).total_seconds()
            if not complete:
                timeout = min(timeout, _RETRY_SEC)
            self._wake.wait(max(1.0, timeout))
            self._wake.clear()

    def stop(self) -> None:
        self._stop.set()
        self._wake.set()

    def _next_refresh(self) -> datetime:
        now = datetime.now()
        t = now.replace(hour=self._refresh_h, minute=self._refresh_m, second=0, microsecond=0)
        return t if t > now else t + timedelta(days=1)

    def _fill(self) -> bool:
        """Copy stories in until the cache holds ``size`` fresh ones. True when done."""
        while not self._stop.is_set():
            cached = set(self.files())
            with self._lock:
                self._stale &= cached
                fresh = len(cached - self._stale)
            if fresh >= self._size:
                break
            name = self._choose(cached)
            if name is None:
                return False
            if not self._copy(name):
                return False
            self._drop_one_stale()
        # Cache already full of fresh stories: anything stale is surplus.
        while self._drop_one_stale():
            pass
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

    def _drop_one_stale(self) -> bool:
        with self._lock:
            victims = [s for s in self._stale if s != self._in_use]
            if not victims:
                return False
            victim = random.choice(victims)
            self._stale.discard(victim)
        (self._dir / victim).unlink(missing_ok=True)
        return True
