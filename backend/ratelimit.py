from __future__ import annotations

import logging
import threading
import time

log = logging.getLogger(__name__)

_hits: dict[str, tuple[int, list[float]]] = {}  # key -> (window, hit times)
_lock = threading.Lock()
_swept = 0.0


def clear() -> None:
    with _lock:
        _hits.clear()


def blocked(key: str, limit: int, window_s: int) -> bool:
    """Return True when the bucket already holds `limit` hits in the window. Record nothing."""
    now = time.monotonic()
    with _lock:
        return sum(1 for t in _hits.get(key, (0, []))[1] if now - t < window_s) >= limit


def allow(key: str, limit: int, window_s: int) -> bool:
    global _swept
    now = time.monotonic()
    with _lock:
        if len(_hits) > 20000 and now - _swept > 1:  # a full table of live buckets is not rescanned per request
            _swept = now
            # Only buckets whose window has passed go: evicting a live one would reset its limit.
            gone = [k for k, (w, v) in _hits.items() if not v or now - v[-1] >= w]
            for k in gone:
                del _hits[k]
            log.debug("ratelimit evicted %d expired buckets", len(gone))
        lst = [t for t in _hits.get(key, (0, []))[1] if now - t < window_s]
        if len(lst) >= limit:
            _hits[key] = (window_s, lst)
            return False
        lst.append(now)
        _hits[key] = (window_s, lst)
        return True
