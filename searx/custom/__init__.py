# SPDX-License-Identifier: AGPL-3.0-or-later
"""Fork extensions of this SearXNG fork -- the ``searx.custom`` package.

This package is the *only* place where fork-specific Python code lives
(besides the two-line extension point in ``searx/webapp.py``).  Keeping
everything in here means that merges from the upstream SearXNG repository
never conflict with fork changes.

Modules
=======

- :py:obj:`searx.custom.cfg` -- fork configuration (``/etc/searxng/custom.toml``)
- :py:obj:`searx.custom.cache_backend` -- KV storage (Valkey, or SQLite as fallback)
- :py:obj:`searx.custom.cache_plugin` -- server-side cache of search results
- :py:obj:`searx.custom.userdb` -- user database (SQLite)
- :py:obj:`searx.custom.oidc_plugin` -- OIDC login, engine-token rights, admin page

Integration
===========

:py:obj:`install` is called from ``searx/webapp.py`` right after the Flask app
object has been created.  It wires the fork into the app:

- the fork's template directory is prepended to the Jinja loader chain, so
  ``searx/custom/templates/<theme>/<name>`` shadows upstream templates of the
  same name (upstream template files are never modified),
- dynamic assets (files mounted at runtime, e.g. ``site-names.js``) are served
  from the ``/custom/assets/`` route.

The plugins themselves are regular SearXNG plugins and are activated by the
instance's ``settings.yml``:

.. code:: yaml

   plugins:
     searx.custom.cache_plugin.SXNGPlugin:
       active: true
     searx.custom.oidc_plugin.SXNGPlugin:
       active: true

"""

from __future__ import annotations

import logging
from pathlib import Path

import flask
import jinja2

from searx.custom import cfg

__all__ = ["install", "TEMPLATES_DIR"]

log: logging.Logger = logging.getLogger("searx.custom")

TEMPLATES_DIR: Path = Path(__file__).parent / "templates"
"""Directory with templates that shadow the upstream templates."""


def install(app: flask.Flask) -> None:
    """Install all fork extensions on the Flask application.

    Called from ``searx/webapp.py`` right after the app has been created.
    Must not raise: a broken fork configuration degrades, it never takes the
    search engine down.
    """

    try:
        cfg.load()
    except Exception:  # pylint: disable=broad-exception-caught
        log.exception("searx.custom: loading the configuration failed -- using defaults")

    _install_template_override(app)
    _install_asset_route(app)

    log.info("searx.custom installed (template override dir: %s)", TEMPLATES_DIR)


def _install_template_override(app: flask.Flask) -> None:
    """Prepend the fork's template directory to the Jinja loader chain.

    A template like ``simple/base.html`` in :py:obj:`TEMPLATES_DIR` shadows the
    upstream file; every other template falls through to the upstream loader
    chain (Flask's own ``DispatchingJinjaLoader`` on the template folder).
    """

    if not TEMPLATES_DIR.is_dir():
        log.warning("searx.custom: template override dir %s does not exist", TEMPLATES_DIR)
        return

    loader = app.jinja_env.loader
    app.jinja_env.loader = jinja2.ChoiceLoader(
        [
            jinja2.FileSystemLoader(str(TEMPLATES_DIR)),
            loader,  # type: ignore[arg-type] # upstream loader (flask's default)
        ]
    )


def _install_asset_route(app: flask.Flask) -> None:
    """Serve runtime-mounted asset files (e.g. ``site-names.js``).

    The static files of the SearXNG image are served by WhiteNoise, which only
    indexes files present at process start -- files mounted into the container
    at runtime (version-managed outside this fork, e.g. the site-names data)
    would never be served.  This route reads them from disk on every request.

    The directory is configured in ``custom.toml`` (``[assets] dir``); if it is
    unset, the route answers 404.
    """

    # pylint: disable=import-outside-toplevel
    from searx.custom import assets

    assets.install(app)
