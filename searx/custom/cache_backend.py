# SPDX-License-Identifier: AGPL-3.0-or-later
"""KV storage backends for the fork's search-result cache.

Two backends are implemented behind a common (pickle based) interface:

- :py:obj:`ValkeyBackend`: uses the instance's Valkey/Redis connection
  (:py:obj:`searx.valkeydb`) -- shared between all workers, native TTL.

- :py:obj:`SQLiteBackend`: adapter around upstream's
  :py:obj:`searx.cache.ExpireCacheSQLite` -- zero external dependencies, used
  when no Valkey is configured (local dev, tests) or as fallback.

The active backend is selected by ``custom.toml``:

.. code:: toml

    [cache]
    backend = "auto"   # "auto" | "valkey" | "sqlite"

``auto`` picks Valkey when the instance has a usable ``valkey.url`` and falls
back to SQLite otherwise.  A broken backend never raises into a search
request: :py:obj:`get` returns ``None`` (cache miss) and :py:obj:`set`
returns ``False``.

----

"""

from __future__ import annotations

__all__ = ["CacheBackend", "ValkeyBackend", "SQLiteBackend", "get_backend", "reset_backend"]

import abc
import logging
from pathlib import Path
from typing import Any

from searx.custom import cfg

log: logging.Logger = logging.getLogger("searx.custom.cache_backend")

CTX_SEARCH = "search"
"""Table/context name of the search cache in the SQLite backend."""


class CacheBackend(abc.ABC):
    """A key/value backend for opaque ``bytes`` blobs with a per-entry TTL.

    Serialization/deserialization is the caller's job (the cache plugin
    pickles), the backends only move bytes.
    """

    @abc.abstractmethod
    def get(self, key: str) -> bytes | None:
        """Return the blob stored under ``key`` or ``None`` on a miss.

        Corrupted entries are dropped and reported as a miss.
        """

    @abc.abstractmethod
    def set(self, key: str, blob: bytes, ttl: int) -> bool:
        """Store ``blob`` under ``key`` for ``ttl`` seconds."""

    @abc.abstractmethod
    def clear(self) -> int:
        """Remove all entries of this cache; returns the number removed."""


class ValkeyBackend(CacheBackend):
    """Cache in the instance's Valkey DB (shared across workers, native TTL)."""

    def __init__(self, client, prefix: str) -> None:  # type: ignore[no-untyped-def]
        self.client = client
        self.prefix = prefix

    def _k(self, key: str) -> str:
        return self.prefix + key

    def get(self, key: str) -> bytes | None:
        try:
            raw = self.client.get(self._k(key))
        except Exception:  # pylint: disable=broad-exception-caught
            log.warning("searx.custom cache: valkey GET failed (treated as miss)", exc_info=True)
            return None
        if raw is None:
            return None
        if not isinstance(raw, (bytes, bytearray)):
            # someone else stored a non-blob under our key
            log.warning("searx.custom cache: corrupted entry %r dropped", key)
            self.delete(key)
            return None
        return bytes(raw)

    def set(self, key: str, blob: bytes, ttl: int) -> bool:
        try:
            self.client.setex(self._k(key), int(ttl), blob)
            return True
        except Exception:  # pylint: disable=broad-exception-caught
            log.warning("searx.custom cache: valkey SET failed", exc_info=True)
            return False

    def delete(self, key: str) -> None:
        try:
            self.client.delete(self._k(key))
        except Exception:  # pylint: disable=broad-exception-caught
            log.warning("searx.custom cache: valkey DELETE failed", exc_info=True)

    def clear(self) -> int:
        deleted = 0
        try:
            for key in self.client.scan_iter(match=self.prefix + "*"):
                self.client.delete(key)
                deleted += 1
        except Exception:  # pylint: disable=broad-exception-caught
            log.warning("searx.custom cache: valkey CLEAR failed", exc_info=True)
        return deleted


