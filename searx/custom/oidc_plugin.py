# SPDX-License-Identifier: AGPL-3.0-or-later
"""OIDC login & user system of the fork (plugin ``searx.custom.oidc_plugin``).

Users log in through an OpenID Connect provider (any provider; the endpoints
are discovered from ``<issuer>/.well-known/openid-configuration``).  A
signed-cookie session keeps them logged in.  No passwords exist on this side:
the only identity is the provider's ``sub`` claim, which is the *unique key*
of the user record in :py:obj:`searx.custom.userdb`.

What the user system adds on top of a plain login:

- **engine-token rights**: users with ``token_rights`` may use the
  token-protected engines (braveapi, serper, ...) without knowing the engine
  tokens -- the tokens never leave the server's settings.yml.  This replaces
  handing out the same engine token to every browser: while the plugin is
  active the "engine tokens" field of the preferences page is hidden and
  any user-submitted token (form, cookie, shared preferences link) is
  ignored -- engine tokens are admin-only.  The per-user flag is
  stored in the user DB and flipped on the admin page (``/custom/admin``).

- **preferences in the cloud**: when a logged-in user saves their SearXNG
  preferences, the serialized form is stored in the user DB and applied on
  every request of that user -- the account takes the role of the browser
  cookies, so the last save from any device is what all the devices use.

Routes
======

- ``/oauth/login``    start the OIDC flow (PKCE, S256)
- ``/oauth/callback`` provider redirect target
- ``/oauth/logout``   drop the session (and the provider's, if it offers
  an ``end_session_endpoint``)
- ``/custom/admin``   admin page (users list, token rights, cache purge)

Configuration: ``custom.toml`` sections ``[oidc]``, ``[session]``, ``[authz]``
-- see :py:obj:`searx.custom.cfg` and ``custom.toml.example``.  Environment
variables ``OIDC_ISSUER``, ``OIDC_CLIENT_ID``, ``OIDC_CLIENT_SECRET`` and
``OIDC_REDIRECT_URI`` override the file.

Security note: the ``id_token`` signature is not verified (no crypto library
is bundled).  Identity is taken from the provider's *userinfo* endpoint over
TLS, reached with an access token obtained through the back-channel code
exchange -- both are TLS-verified connections to the IdP.

----

"""

from __future__ import annotations

__all__ = ["SXNGPlugin"]

import base64
import hashlib
import hmac
import json
import logging
import re
import secrets
import time
import urllib.error
import urllib.parse
import urllib.request
from datetime import timedelta
from html import escape as html_escape
from typing import TYPE_CHECKING, Any

import flask
from flask_babel import gettext

from searx.plugins import Plugin, PluginInfo
from searx.preferences import Preferences
from searx.custom import cfg
from searx.custom.utils import oidc_i18n

if TYPE_CHECKING:
    from searx.custom import userdb

PLUGIN_ID = "oidcuser"
HTTP_TIMEOUT = 10
RIGHTS_CACHE_TTL = 60  # seconds; per-process cache of token rights
LOGOUT_STATE = "sxng-loggedout"
"""Marker ``state`` sent to the end-session endpoint and recognized back in
``_callback``: it tells the RP-initiated-logout return trip (no code) apart
from a login response whose session went missing."""

log: logging.Logger = logging.getLogger(f"searx.custom.{PLUGIN_ID}")

# ---------------------------------------------------------------------------
# state (initialized in SXNGPlugin.init)
# ---------------------------------------------------------------------------

META: dict[str, Any] = {}  # OIDC discovery document
_orig_validate_token = Preferences.validate_token
_orig_preferences_save = Preferences.save
_orig_parse_dict = Preferences.parse_dict
_orig_parse_form = Preferences.parse_form
_rights_cache: dict[str, tuple[bool, float]] = {}

# ---------------------------------------------------------------------------
# pure helpers (unit-testable)
# ---------------------------------------------------------------------------


def b64url(raw: bytes) -> str:
    return base64.urlsafe_b64encode(raw).rstrip(b"=").decode()


