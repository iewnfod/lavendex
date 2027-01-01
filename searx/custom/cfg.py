# SPDX-License-Identifier: AGPL-3.0-or-later
"""Configuration of the ``searx.custom`` fork extensions.

All fork settings live in a single TOML file placed next to SearXNG's
``settings.yml`` (by default ``/etc/searxng/custom.toml``).  The path can be
forced with the ``SEARXNG_CUSTOM_CFG`` environment variable.  A missing file is
not an error: the defaults below apply and every feature that needs more
configuration (e.g. OIDC) degrades gracefully.

Environment variables override values from the file, which is useful for
secrets in container deployments:

- ``SEARXNG_CUSTOM_CFG``: path of the TOML file
- ``SEARXNG_CUSTOM_DATA_DIR``: directory for mutable fork data (user DB, SQLite cache)
- ``OIDC_ISSUER``, ``OIDC_CLIENT_ID``, ``OIDC_CLIENT_SECRET``, ``OIDC_REDIRECT_URI``

An annotated example lives in :py:obj:`searx.custom.custom.toml.example`.

----

"""

from __future__ import annotations

__all__ = ["CFG", "cfg_file", "data_dir", "load"]

import copy
import logging
import os
import tempfile
import tomllib
from pathlib import Path
from typing import Any

from searx import settings_loader

log: logging.Logger = logging.getLogger(__name__)

CFG: dict[str, dict[str, Any]] = {}
"""The fork configuration (a dict of sections); filled by :py:obj:`load`."""

DEFAULTS: dict[str, dict[str, Any]] = {
    "general": {
        "data_dir": "",  # empty -> data_dir() default, see below
    },
    "cache": {
        "enabled": True,
        "ttl_secs": 30 * 60,  # TTL of cached searches (default 30 minutes)
        "empty_ttl_secs": 60,  # short TTL for empty results (anti hammering)
        "backend": "auto",  # "auto" | "valkey" | "sqlite"
        "sqlite_path": "",  # empty -> <data_dir>/cache.db
        "key_prefix": "sxng:cache:",
        "max_value_bytes": 1024 * 1024,  # skip caching values bigger than this
    },
    "oidc": {
        "issuer": "",
        "client_id": "",
        "client_secret": "",
        "redirect_uri": "",  # empty -> https://<current host>/oauth/callback
        # empty -> the login redirect URI: providers such as Casdoor check
        # post_logout_redirect_uri against the client's registered URIs
        "post_logout_redirect_uri": "",
        "scopes": ["openid", "profile", "email"],
        "token_auth": "basic",  # "basic" (HTTP basic) or "post" (in the form)
    },
    "session": {
        "ttl_hours": 168,  # signed-cookie session lifetime (7 days)
        "cookie_secure": True,  # false only if you also log in over plain http
    },
    "authz": {
        # Who may log in to this instance at all.
        "groups_claim": "groups",
        "allowed_users": [],  # email / sub / preferred_username
        "allowed_groups": [],  # both empty -> anyone who can log in is allowed
        # Initial administrators (bootstrap): they can flip the per-user
        # "engine token" switches on the /custom/admin page.
        "admins": [],  # email / sub / preferred_username
    },
    "userdb": {
        "path": "",  # empty -> <data_dir>/users.db
    },
    "site_names": {
        # Optional site-names lists (the upstream optional/ data, i.e. the
        # dist-all branch instead of dist) -- see searx.custom.site_names
        "optional": False,  # master switch
        "optional_all": False,  # true -> every optional list, whatever they are
        "optional_lists": {},  # optional_all = false -> only these: "<file name of optional/<name>.txt>": true
    },
}

_ENV_OVERRIDES: tuple[tuple[str, str, str], ...] = (
    # (env var, section, key)
    ("OIDC_ISSUER", "oidc", "issuer"),
    ("OIDC_CLIENT_ID", "oidc", "client_id"),
    ("OIDC_CLIENT_SECRET", "oidc", "client_secret"),
    ("OIDC_REDIRECT_URI", "oidc", "redirect_uri"),
)


def cfg_file() -> Path:
    """Path of the fork's TOML configuration file."""
    env = os.environ.get("SEARXNG_CUSTOM_CFG")
    if env:
        return Path(env)
    folder = settings_loader.get_user_cfg_folder()
    if folder is None:
        return Path("/etc/searxng/custom.toml")
    return Path(folder) / "custom.toml"


CONTAINER_DATA_PATH = Path("/var/cache/searxng")
"""Data volume of the container image (``core-data`` in ``container/docker-compose.yml``)."""


def data_dir() -> Path:
    """Directory for mutable fork data (user DB, SQLite cache).

    ``[general] data_dir`` (``custom.toml``) and the ``SEARXNG_CUSTOM_DATA_DIR``
    environment variable override the location.  The default depends on where
    SearXNG runs -- it is never the configuration folder (``/etc/searxng``):

    - container: :py:obj:`CONTAINER_DATA_PATH` is mounted, the data goes to
      ``/var/cache/searxng/custom-data`` (next to the upstream favicon cache)
    - outside a container (development): ``<temp dir>/searxng-custom-data``,
      the same idea as the favicon cache default (``/tmp/faviconcache.db``)

    """
    override = CFG.get("general", {}).get("data_dir") or os.environ.get("SEARXNG_CUSTOM_DATA_DIR")
    if override:
        return Path(override)
    if CONTAINER_DATA_PATH.is_dir():
        return CONTAINER_DATA_PATH / "custom-data"
    return Path(tempfile.gettempdir()) / "searxng-custom-data"


def _deep_merge(base: dict[str, Any], override: dict[str, Any]) -> dict[str, Any]:
    for key, value in override.items():
        if isinstance(value, dict) and isinstance(base.get(key), dict):
            _deep_merge(base[key], value)
        else:
            base[key] = value
    return base


def load() -> dict[str, dict[str, Any]]:
    """(Re)load the fork configuration into :py:obj:`CFG` and return it.

    A missing or broken configuration file is logged but never raises: the
    fork must not take the whole search engine down.
    """

    cfg = copy.deepcopy(DEFAULTS)

    path = cfg_file()
    if path.is_file():
        try:
            data: dict[str, Any] = tomllib.loads(path.read_text(encoding="utf-8"))
            _deep_merge(cfg, data)
        except (OSError, tomllib.TOMLDecodeError) as exc:
            log.error("searx.custom: cannot read %s (%s) -- using defaults", path, exc)
    elif path.exists():
        log.warning("searx.custom: %s exists but is not a regular file", path)

    for env, section, key in _ENV_OVERRIDES:
        value = os.environ.get(env)
        if value:
            cfg[section][key] = value

    # normalize common user input
    cfg["oidc"]["issuer"] = str(cfg["oidc"].get("issuer") or "").rstrip("/")
    if not isinstance(cfg["site_names"].get("optional_lists"), dict):
        log.warning(
            "searx.custom: [site_names] optional_lists must be a table ([site_names.optional_lists]) -- ignoring it"
        )
        cfg["site_names"]["optional_lists"] = {}

    globals()['CFG'] = cfg
    return cfg
