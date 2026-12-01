# SPDX-License-Identifier: AGPL-3.0-or-later
"""Small helpers shared by the ``searx.custom`` fork plugins."""

from __future__ import annotations

__all__ = ["oidc_i18n", "webapp_render"]

import sys
from typing import Any


_I18N: dict[str, dict[str, str]] = {
    # UI strings of the fork that have no upstream translations: upstream
    # SearXNG has no login system, so msgids like "Login"/"Logout" do not
    # exist in its catalogs.  Instead of patching the generated .po files
    # (upstream files -> merge conflicts), the fork carries this tiny table.
    # Unknown languages fall back to the English original.
    "zh": {
        "Login": "登录",
        "Logout": "退出登录",
        "Preferences": "首选项",
        "Administration": "管理",
        "Account": "账户",
    },
}


def oidc_i18n(text: str) -> str:
    """Translate a fork UI string according to the current request locale."""

    locale = None
    try:
        # pylint: disable=import-outside-toplevel
        from flask_babel import get_locale

        locale = get_locale()
    except Exception:  # pylint: disable=broad-exception-caught
        pass
    lang = str(locale or "").replace("_", "-").split("-")[0]
    return _I18N.get(lang, {}).get(text, text)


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