def make_pkce() -> tuple[str, str]:
    """Return (verifier, challenge) for PKCE with S256."""
    verifier = b64url(secrets.token_bytes(48))
    challenge = b64url(hashlib.sha256(verifier.encode()).digest())
    return verifier, challenge


def as_list(value: Any) -> list[str]:
    """Normalize a claim (list / CSV string / list of objects) to a list of strings."""
    if value is None:
        return []
    if isinstance(value, str):
        return [x for x in re.split(r"[,;\s]+", value) if x]
    out: list[str] = []
    for item in value if isinstance(value, (list, tuple, set)) else [value]:
        if isinstance(item, dict):
            item = item.get("name") or item.get("slug") or item.get("id") or ""
        item = str(item)
        if item:
            out.append(item)
    return out


def _identities(claims: dict[str, Any]) -> set[str]:
    return {str(claims.get(k)) for k in ("sub", "email", "preferred_username")} - {"None", ""}


def authorize(claims: dict[str, Any], authz: dict[str, Any]) -> bool:
    """Decide whether an authenticated user may log in to this instance."""
    users = [str(u) for u in authz.get("allowed_users") or []]
    groups = [str(g) for g in authz.get("allowed_groups") or []]
    if not users and not groups:
        return True
    if users and _identities(claims) & set(users):
        return True
    if groups and set(as_list(claims.get(authz.get("groups_claim", "groups")))) & set(groups):
        return True
    return False


def is_admin(claims: dict[str, Any], authz: dict[str, Any]) -> bool:
    """Decide whether an authenticated user is an instance administrator.

    Admins are declared in ``custom.toml`` ``[authz] admins`` and matched
    against ``sub`` / ``email`` / ``preferred_username``; the list takes
    effect immediately (no DB round-trip).
    """
    admins = [str(a) for a in authz.get("admins") or []]
    if not admins:
        return False
    return bool(_identities(claims) & set(admins))


def safe_next(value: str | None) -> str:
    """Only allow same-site relative redirect targets."""
    if value and value.startswith("/") and not value.startswith("//"):
        return value
    return "/"


def jwt_payload(token: str) -> dict[str, Any]:
    """Decode a JWT payload WITHOUT verifying its signature (fallback only)."""
    try:
        payload = token.split(".")[1]
        return json.loads(base64.urlsafe_b64decode(payload + "=" * (-len(payload) % 4)))
    except (IndexError, ValueError):
        return {}


# ---------------------------------------------------------------------------
# HTTP / discovery
# ---------------------------------------------------------------------------


def _http_json(
    method: str,
    url: str,
    data: dict[str, Any] | None = None,
    headers: dict[str, str] | None = None,
    form: bool = False,
) -> dict[str, Any]:
    """Tiny JSON HTTP client on the standard library (TLS verification on)."""
    hdrs = {"Accept": "application/json", "User-Agent": "lavendex-oidc/1.0"}
    if headers:
        hdrs.update(headers)
    body = None
    if data is not None:
        if form:
            body = urllib.parse.urlencode(data).encode()
            hdrs["Content-Type"] = "application/x-www-form-urlencoded"
        else:
            body = json.dumps(data).encode()
            hdrs["Content-Type"] = "application/json"
    req = urllib.request.Request(url, data=body, headers=hdrs, method=method)
    with urllib.request.urlopen(req, timeout=HTTP_TIMEOUT) as resp:
        raw = resp.read().decode("utf-8")
    try:
        return json.loads(raw)
    except ValueError:
        # a few providers answer the token endpoint form-encoded
        parsed = urllib.parse.parse_qs(raw)
        return {k: v[0] for k, v in parsed.items()}


def _discover() -> dict[str, Any]:
    """Fetch (and cache) the provider's discovery document."""
    global META  # pylint: disable=global-statement
    if META:
        return META
    issuer = cfg.CFG["oidc"]["issuer"]
    if not issuer:
        return {}
    META = _http_json("GET", f"{issuer}/.well-known/openid-configuration")
    for key in ("authorization_endpoint", "token_endpoint"):
        if key not in META:
            log.error("oidc discovery from %s lacks %s", issuer, key)
            META = {}
    return META


