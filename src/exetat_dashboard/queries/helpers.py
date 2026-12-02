"""Shared database access and parameterized filter helpers."""
import logging
import os
import threading
import time
from collections import OrderedDict

import pandas as pd

logger = logging.getLogger(__name__)


class QueryError(RuntimeError):
    """A database read failed; details belong in server logs, never in the UI."""


def get_connection():
    # Keep the host project's connection implementation; importing this lazily
    # lets Dash render an empty state if the external database package is absent.
    from database.db import get_connection as connect
    return connect()


# ---------------------------------------------------------------------------
# Query result cache
# ---------------------------------------------------------------------------
# EXETAT results are historical (finished exam sessions), so identical reads
# return identical rows until the database is re-imported. Every filter
# (year, option, province, school, search text, paging) reaches SQL as a bound
# parameter, so (query text, params) is a complete and exact cache key.
#
# Memory is bounded by an LRU entry limit; the dashboard's frames are small
# (aggregates, or at most a few hundred rows). A TTL makes a database re-import
# visible without restarting the app. Only successful reads are cached: an
# outage is never remembered as an empty result.
#   EXETAT_QUERY_CACHE_SIZE  max cached results per process (0 disables; default 512)
#   EXETAT_QUERY_CACHE_TTL   seconds before an entry expires (default 21600 = 6 h)
_CACHE_SIZE = int(os.getenv("EXETAT_QUERY_CACHE_SIZE", "512"))
_CACHE_TTL = float(os.getenv("EXETAT_QUERY_CACHE_TTL", "21600"))


class _QueryCache:
    def __init__(self, max_entries: int, ttl: float):
        self.max_entries, self.ttl = max_entries, ttl
        self._entries: OrderedDict = OrderedDict()  # key -> (stored_at, frame)
        self._lock = threading.Lock()
        self._inflight: dict = {}  # key -> Lock held by the thread computing it

    def get_or_load(self, key, load):
        if self.max_entries <= 0 or key is None:
            return load()
        frame = self._get(key)
        if frame is not None:
            return frame.copy()
        # Single-flight: concurrent identical cold requests (e.g. several
        # visitors opening the home page) wait for one SQL read, not N.
        with self._lock:
            key_lock = self._inflight.setdefault(key, threading.Lock())
        with key_lock:
            frame = self._get(key)
            if frame is None:
                frame = load()
                self._put(key, frame)
        with self._lock:
            if self._inflight.get(key) is key_lock:
                del self._inflight[key]
        # Callers add columns to returned frames; never hand out the cached one.
        return frame.copy()

    def _get(self, key):
        with self._lock:
            entry = self._entries.get(key)
            if entry is None:
                return None
            stored_at, frame = entry
            if time.monotonic() - stored_at > self.ttl:
                del self._entries[key]
                return None
            self._entries.move_to_end(key)
            return frame

    def _put(self, key, frame):
        with self._lock:
            self._entries[key] = (time.monotonic(), frame)
            self._entries.move_to_end(key)
            while len(self._entries) > self.max_entries:
                self._entries.popitem(last=False)

    def clear(self):
        with self._lock:
            self._entries.clear()


_query_cache = _QueryCache(_CACHE_SIZE, _CACHE_TTL)


def clear_query_cache():
    """Drop every cached result (e.g. after re-importing data, or in tests)."""
    _query_cache.clear()


def _cache_key(query: str, params):
    """Hashable key, or None when params cannot be hashed (read uncached)."""
    if params is None:
        key = (query, None)
    elif isinstance(params, dict):
        key = (query, tuple(sorted(params.items())))
    else:
        key = (query, tuple(params))
    try:
        hash(key)
    except TypeError:
        return None
    return key


def _fetch_frame(query: str, params=None) -> pd.DataFrame:
    conn = get_connection()
    try:
        return pd.read_sql(query, con=conn, params=params)
    finally:
        try:
            conn.close()
        except Exception:
            pass


def _read_sql(query: str, params=None, default=None, *, raise_on_error=False):
    try:
        return _query_cache.get_or_load(_cache_key(query, params), lambda: _fetch_frame(query, params))
    except Exception as exc:
        logger.warning("Database read failed (%s)", type(exc).__name__)
        if raise_on_error:
            raise QueryError("Data is temporarily unavailable. Please try again.") from exc
        return default


def _build_option_clause(option: str | None):
    if option in (None, "", "Toutes les options"):
        return "", ()
    return " AND o.option_name = %s", (option,)


def _build_province_clause(province: str | None, alias: str = "p26"):
    """Optional AND clause filtering on the post-reform (26) province name.

    Only usable in queries that already JOIN pr_after_reform26 (aliased as
    `alias`, default 'p26') — see queries/province.py and
    queries/overview.py for the join pattern
    (schools -> educational_province -> pr_after_reform26).
    """
    if province in (None, "", "Toutes les provinces"):
        return "", ()
    return f" AND {alias}.name = %s", (province,)
