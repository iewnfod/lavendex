# SPDX-License-Identifier: AGPL-3.0-or-later
"""Server-side cache of search results -- the "kernel level" cache of this fork.

Goal: reduce the number of requests sent *upstream* to the search engines
(the API-backed engines in particular have quota limits).  A search that is
repeated within the TTL is answered entirely from the cache: no engine is
contacted at all.

How it works
============

The plugin hooks into SearXNG's plugin chain (zero kernel changes):

- :py:obj:`SXNGPlugin.pre_search`: build the cache key from the search query;
  on a hit, restore the result container from the cache and return ``False``
  which skips all engine requests.  On a miss the search runs normally.

- :py:obj:`SXNGPlugin.post_search`: after a real search, snapshot the (merged)
  result container and store it in the cache backend.

The cache operates on the *result container* level, so it is independent of
the output format (HTML, JSON, CSV, RSS all benefit) and it also covers POST
searches -- which an HTTP-level (nginx) cache can not.

Cache key
=========

The key covers everything that changes what the engines return or how the
results are post-processed:

- SearXNG version (a version bump invalidates the whole cache, which keeps
  pickled result objects from poisoning the cache across incompatible
  releases)
- query, page number, time range, safe-search, language, engine list
  (engine references with category), engine_data (paging tokens)
- the set of active *plugins* (result post-processing such as
  tracker_url_remover or hostnames differs per user settings)

Because the engine list differs between logged-in users (engine-token rights)
and anonymous users, token-engine results can never leak into the anonymous
cache entries.

Not cached
==========

- external bangs (``!ddg query`` redirects instead of searching)
- searches with a user-defined timeout limit
- unresponsive engines / timings (a hit shows a clean engine list)

Configuration (``custom.toml``): see :py:obj:`searx.custom.cfg` ``[cache]``.

Debugging: every response carries a ``X-SXNG-Cache: HIT|MISS|BYPASS`` header.

----

"""

from __future__ import annotations

__all__ = ["SXNGPlugin", "cache_key", "snapshot_container", "restore_container"]

import hashlib
import logging
import pickle

import flask
from flask_babel import gettext

from searx import version as searx_version
from searx.plugins import Plugin, PluginInfo
from searx.custom import cfg, cache_backend

log: logging.Logger = logging.getLogger("searx.custom.cache")

PLUGIN_ID = "sxngcustomcache"

PAYLOAD_VERSION = 1
"""Bump to invalidate all cache entries after a payload layout change."""

# request-scoped marker (flask.g) keys
G_STATUS = "sxng_custom_cache_status"
G_KEY = "sxng_custom_cache_key"

STATUS_HIT = "HIT"
STATUS_MISS = "MISS"
STATUS_BYPASS = "BYPASS"


# ---------------------------------------------------------------------------
# key + serialization helpers (pure, unit-testable)
# ---------------------------------------------------------------------------


def cache_key(search) -> str:  # type: ignore[no-untyped-def]
    """Build the cache key of a :py:obj:`SearchWithPlugins` object."""

    sq = search.search_query
    engines = ",".join(sorted(f"{r.name}:{r.category}" for r in sq.engineref_list))
    plugins = ",".join(sorted(search.user_plugins or []))
    engine_data = repr(sorted((name, sorted(data.items())) for name, data in (sq.engine_data or {}).items()))

    parts = [
        f"v={searx_version.VERSION_TAG}",
        f"pv={PAYLOAD_VERSION}",
        f"q={sq.query}",
        f"p={sq.pageno}",
        f"t={sq.time_range or ''}",
        f"s={sq.safesearch}",
        f"l={sq.lang or ''}",
        f"e={engines}",
        f"u={plugins}",
        f"d={engine_data}",
    ]
    blob = "\n".join(parts).encode("utf-8", errors="replace")
    return hashlib.sha256(blob).hexdigest()


def snapshot_container(container) -> dict:  # type: ignore[no-untyped-def]
    """Everything of a (merged, not yet closed) result container worth caching."""

    # pylint: disable=protected-access
    return {
        "pv": PAYLOAD_VERSION,
        "main_results": list(container.main_results_map.values()),
        "infoboxes": list(container.infoboxes),
        "suggestions": list(container.suggestions),
        "answers": list(container.answers._answerlist),
        "corrections": list(container.corrections),
        "engine_data": {name: dict(data) for name, data in container.engine_data.items()},
        "paging": bool(container.paging),
    }


def restore_container(container, payload: dict) -> bool:  # type: ignore[no-untyped-def]
    """Restore a result container from a cached payload.

    Returns ``True`` on success, ``False`` if the payload does not fit (e.g.
    written by an incompatible version) -- the caller then treats it as a miss.
    """

    if not isinstance(payload, dict) or payload.get("pv") != PAYLOAD_VERSION:
        return False
    try:
        # pylint: disable=import-outside-toplevel
        from searx.results import AnswerSet

        answers = AnswerSet()
        for answer in payload["answers"]:
            answers.add(answer)

        container.main_results_map = {hash(result): result for result in payload["main_results"]}
        container.infoboxes = list(payload["infoboxes"])
        container.suggestions = set(payload["suggestions"])
        container.answers = answers
        container.corrections = set(payload["corrections"])
        container.engine_data = dict(payload["engine_data"])
        container.paging = bool(payload["paging"])
        # not restored (by design): unresponsive_engines, timings, redirect_url
        return True
    except (KeyError, TypeError, AttributeError):
        log.warning("searx.custom cache: incompatible payload -- treating as miss")
        return False