def _configured() -> bool:
    oidc = cfg.CFG.get("oidc", {})
    return bool(oidc.get("issuer") and oidc.get("client_id") and oidc.get("client_secret"))


# ---------------------------------------------------------------------------
# session / rights helpers
# ---------------------------------------------------------------------------


def _user_expires_at() -> float:
    return time.time() + float(cfg.CFG.get("session", {}).get("ttl_hours") or 168) * 3600


def _current_user() -> dict[str, Any] | None:
    """The logged-in user from the Flask session, or None (also clears expired sessions)."""
    if not flask.has_request_context():
        return None
    user = flask.session.get("oidc_user")
    if not user:
        return None
    if float(user.get("exp", 0)) < time.time():
        flask.session.clear()
        return None
    return user


def _get_token_rights(sub: str) -> bool:
    """User's engine-token rights (per-process cache with TTL)."""

    cached = _rights_cache.get(sub)
    if cached and cached[1] > time.time():
        return cached[0]

    # pylint: disable=import-outside-toplevel
    from searx.custom import userdb

    try:
        rights = userdb.get_db().get_token_rights(sub)
    except Exception:  # pylint: disable=broad-exception-caught
        log.exception("oidc: reading token rights failed -- denying")
        rights = False
    _rights_cache[sub] = (rights, time.time() + RIGHTS_CACHE_TTL)
    return rights


def _has_token_right() -> bool:
    """Whether the current (logged-in) user holds engine-token rights.

    Queried live from the user DB (with the per-process TTL cache) so that
    changes on the admin page take effect within RIGHTS_CACHE_TTL seconds.
    """
    user = _current_user()
    if not user:
        return False
    return _get_token_rights(str(user["sub"]))


def _csrf_token() -> str:
    """(Session-scoped) CSRF token for the admin forms."""
    token = flask.session.get("oidc_csrf")
    if not token:
        token = secrets.token_urlsafe(24)
        flask.session["oidc_csrf"] = token
    return token


# ---------------------------------------------------------------------------
# monkey patches (validate_token / Preferences.save / preferences parsing)
# ---------------------------------------------------------------------------


def _validate_token(self: Preferences, engine: Any) -> bool:  # type: ignore[no-untyped-def]
    """Engine tokens: the user's own tokens (cookie) OR an authorized OIDC session."""
    try:
        if _orig_validate_token(self, engine):
            return True
    except Exception:  # pylint: disable=broad-exception-caught
        log.exception("oidc: original validate_token failed")
    return _has_token_right()


def _preferences_save(self: Preferences, resp: flask.Response) -> flask.Response:
    """Save preferences to the browser (upstream) and, if logged in, to the user DB."""
    result = _orig_preferences_save(self, resp)
    try:
        user = _current_user()
        if user:
            # pylint: disable=import-outside-toplevel
            from searx.custom import userdb

            userdb.get_db().save_prefs(user["sub"], self.get_as_url_params())
            log.debug("oidc: preferences of sub=%s saved to user DB", user["sub"])
    except Exception:  # pylint: disable=broad-exception-caught
        log.exception("oidc: syncing preferences to the user DB failed")
    return result


def _parse_dict_no_user_tokens(self: Preferences, input_data: dict[str, str]):  # type: ignore[no-untyped-def]
    """parse_dict, but with any user-supplied ``tokens`` key dropped.

    Engine tokens are admin-only while this plugin is active (per-user
    ``token_rights`` from ``/custom/admin`` grant access); a token submitted
    through the preferences form, the cookies or a shared preferences link
    must never reach ``Preferences.tokens``.  ``parse_encoded_data`` (the
    base64 preferences links) routes through ``parse_dict`` and is covered
    by the same patch.
    """
    return _orig_parse_dict(self, {k: v for k, v in input_data.items() if k != "tokens"})


def _parse_form_no_user_tokens(self: Preferences, input_data: dict[str, str]):  # type: ignore[no-untyped-def]
    """parse_form, but with any user-supplied ``tokens`` key dropped.

    The dict is passed as a copy: the upstream method adds missing boolean
    keys in place, which must not leak into the caller's form dict.
    """
    return _orig_parse_form(self, {k: v for k, v in input_data.items() if k != "tokens"})