class SQLiteBackend(CacheBackend):
    """Cache in a SQLite file, based on upstream's :py:obj:`searx.cache.ExpireCache`.

    The DB file is dedicated to this cache, so truncating it can never affect
    other SearXNG SQLite applications (engines cache, favicons, limiter).
    """

    def __init__(self, db_path: str, max_value_bytes: int) -> None:
        # pylint: disable=import-outside-toplevel
        from searx.cache import ExpireCache, ExpireCacheCfg

        Path(db_path).parent.mkdir(parents=True, exist_ok=True)
        self.cache_cfg = ExpireCacheCfg(
            name="fork-search-cache",
            db_url=db_path,
            MAX_VALUE_LEN=max_value_bytes,
            MAINTENANCE_MODE="auto",
        )
        self.cache: ExpireCache = ExpireCache.build_cache(self.cache_cfg)

    def get(self, key: str) -> bytes | None:
        try:
            blob = self.cache.get(key, default=None, ctx=CTX_SEARCH)
        except Exception:  # pylint: disable=broad-exception-caught
            log.warning("searx.custom cache: sqlite GET failed (treated as miss)", exc_info=True)
            return None
        return blob if isinstance(blob, (bytes, bytearray)) else None

    def set(self, key: str, blob: bytes, ttl: int) -> bool:
        try:
            return bool(self.cache.set(key, blob, expire=int(ttl), ctx=CTX_SEARCH))
        except Exception:  # pylint: disable=broad-exception-caught
            log.warning("searx.custom cache: sqlite SET failed", exc_info=True)
            return False

    def clear(self) -> int:
        try:
            self.cache.maintenance(force=True, truncate=True)
            return 0  # SQLiteAppl does not report the number of dropped rows
        except Exception:  # pylint: disable=broad-exception-caught
            log.warning("searx.custom cache: sqlite CLEAR failed", exc_info=True)
            return 0


_backend: CacheBackend | None = None
_initialized: bool = False


def get_backend() -> CacheBackend | None:
    """Return the process-wide cache backend (lazy singleton).

    ``None`` means "caching disabled / no usable backend": callers must treat
    this as an always-miss cache.
    """

    global _backend, _initialized  # pylint: disable=global-statement
    if not _initialized:
        _initialized = True
        _backend = _build()
    return _backend


def reset_backend() -> None:
    """Drop the singleton (used by tests to force a re-selection)."""

    global _backend, _initialized  # pylint: disable=global-statement
    _backend = None
    _initialized = False


def _build() -> CacheBackend | None:
    cache_cfg = cfg.CFG.get("cache", {})
    choice = str(cache_cfg.get("backend", "auto")).lower()
    prefix = str(cache_cfg.get("key_prefix", "sxng:cache:"))
    max_value_bytes = int(cache_cfg.get("max_value_bytes") or 1024 * 1024)

    if choice in ("auto", "valkey"):
        valkey_ok = False
        try:
            # pylint: disable=import-outside-toplevel
            from searx import valkeydb

            if valkeydb.client() is None:
                valkeydb.initialize()
            client = valkeydb.client()
            if client is not None and client.ping():
                valkey_ok = True
        except Exception:  # pylint: disable=broad-exception-caught
            log.warning("searx.custom cache: valkey not usable", exc_info=True)

        if valkey_ok:
            log.info("searx.custom cache: using valkey backend (prefix %r)", prefix)
            return ValkeyBackend(client, prefix)  # type: ignore[arg-type]
        if choice == "valkey":
            log.error("searx.custom cache: valkey backend requested but not usable -- cache disabled")
            return None
        log.info("searx.custom cache: valkey not usable, falling back to SQLite backend")

    db_path = str(cache_cfg.get("sqlite_path") or (cfg.data_dir() / "cache.db"))
    try:
        backend = SQLiteBackend(db_path, max_value_bytes)
        log.info("searx.custom cache: using SQLite backend (%s)", db_path)
        return backend
    except Exception:  # pylint: disable=broad-exception-caught
        log.exception("searx.custom cache: cannot open SQLite backend %s -- cache disabled", db_path)
        return None
