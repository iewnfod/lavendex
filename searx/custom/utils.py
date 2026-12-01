# SPDX-License-Identifier: AGPL-3.0-or-later
"""Small helpers shared by the ``searx.custom`` fork plugins."""

from __future__ import annotations

__all__ = ["webapp_render"]

import sys
from typing import Any


def webapp_render(template_name: str, **kwargs: Any) -> str:
    """Render a template through the *running* webapp's ``render()``.

    The webapp's ``render()`` injects the common template context
    (preferences, locale, instance name, theme, ...) which the fork's pages
    (admin, privacy) need.

    Importing ``searx.webapp`` by name here would be wrong: when SearXNG is
    started via ``python -m searx.webapp`` the module runs as ``__main__``
    and is *not* in ``sys.modules['searx.webapp']`` -- a plain import would
    re-execute the whole webapp module (Flask app, route registration) a
    second time and crash.  Instead we look up whichever module object is
    already running.
    """

    # uwsgi / tests import it as searx.webapp; `python -m searx.webapp` runs
    # it as __main__
    for name in ("searx.webapp", "__main__"):
        module = sys.modules.get(name)
        render = getattr(module, "render", None)
        if callable(render):
            return render(template_name, **kwargs)  # type: ignore[no-any-return]

    # not reachable in practice; fail loudly instead of rendering a broken page
    raise RuntimeError("searx.webapp's render() is not available in this process")
