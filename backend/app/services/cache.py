"""A small in-memory cache for slow read-only responses (the comparison and outcomes pages).

Responses are kept for CACHE_SECONDS, keyed by the endpoint and its filters. Only successful responses
are kept. The cache is per process and is cleared when the API restarts. Scores change only when a run is
loaded, so a load is visible within CACHE_SECONDS, or at once after a restart.
"""
import threading
import time
from functools import wraps

CACHE_SECONDS = 300
_store: dict = {}
_lock = threading.Lock()


def cached(fn):
    """Cache fn's return value for CACHE_SECONDS. The database session argument (db) is not part of the key."""

    @wraps(fn)
    def wrapper(*args, **kwargs):
        key = (fn.__name__, tuple(sorted((k, repr(v)) for k, v in kwargs.items() if k != "db")))
        now = time.monotonic()
        with _lock:
            hit = _store.get(key)
            if hit and now - hit[0] < CACHE_SECONDS:
                return hit[1]
        value = fn(*args, **kwargs)
        with _lock:
            _store[key] = (time.monotonic(), value)
        return value

    return wrapper
