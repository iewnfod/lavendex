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
        "Administration": "管理员设置",
        "Account": "账户",
        "Contact Maintainer": "联系维护者",
        # admin page (custom_admin.html + the flash messages of
        # searx.custom.oidc_plugin.SXNGPlugin._admin)
        "User administration": "用户管理",
        "Grant the \"engine token\" right to users who may use the token-protected search engines "
        "(the tokens themselves stay on the server).": "为允许使用受令牌保护的引擎的用户开启「引擎令牌」权限（令牌本身保存在服务器上）。",
        "Signed in as": "当前登录",
        "User": "用户",
        "Unique key (sub)": "唯一标识 (sub)",
        "First login": "首次登录",
        "Last login": "最近登录",
        "Record": "操作",
        "Delete": "删除",
        "Delete this user record?": "确定删除这条用户记录？",
        "No user has logged in yet.": "还没有用户登录过。",
        "Maintenance": "维护",
        "Clear the search cache": "清除搜索缓存",
        "Deletes the cached search results of all users.": "删除所有用户的已缓存搜索结果。",
        # server-side messages of the admin page
        "This page is reserved for instance administrators.": "此页面仅限实例管理员访问。",
        "Invalid CSRF token, please retry.": "CSRF 令牌无效，请重试。",
        "The search cache is not active.": "搜索缓存未启用。",
        "The search cache has been cleared.": "搜索缓存已清除。",
        "Missing user key.": "缺少用户标识。",
        "You cannot delete your own account here.": "不能在此删除你自己的账户。",
        "The user record has been deleted.": "用户记录已删除。",
        "Unknown user.": "未知用户。",
        "Engine token rights have been updated.": "引擎令牌权限已更新。",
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
    lang = str(locale or "").replace("_", "-").split("-", maxsplit=1)[0]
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