# ---------------------------------------------------------------------------
# plugin
# ---------------------------------------------------------------------------


class SXNGPlugin(Plugin):
    """Search result cache (server-side, not user-toggleable)."""

    id = PLUGIN_ID

    def __init__(self, plg_cfg) -> None:  # type: ignore[no-untyped-def]
        super().__init__(plg_cfg)
        # preference_section=None: this is a server-side feature, it must not
        # depend on (or be switchable by) user preferences.
        self.info = PluginInfo(
            id=self.id,
            name=gettext("Search result cache"),
            description=gettext("Answers repeated searches from a server-side cache"),
            preference_section=None,
        )

    # -- lifecycle ----------------------------------------------------------

    def init(self, app: flask.Flask) -> bool:
        cfg.load()
        enabled = bool(cfg.CFG.get("cache", {}).get("enabled"))
        backend = cache_backend.get_backend() if enabled else None
        if enabled and backend is None:
            log.warning("searx.custom cache: enabled but no usable backend -- caching is inactive")
        log.info("searx.custom cache: %s (backend: %s)", "active" if backend else "inactive", type(backend).__name__)

        app.after_request(self._after_request)
        return True

    # -- hooks ---------------------------------------------------------------

    def pre_search(self, request, search) -> bool:  # type: ignore[no-untyped-def]
        if getattr(flask.g, G_STATUS, None) is None:
            setattr(flask.g, G_STATUS, STATUS_BYPASS)

        backend = self._backend()
        if backend is None or not self._cacheable(search):
            return True

        key = cache_key(search)
        blob = backend.get(key)
        if blob is None:
            setattr(flask.g, G_STATUS, STATUS_MISS)
            setattr(flask.g, G_KEY, key)
            return True

        try:
            payload = pickle.loads(blob)
        except Exception:  # pylint: disable=broad-exception-caught
            log.warning("searx.custom cache: unpicklable entry -- treating as miss")
            setattr(flask.g, G_STATUS, STATUS_MISS)
            setattr(flask.g, G_KEY, key)
            return True

        if restore_container(search.result_container, payload):
            setattr(flask.g, G_STATUS, STATUS_HIT)
            log.debug("searx.custom cache: HIT q=%r", search.search_query.query)
            # returning False skips all engine requests
            return False

        setattr(flask.g, G_STATUS, STATUS_MISS)
        setattr(flask.g, G_KEY, key)
        return True

    def post_search(self, request, search) -> None:  # type: ignore[no-untyped-def]
        if getattr(flask.g, G_STATUS, None) != STATUS_MISS or not self._cacheable(search):
            return

        backend = self._backend()
        key = getattr(flask.g, G_KEY, None)
        if backend is None or not key:
            return

        try:
            payload = snapshot_container(search.result_container)
            blob = pickle.dumps(payload, protocol=pickle.HIGHEST_PROTOCOL)
        except Exception:  # pylint: disable=broad-exception-caught
            log.warning("searx.custom cache: snapshot failed -- not cached", exc_info=True)
            return

        cache_cfg = cfg.CFG.get("cache", {})
        max_bytes = int(cache_cfg.get("max_value_bytes") or 1024 * 1024)
        if len(blob) > max_bytes:
            log.debug("searx.custom cache: payload too big (%sB) -- not cached", len(blob))
            return

        has_results = bool(payload["main_results"] or payload["infoboxes"] or payload["answers"])
        ttl = int(cache_cfg.get("ttl_secs") or 1800) if has_results else int(cache_cfg.get("empty_ttl_secs") or 60)
        if backend.set(key, blob, ttl):
            log.debug("searx.custom cache: stored q=%r ttl=%ss (%sB)", search.search_query.query, ttl, len(blob))

    # -- internals ------------------------------------------------------------

    def _backend(self):  # type: ignore[no-untyped-def]
        if not cfg.CFG.get("cache", {}).get("enabled"):
            return None
        return cache_backend.get_backend()

    @staticmethod
    def _cacheable(search) -> bool:  # type: ignore[no-untyped-def]
        sq = search.search_query
        # external bangs redirect instead of searching
        if sq.external_bang:
            return False
        # user-requested timeout changes the outcome -> do not cache
        if sq.timeout_limit is not None:
            return False
        if not sq.engineref_list:
            return False
        return True

    def _after_request(self, response: flask.Response) -> flask.Response:
        status = getattr(flask.g, G_STATUS, None)
        if status:
            response.headers["X-SXNG-Cache"] = status
        return response