# ---------------------------------------------------------------------------
# plugin
# ---------------------------------------------------------------------------


class SXNGPlugin(Plugin):
    """OIDC login, engine-token rights, admin page, preference sync."""

    id = PLUGIN_ID

    def __init__(self, plg_cfg) -> None:  # type: ignore[no-untyped-def]
        super().__init__(plg_cfg)
        # preference_section=None: login must not depend on user prefs
        self.info = PluginInfo(
            id=self.id,
            name=gettext("SSO login"),
            description=gettext("Sign in with your OpenID Connect provider to use token-protected engines"),
            preference_section=None,
        )

    # -- lifecycle -----------------------------------------------------------

    def init(self, app: flask.Flask) -> bool:
        cfg.load()
        self._configure_session(app)

        app.add_url_rule("/oauth/login", "oidc_login", self._login)
        app.add_url_rule("/oauth/callback", "oidc_callback", self._callback)
        app.add_url_rule("/oauth/logout", "oidc_logout", self._logout)
        app.add_url_rule("/custom/admin", "custom_admin", self._admin, methods=["GET", "POST"])
        app.before_request(self._apply_account_prefs)
        app.jinja_env.globals["oidc_i18n"] = oidc_i18n
        # engine tokens become admin-only: the preferences form hides the
        # "engine tokens" field (see the preferences/tokens.html override)
        app.jinja_env.globals["oidc_tokens_admin_only"] = True

        @app.context_processor
        def _inject() -> dict[str, Any]:  # pylint: disable=unused-variable
            user = _current_user()
            return {
                "oidc_user": user,
                "oidc_login_url": flask.url_for("oidc_login") if _configured() else None,
                "oidc_logout_url": flask.url_for("oidc_logout") if user else None,
            }

        if Preferences.validate_token is not _validate_token:
            Preferences.validate_token = _validate_token  # type: ignore[method-assign]
        if Preferences.save is not _preferences_save:
            Preferences.save = _preferences_save  # type: ignore[method-assign]
        if Preferences.parse_dict is not _parse_dict_no_user_tokens:
            Preferences.parse_dict = _parse_dict_no_user_tokens  # type: ignore[method-assign]
        if Preferences.parse_form is not _parse_form_no_user_tokens:
            Preferences.parse_form = _parse_form_no_user_tokens  # type: ignore[method-assign]

        if not _configured():
            log.warning("oidc: issuer/client_id/client_secret not set -- login disabled")
        else:
            try:
                _discover()
                log.info("oidc: provider %s ready", cfg.CFG["oidc"]["issuer"])
            except (urllib.error.URLError, OSError, ValueError) as exc:
                # keep the plugin installed: search works, login shows 503 until the IdP is reachable
                log.error("oidc: discovery failed for %s: %s", cfg.CFG["oidc"]["issuer"], exc)
        return True

    @staticmethod
    def _configure_session(app: flask.Flask) -> None:
        session_cfg = cfg.CFG.get("session", {})
        app.config.update(
            SESSION_COOKIE_NAME="searxng_oidc",
            SESSION_COOKIE_HTTPONLY=True,
            SESSION_COOKIE_SAMESITE="Lax",
            SESSION_COOKIE_SECURE=bool(session_cfg.get("cookie_secure", True)),
            PERMANENT_SESSION_LIFETIME=timedelta(hours=float(session_cfg.get("ttl_hours") or 168)),
        )

    # -- OIDC flow -----------------------------------------------------------

    def _login(self) -> Any:
        if not _configured():
            return self._error(gettext("OIDC login is not configured on this instance."), 503)
        meta = _discover()
        if not meta:
            return self._error(gettext("OIDC login is not configured on this instance."), 503)
        verifier, challenge = make_pkce()
        state = secrets.token_urlsafe(24)
        flask.session["oidc_flow"] = {
            "verifier": verifier,
            "state": state,
            "nonce": secrets.token_urlsafe(24),
            "next": safe_next(flask.request.args.get("next")),
        }
        params = {
            "response_type": "code",
            "client_id": cfg.CFG["oidc"]["client_id"],
            "redirect_uri": self._redirect_uri(),
            "scope": " ".join(cfg.CFG["oidc"].get("scopes") or ["openid", "profile", "email"]),
            "state": state,
            "nonce": flask.session["oidc_flow"]["nonce"],
            "code_challenge": challenge,
            "code_challenge_method": "S256",
        }
        return flask.redirect(f"{meta['authorization_endpoint']}?{urllib.parse.urlencode(params)}")

    def _callback(self) -> Any:
        # Return trip of the RP-initiated logout: the provider sends the
        # browser back to the registered redirect URI with our marker state
        # and without an authorization code.
        if not flask.request.args.get("code") and flask.request.args.get("state") == LOGOUT_STATE:
            return flask.redirect("/")
        flow = flask.session.pop("oidc_flow", None)
        state = flask.request.args.get("state", "")
        if not flow or not hmac.compare_digest(state, str(flow.get("state", ""))):
            return self._error(gettext("Login failed: state mismatch (cookies blocked or session expired)."), 400)
        code = flask.request.args.get("code")
        error = flask.request.args.get("error")
        if not code:
            log.warning("oidc: provider returned error=%s", error)
            return self._error(gettext("Login failed: the provider did not return an authorization code."), 502)

        claims = self._exchange(code, flow)
        if not claims.get("sub"):
            return self._error(gettext("Login failed: no identity returned by the provider."), 502)

        if not authorize(claims, cfg.CFG.get("authz", {})):
            log.info("oidc: login denied for sub=%s", claims.get("sub"))
            return flask.redirect("/?oauth=denied")

        # pylint: disable=import-outside-toplevel
        from searx.custom import userdb

        sub = str(claims["sub"])
        try:
            userdb.get_db().upsert(sub, email=str(claims.get("email") or ""), name=str(claims.get("name") or ""))
        except Exception:  # pylint: disable=broad-exception-caught
            log.exception("oidc: writing the user record failed")

        flask.session.clear()
        flask.session.permanent = True
        flask.session["oidc_user"] = {
            "sub": sub,
            "email": claims.get("email", ""),
            "name": claims.get("name") or claims.get("preferred_username") or claims.get("email") or sub,
            "picture": claims.get("picture") or claims.get("avatar_url") or "",
            "is_admin": is_admin(claims, cfg.CFG.get("authz", {})),
            "exp": _user_expires_at(),
        }
        log.info("oidc: login ok sub=%s", sub)
        return flask.redirect(safe_next(str(flow.get("next", "/"))))

    def _logout(self) -> Any:
        flask.session.clear()
        end_session = (META or {}).get("end_session_endpoint")
        if not end_session:
            return flask.redirect("/")
        params = {
            "client_id": str(cfg.CFG["oidc"].get("client_id") or ""),
            "post_logout_redirect_uri": self._post_logout_redirect_uri(),
            "state": LOGOUT_STATE,
        }
        params = {k: v for k, v in params.items() if v}  # keep the redirect working with a partial config
        if not params:
            return flask.redirect(end_session)
        return flask.redirect(f"{end_session}?{urllib.parse.urlencode(params)}")

    def _exchange(self, code: str, flow: dict[str, Any]) -> dict[str, Any]:
        meta = _discover()
        form = {
            "grant_type": "authorization_code",
            "code": code,
            "redirect_uri": self._redirect_uri(),
            "client_id": cfg.CFG["oidc"]["client_id"],
            "code_verifier": flow["verifier"],
        }
        headers: dict[str, str] = {}
        if cfg.CFG["oidc"].get("token_auth") == "post":
            form["client_secret"] = str(cfg.CFG["oidc"].get("client_secret") or "")
        else:
            headers["Authorization"] = (
                "Basic "
                + base64.b64encode(
                    f"{cfg.CFG['oidc']['client_id']}:{cfg.CFG['oidc'].get('client_secret') or ''}".encode()
                ).decode()
            )
        try:
            tok = _http_json("POST", str(meta["token_endpoint"]), data=form, headers=headers, form=True)
        except urllib.error.HTTPError as exc:
            # never log the body: it may echo the client credentials
            log.error("oidc: token endpoint returned HTTP %s", exc.code)
            return {}
        access_token = tok.get("access_token", "")
        userinfo = meta.get("userinfo_endpoint")
        if userinfo and access_token:
            try:
                return _http_json("GET", str(userinfo), headers={"Authorization": f"Bearer {access_token}"})
            except urllib.error.HTTPError as exc:
                log.error("oidc: userinfo endpoint returned HTTP %s", exc.code)
            except urllib.error.URLError as exc:
                log.error("oidc: userinfo failed: %s", exc)
        # fallback: unverified id_token payload (only when there is no userinfo endpoint)
        return jwt_payload(tok.get("id_token", ""))

    def _redirect_uri(self) -> str:
        return str(cfg.CFG["oidc"].get("redirect_uri") or "") or flask.url_for("oidc_callback", _external=True)

    def _post_logout_redirect_uri(self) -> str:
        """Where the provider sends the browser after its logout screen.

        Providers validate ``post_logout_redirect_uri`` against the URIs
        registered for the client -- Casdoor uses the application's redirect
        URI list (the login one) with an exact path match.  The default
        therefore re-uses the *login* callback URI: it is registered by
        necessity, and :py:meth:`_callback` recognizes the return trip via
        the marker ``state`` and sends the user to the home page.  Set
        ``[oidc] post_logout_redirect_uri`` to land elsewhere (that URI has
        to be registered with the provider, too).
        """
        configured = str(cfg.CFG["oidc"].get("post_logout_redirect_uri") or "")
        if configured:
            return configured
        return self._redirect_uri()

    # -- preferences sync ----------------------------------------------------

    def _apply_account_prefs(self) -> None:
        """Apply the account's saved preferences on every request of a logged-in user.

        The account record takes the role of the preference cookies: what was
        saved last -- on any device -- is what every device gets, so the
        devices stay in sync.  Upstream lets the arguments of the URL win
        over the cookies (``/search?q=..&language=``); the same applies to
        the account, therefore they are re-played on top of it.  A shared
        preferences link (``?preferences=``) replaces the cookies as a whole
        and is left alone.

        Runs after webapp's ``pre_request`` (plugin hooks are registered
        later), so the request's preferences were already built from the
        cookies and the arguments -- only the cookie part is replaced.
        """

        try:
            user = _current_user()
            if not user:
                return
            if flask.request.args.get("preferences") or flask.request.form.get("preferences"):
                return  # a shared preferences link is in use

            # pylint: disable=import-outside-toplevel
            from searx.custom import userdb

            stored = userdb.get_db().load_prefs(user["sub"])
            if not stored:
                return  # never saved while logged in: the local cookies stay

            # pylint: disable=import-outside-toplevel
            from searx.extended_types import sxng_request

            prefs = sxng_request.preferences
            prefs.parse_encoded_data(stored)
            prefs.parse_dict(sxng_request.form)

            # re-calculate the plugin set derived from the (now changed) prefs
            # -- this replicates webapp.pre_request's user_plugins block; if
            # upstream changes that logic, this copy needs a refresh (FORK.md
            # upgrade checklist).
            # pylint: disable=import-outside-toplevel
            import searx.plugins

            sxng_request.user_plugins = []
            allowed = prefs.plugins.get_enabled()
            disabled = prefs.plugins.get_disabled()
            for plugin in searx.plugins.STORAGE:
                if (plugin.id not in disabled) or plugin.id in allowed:
                    sxng_request.user_plugins.append(plugin.id)
            log.debug("oidc: account preferences of sub=%s applied", user["sub"])
        except Exception:  # pylint: disable=broad-exception-caught
            log.exception("oidc: applying account preferences failed")

    # -- admin page (searx/custom/templates/simple/custom_admin.html) --------

    def _admin(self) -> Any:
        user = _current_user()
        if not user:
            return flask.redirect(flask.url_for("oidc_login", next="/custom/admin"))
        if not user.get("is_admin"):
            return self._error(oidc_i18n("This page is reserved for instance administrators."), 403)

        # pylint: disable=import-outside-toplevel
        from searx.custom import userdb

        user_db = userdb.get_db()
        message = ""
        error = ""

        if flask.request.method == "POST":
            token = flask.request.form.get("csrf", "")
            if not hmac.compare_digest(token, _csrf_token()):
                return self._error(oidc_i18n("Invalid CSRF token, please retry."), 400)

            action = flask.request.form.get("action", "")
            if action == "clear_cache":
                message, error = self._admin_action_clear_cache(user)
            elif action == "delete_user":
                message, error = self._admin_action_delete_user(user, user_db)
            elif action == "save_rights":
                message, error = self._admin_action_save_rights(user, user_db)

        user_db = userdb.get_db()
        users = user_db.list_users()

        def _fmt(ts_val: Any) -> str:
            if not ts_val:
                return "—"
            return time.strftime("%Y-%m-%d %H:%M", time.localtime(int(ts_val)))

        view_users = [
            {
                "sub": u["sub"],
                "email": u["email"],
                "name": u["name"],
                "first_seen": _fmt(u["first_seen"]),
                "last_login": _fmt(u["last_login"]),
                "token_rights": bool(u["token_rights"]),
            }
            for u in users
        ]
        # pylint: disable=import-outside-toplevel
        from searx.custom.utils import webapp_render

        return webapp_render(
            'custom_admin.html',
            users=view_users,
            me=user,
            message=message,
            error=error,
            csrf_token=_csrf_token(),
        )

    def _admin_action_clear_cache(self, user: dict) -> tuple[str, str]:
        """Handle the "clear_cache" action of the admin page; returns (message, error)."""
        # pylint: disable=import-outside-toplevel
        from searx.custom import cache_backend

        backend = cache_backend.get_backend()
        if backend is None:
            return "", oidc_i18n("The search cache is not active.")
        backend.clear()
        log.info("oidc admin: cache cleared by sub=%s", user["sub"])
        return oidc_i18n("The search cache has been cleared."), ""

    def _admin_action_delete_user(self, user: dict, user_db: "userdb.UserDB") -> tuple[str, str]:
        """Handle the "delete_user" action of the admin page; returns (message, error)."""
        sub = flask.request.form.get("sub", "")
        if not sub:
            return "", oidc_i18n("Missing user key.")
        if sub == user["sub"]:
            return "", oidc_i18n("You cannot delete your own account here.")
        if not user_db.delete_user(sub):
            return "", oidc_i18n("Unknown user.")
        _rights_cache.pop(sub, None)
        log.info("oidc admin: user %s deleted by sub=%s", sub, user["sub"])
        return oidc_i18n("The user record has been deleted."), ""

    def _admin_action_save_rights(self, user: dict, user_db: "userdb.UserDB") -> tuple[str, str]:
        """Handle the "save_rights" action of the admin page; returns (message, error)."""
        # every row carries a "present:<sub>" marker; unchecked
        # checkboxes are absent from the form, so the rights are read
        # from the form with a default of "off"
        for form_key in list(flask.request.form):
            if not form_key.startswith("present:"):
                continue
            sub = form_key[len("present:") :]
            if not sub:
                continue
            enabled = flask.request.form.get(f"rights:{sub}", "") == "on"
            user_db.set_token_rights(sub, enabled)
        # drop cached rights so they take effect immediately
        _rights_cache.clear()
        log.info("oidc admin: token rights updated by sub=%s", user["sub"])
        return oidc_i18n("Engine token rights have been updated."), ""

    # -- error page ----------------------------------------------------------

    def _error(self, message: str, status: int) -> Any:
        title = gettext("Sign-in")
        back = gettext("Back to search")
        html = (
            "<!doctype html><html><head><meta charset='utf-8'><title>" + html_escape(title) + "</title></head>"
            "<body style='font-family:system-ui,sans-serif;max-width:40rem;margin:15% auto;line-height:1.5'>"
            "<h2>" + html_escape(message) + "</h2><p><a href='/'>" + html_escape(back) + "</a></p></body></html>"
        )
        return flask.make_response(html, status)
