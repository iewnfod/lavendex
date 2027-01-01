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
- :py:obj:`searx.custom.site_names` -- site-names static files (build) and the
  optional lists a page loads

Integration
===========

:py:obj:`install` is called from ``searx/webapp.py`` right after the Flask app
object has been created.  It wires the fork into the app:

- the fork's template directory is prepended to the Jinja loader chain, so
  ``searx/custom/templates/<theme>/<name>`` shadows upstream templates of the
  same name (upstream template files are never modified),

The site-names data (``site-names.js``) is no longer served through a fork
route: it is a build artifact rendered from the ``why-no-site-names`` git
submodule (``searx/custom/vendor/``, ``dist-all`` branch) into
``searx/static/`` at build time (see :py:obj:`searx.custom.site_names`) and
served by WhiteNoise like any other static file.  :py:obj:`install` registers
the optional list files a page loads on top of it as the Jinja global
``site_names_optional`` (``[site_names]`` in ``custom.toml``).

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

from searx.custom import cfg, site_names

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
    _install_template_fallbacks(app)
    _install_site_names(app)
    _install_info_pages()

    log.info("searx.custom installed (template override dir: %s)", TEMPLATES_DIR)


def _install_site_names(app: flask.Flask) -> None:
    """Register the optional site-names files a page loads.

    ``[site_names]`` in ``custom.toml`` decides which of the built
    ``site-names-<list>.js`` files ``simple/base.html`` loads after
    ``site-names.js`` (see :py:obj:`searx.custom.site_names.enabled_files`).
    The value is fixed per process: a change of the setting needs a restart,
    like the other fork settings.
    """

    settings = cfg.CFG.get("site_names")
    app.jinja_env.globals["site_names_optional"] = site_names.enabled_files(
        settings if isinstance(settings, dict) else {}
    )


def _install_template_fallbacks(app: flask.Flask) -> None:
    """Register Jinja fallbacks for the fork template globals.

    The fork templates (e.g. ``simple/base.html``) use ``oidc_i18n()`` and
    the ``oidc_*`` variables unconditionally.  The real values come from
    ``searx.custom.oidc_plugin`` when it is activated in the instance's
    ``settings.yml``; on instances that do not enable the plugin (e.g. the
    stock settings.yml template created by the container entrypoint) the
    templates would render with undefined names and crash with a 500.
    Register inert fallbacks here: ``oidc_i18n`` translates, the rest are
    off.  The plugin overwrites them when its ``init()`` runs -- it
    re-registers ``oidc_i18n`` on the same globals and its context
    processor injects per-request ``oidc_*`` values, which take precedence
    over Jinja globals.
    """

    # pylint: disable=import-outside-toplevel
    from searx.custom.utils import oidc_i18n

    app.jinja_env.globals["oidc_i18n"] = oidc_i18n
    app.jinja_env.globals["oidc_user"] = None
    app.jinja_env.globals["oidc_login_url"] = None
    app.jinja_env.globals["oidc_logout_url"] = None
    # engine tokens are user-fillable only when the OIDC plugin is NOT active
    # (the plugin's init() flips this to True: token rights from /custom/admin
    # replace the user-filled field, see preferences/tokens.html override)
    app.jinja_env.globals["oidc_tokens_admin_only"] = False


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


def _install_info_pages() -> None:
    """Add the fork's info pages to the online documentation.

    The privacy statement lives in ``searx/infopage/<locale>/privacypolicy.md``
    (new files -- upstream has no files with these names).  Registering the
    page name in the TOC makes it show up in the navigation of the /info
    pages ("about" section) and reachable at ``/info/<locale>/privacypolicy``;
    no upstream file is modified.

    The registration patches the ``InfoPageSet`` constructor instead of
    touching the ``INFO_PAGES`` singleton directly: this function runs from
    ``install()`` at webapp *import* time, while ``INFO_PAGES`` must be built
    later -- its ``locales`` list is computed from ``LOCALE_NAMES``, which is
    only populated by ``locales_initialize()`` inside ``webapp.init()``.
    Building it too early would freeze an empty locale list and make every
    info page 404.
    """

    # pylint: disable=import-outside-toplevel
    from searx import infopage

    page_set_cls = infopage.InfoPageSet
    if not getattr(page_set_cls, "_fork_toc_patched", False):
        original_init = page_set_cls.__init__

        def init_with_fork_pages(self, *args, **kwargs):  # type: ignore[no-untyped-def]
            original_init(self, *args, **kwargs)
            if "privacypolicy" not in self.toc:
                self.toc.append("privacypolicy")

        page_set_cls.__init__ = init_with_fork_pages  # type: ignore[method-assign]
        page_set_cls._fork_toc_patched = True  # type: ignore[attr-defined]  # pylint: disable=protected-access

    # If the singleton was already created before the patch (not the case in
    # the webapp, but be safe), register the page on it directly as well.
    existing = infopage.__dict__.get("INFO_PAGES")
    if existing is not None and "privacypolicy" not in existing.toc:
        existing.toc.append("privacypolicy")

    log.info("searx.custom: info page 'privacypolicy' registered")
