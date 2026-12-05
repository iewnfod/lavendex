# SPDX-License-Identifier: AGPL-3.0-or-later
# pylint: disable=missing-module-docstring,disable=missing-class-docstring,invalid-name
# pylint: disable=protected-access,import-outside-toplevel,reimported,redefined-outer-name

import contextlib
import urllib.parse

import flask
import flask_babel

import searx.plugins
from searx import favicons
from searx.extended_types import sxng_request
from searx.locales import locales_initialize
from searx.preferences import Preferences
from searx.plugins import PluginStorage

from searx.custom import oidc_plugin as op
from searx.custom import userdb

from ._base import CustomTestEnv

locales_initialize()
favicons.init()


def fresh_prefs() -> Preferences:
    return Preferences(['simple'], ['general'], {}, PluginStorage(), None)


class EngineDouble:  # pylint: disable=too-few-public-methods
    """An engine with a token list, as validate_token sees it."""

    def __init__(self, *tokens: str):
        self.tokens = list(tokens)


class TestPureHelpers(CustomTestEnv):

    def test_make_pkce(self):
        verifier, challenge = op.make_pkce()
        import hashlib

        from searx.custom.oidc_plugin import b64url

        self.assertEqual(b64url(hashlib.sha256(verifier.encode()).digest()), challenge)

    def test_as_list(self):
        self.assertEqual(op.as_list(None), [])
        self.assertEqual(op.as_list("a, b;c d"), ['a', 'b', 'c', 'd'])
        self.assertEqual(op.as_list(['x', 'y']), ['x', 'y'])
        self.assertEqual(op.as_list([{'name': 'x'}, {'slug': 'y'}]), ['x', 'y'])

    def test_authorize(self):
        empty = {"allowed_users": [], "allowed_groups": [], "groups_claim": "groups"}
        self.assertTrue(op.authorize({"sub": "s"}, empty))  # everyone may log in
        self.assertTrue(op.authorize({"email": "a@b.c"}, {"allowed_users": ["a@b.c"]}))
        self.assertTrue(op.authorize({"preferred_username": "alice"}, {"allowed_users": ["alice"]}))
        self.assertTrue(op.authorize({"groups": ["search-users"]}, {"allowed_groups": ["search-users"]}))
        self.assertFalse(op.authorize({"sub": "x"}, {"allowed_users": ["y@z"]}))
        self.assertFalse(op.authorize({"groups": ["other"]}, {"allowed_groups": ["search-users"]}))

    def test_is_admin(self):
        no_admins = {"admins": []}
        self.assertFalse(op.is_admin({"sub": "s"}, no_admins))
        self.assertTrue(op.is_admin({"email": "root@x"}, {"admins": ["root@x"]}))
        self.assertTrue(op.is_admin({"sub": "abc"}, {"admins": ["abc"]}))
        self.assertFalse(op.is_admin({"sub": "abc"}, {"admins": ["other"]}))

    def test_safe_next(self):
        self.assertEqual(op.safe_next('/search?q=x'), '/search?q=x')
        self.assertEqual(op.safe_next('//evil.example.com'), '/')
        self.assertEqual(op.safe_next('https://evil.example.com'), '/')
        self.assertEqual(op.safe_next(None), '/')

    def test_jwt_payload(self):
        from searx.custom.oidc_plugin import b64url

        claims = op.jwt_payload("h." + b64url(b'{"sub": "abc"}') + ".s")
        self.assertEqual(claims, {"sub": "abc"})
        self.assertEqual(op.jwt_payload("not-a-jwt"), {})
        self.assertEqual(op.jwt_payload(""), {})


class TestValidateTokenPatch(CustomTestEnv):
    """Engine tokens: user's own cookie tokens OR the OIDC session rights."""

    def setUp(self) -> None:
        super().setUp()
        self.app = flask.Flask(__name__)
        self.app.secret_key = "test"
        plugin = object.__new__(op.SXNGPlugin)  # pylint: disable=no-value-for-parameter
        plugin.init(self.app)  # installs the validate_token patch
        self.db = userdb.get_db()
        self.db.upsert("sub-1", email="u@x.com", name="U")
        op._rights_cache.clear()

    def tearDown(self) -> None:
        # unpatch so other test modules see the original behavior
        from searx.preferences import Preferences

        Preferences.validate_token = op._orig_validate_token
        Preferences.save = op._orig_preferences_save
        Preferences.parse_dict = op._orig_parse_dict
        Preferences.parse_form = op._orig_parse_form
        op._rights_cache.clear()
        super().tearDown()

    def login(self, sub="sub-1", is_admin=False):
        """Set the session user (must be called *inside* the request context
        that also performs the assertions -- Flask sessions do not carry over
        between test_request_context blocks)."""
        flask.session.clear()
        flask.session["oidc_user"] = {"sub": sub, "is_admin": is_admin, "exp": 9999999999}

    def test_cookie_token_still_valid(self):
        prefs = fresh_prefs()
        prefs.tokens.values = ["my-token"]
        with self.app.test_request_context('/'):
            self.assertTrue(prefs.validate_token(EngineDouble("my-token")))

    def test_anonymous_without_token_is_rejected(self):
        prefs = fresh_prefs()
        prefs.tokens.values = []
        with self.app.test_request_context('/'):
            self.assertFalse(prefs.validate_token(EngineDouble("my-token")))

    def test_login_rights_grant_engine_tokens(self):
        prefs = fresh_prefs()
        self.db.set_token_rights("sub-1", True)
        op._rights_cache.clear()
        with self.app.test_request_context('/'):
            self.login()
            self.assertTrue(prefs.validate_token(EngineDouble("my-token")))

    def test_rights_revoked_takes_effect(self):
        prefs = fresh_prefs()
        self.db.set_token_rights("sub-1", True)
        op._rights_cache.clear()
        with self.app.test_request_context('/'):
            self.login()
            self.assertTrue(prefs.validate_token(EngineDouble("my-token")))
            # revoke on the admin page ...
            self.db.set_token_rights("sub-1", False)
            op._rights_cache.clear()  # in-process rights cache
            self.assertFalse(prefs.validate_token(EngineDouble("my-token")))

    def test_engine_without_tokens_always_valid(self):
        prefs = fresh_prefs()
        with self.app.test_request_context('/'):
            self.assertTrue(prefs.validate_token(EngineDouble()))


class TestLogout(CustomTestEnv):
    """RP-initiated logout: the end-session redirect and its return trip."""

    END_SESSION = "https://sso.example.com/api/logout"

    def setUp(self) -> None:
        super().setUp()
        self.app = flask.Flask(__name__)
        self.app.secret_key = "test"
        flask_babel.Babel(self.app)  # _callback/_error use gettext()
        plugin = object.__new__(op.SXNGPlugin)  # pylint: disable=no-value-for-parameter
        plugin.init(self.app)
        # pretend discovery succeeded: /logout only reads the cached document
        op.META["end_session_endpoint"] = self.END_SESSION

    def tearDown(self) -> None:
        op.META.clear()
        from searx.preferences import Preferences

        Preferences.validate_token = op._orig_validate_token
        Preferences.save = op._orig_preferences_save
        Preferences.parse_dict = op._orig_parse_dict
        Preferences.parse_form = op._orig_parse_form
        super().tearDown()

    def _logout_query(self, base_url: str | None = None) -> dict:
        """GET /oauth/logout and return the query of the end-session redirect."""
        with self.app.test_client() as client:
            with client.session_transaction() as sess:
                sess["oidc_user"] = {"sub": "s", "exp": 9999999999}
            resp = client.get("/oauth/logout", base_url=base_url)
            self.assertEqual(resp.status_code, 302)
            loc = urllib.parse.urlsplit(resp.headers["Location"])
            self.assertEqual(f"{loc.scheme}://{loc.netloc}{loc.path}", self.END_SESSION)
            return urllib.parse.parse_qs(loc.query)

    def test_logout_sends_registered_callback_uri(self):
        # the login callback is what Casdoor & friends have registered
        self.write_cfg(
            '[oidc]\n'
            'issuer = "https://sso.example.com"\n'
            'client_id = "cid"\n'
            'client_secret = "sec"\n'
            'redirect_uri = "https://search.example.com/oauth/callback"\n'
        )
        query = self._logout_query()
        self.assertEqual(query["post_logout_redirect_uri"], ["https://search.example.com/oauth/callback"])
        self.assertEqual(query["client_id"], ["cid"])
        self.assertEqual(query["state"], [op.LOGOUT_STATE])

    def test_logout_derives_uri_when_unconfigured(self):
        # no redirect_uri at all: fall back to the request's host (like _login)
        self.write_cfg('[oidc]\nissuer = "https://sso.example.com"\nclient_id = "cid"\nclient_secret = "sec"\n')
        query = self._logout_query(base_url="https://search2.example.com")
        self.assertEqual(query["post_logout_redirect_uri"], ["https://search2.example.com/oauth/callback"])

    def test_logout_explicit_post_logout_uri_wins(self):
        self.write_cfg(
            '[oidc]\n'
            'issuer = "https://sso.example.com"\n'
            'client_id = "cid"\n'
            'client_secret = "sec"\n'
            'redirect_uri = "https://search.example.com/oauth/callback"\n'
            'post_logout_redirect_uri = "https://search.example.com/"\n'
        )
        query = self._logout_query()
        self.assertEqual(query["post_logout_redirect_uri"], ["https://search.example.com/"])

    def test_logout_without_end_session_goes_home(self):
        op.META.clear()
        with self.app.test_client() as client:
            resp = client.get("/oauth/logout")
            self.assertEqual(resp.status_code, 302)
            self.assertEqual(resp.headers["Location"], "/")

    def test_logout_clears_the_session(self):
        self.write_cfg('[oidc]\nclient_id = "cid"\n')
        with self.app.test_client() as client:
            with client.session_transaction() as sess:
                sess["oidc_user"] = {"sub": "s", "exp": 9999999999}
            resp = client.get("/oauth/logout")
            self.assertEqual(resp.status_code, 302)
            # the follow-up request carries no user anymore
            with client.session_transaction() as sess:
                self.assertNotIn("oidc_user", sess)

    def test_callback_recognizes_logout_return_trip(self):
        with self.app.test_client() as client:
            resp = client.get(f"/oauth/callback?state={op.LOGOUT_STATE}")
            self.assertEqual(resp.status_code, 302)
            self.assertEqual(resp.headers["Location"], "/")

    def test_callback_without_marker_state_is_still_an_error(self):
        with self.app.test_client() as client:
            resp = client.get("/oauth/callback?state=something-else")
            self.assertEqual(resp.status_code, 400)


class TestPreferencesSync(CustomTestEnv):

    def setUp(self) -> None:
        super().setUp()
        self.app = flask.Flask(__name__)
        self.app.secret_key = "test"
        plugin = object.__new__(op.SXNGPlugin)  # pylint: disable=no-value-for-parameter
        plugin.init(self.app)  # installs the Preferences.save patch
        self.db = userdb.get_db()
        self.db.upsert("sub-1", email="u@x.com", name="U")

    def tearDown(self) -> None:
        from searx.preferences import Preferences

        Preferences.validate_token = op._orig_validate_token
        Preferences.save = op._orig_preferences_save
        Preferences.parse_dict = op._orig_parse_dict
        Preferences.parse_form = op._orig_parse_form
        super().tearDown()

    def test_save_syncs_to_db_when_logged_in(self):
        prefs = fresh_prefs()
        prefs.parse_dict({"language": "zh-CN", "safesearch": "2"})
        with self.app.test_request_context('/preferences', method='POST'):
            flask.session["oidc_user"] = {"sub": "sub-1", "exp": 9999999999}
            resp = flask.make_response("")
            prefs.save(resp)  # patched

        stored = self.db.load_prefs("sub-1")
        self.assertIsNotNone(stored)

        restored = fresh_prefs()
        restored.parse_encoded_data(stored)
        self.assertEqual(restored.get_value("language"), "zh-CN")
        self.assertEqual(restored.get_value("safesearch"), 2)
        # the browser still gets its cookies (upstream behavior unchanged)
        self.assertIn("Set-Cookie", resp.headers)

    def test_save_does_not_sync_when_anonymous(self):
        prefs = fresh_prefs()
        with self.app.test_request_context('/preferences', method='POST'):
            flask.session.clear()
            prefs.parse_dict({"language": "de"})
            prefs.save(flask.make_response(""))
        self.assertIsNone(self.db.load_prefs("sub-1"))


class TestAccountPrefs(CustomTestEnv):
    """The account record takes the role of the preference cookies.

    Whatever a logged-in user saved last -- on any device -- is what every
    device gets on its next request.  What upstream lets win over the
    cookies keeps winning over the account: the arguments of the search URL
    and a shared preferences link.
    """

    def setUp(self) -> None:
        super().setUp()
        self.app = flask.Flask(__name__)
        self.app.secret_key = "test"
        self.plugin = object.__new__(op.SXNGPlugin)  # pylint: disable=no-value-for-parameter
        self.plugin.init(self.app)  # registers the before_request hook
        self.db = userdb.get_db()
        self.db.upsert("sub-1", email="u@x.com", name="U")

    def tearDown(self) -> None:
        from searx.preferences import Preferences

        Preferences.validate_token = op._orig_validate_token
        Preferences.save = op._orig_preferences_save
        Preferences.parse_dict = op._orig_parse_dict
        Preferences.parse_form = op._orig_parse_form
        super().tearDown()

    @staticmethod
    def new_prefs() -> Preferences:
        # built like in webapp.pre_request: with the real plugin set, so the
        # plugin selection can be checked as well
        return Preferences(['simple'], ['general'], {}, searx.plugins.STORAGE, None)

    def save_on_device(self, **settings: str) -> None:
        """Store ``settings`` in the account -- what "save" on a device does."""
        prefs = self.new_prefs()
        prefs.parse_dict(settings)
        self.db.save_prefs("sub-1", prefs.get_as_url_params())

    @contextlib.contextmanager
    def request(self, path: str = '/', cookies: str | None = None, logged_in: bool = True):
        """One request of a browser: the state webapp.pre_request leaves behind,
        then the account hook; yields the request's preferences."""
        prefs = self.new_prefs()
        headers = {"Cookie": cookies} if cookies else {}
        with self.app.test_request_context(path, headers=headers):
            if logged_in:
                flask.session["oidc_user"] = {"sub": "sub-1", "exp": 9999999999}
            # webapp.pre_request: a shared link replaces everything, else the
            # cookies come first and the (merged) arguments on top of them
            form = dict(flask.request.form.items())
            for key, value in flask.request.args.items():
                form.setdefault(key, value)
            if form.get("preferences"):
                prefs.parse_encoded_data(form["preferences"])
            else:
                prefs.parse_dict(flask.request.cookies)
                prefs.parse_dict(form)
            sxng_request.preferences = prefs
            sxng_request.form = form  # type: ignore  (read-only on flask.Request, like webapp.pre_request)
            self.plugin._apply_account_prefs()  # pylint: disable=protected-access
            yield prefs

    def test_account_wins_over_local_cookies(self):
        # the browser has its own cookies: saved before the login, or simply
        # behind the last save made on another device
        self.save_on_device(language="zh-CN", safesearch="2")
        with self.request(cookies="language=de; safesearch=0") as prefs:
            self.assertEqual(prefs.get_value("language"), "zh-CN")
            self.assertEqual(prefs.get_value("safesearch"), 2)

    def test_follows_the_next_save_of_another_device(self):
        self.save_on_device(language="zh-CN")
        with self.request(cookies="language=de") as prefs:
            self.assertEqual(prefs.get_value("language"), "zh-CN")
        self.save_on_device(language="ja")  # the other device saves again
        with self.request(cookies="language=de") as prefs:
            self.assertEqual(prefs.get_value("language"), "ja")

    def test_url_arguments_win_over_the_account(self):
        self.save_on_device(language="zh-CN")
        with self.request("/search?q=x&language=ja") as prefs:
            self.assertEqual(prefs.get_value("language"), "ja")

    def test_shared_preferences_link_is_kept(self):
        self.save_on_device(language="zh-CN")
        link = self.new_prefs()
        link.parse_dict({"language": "ja"})
        with self.request(f"/?preferences={link.get_as_url_params()}") as prefs:
            self.assertEqual(prefs.get_value("language"), "ja")

    def test_local_cookies_stay_while_the_account_has_nothing_saved(self):
        with self.request(cookies="language=de") as prefs:
            self.assertEqual(prefs.get_value("language"), "de")

    def test_anonymous_requests_are_untouched(self):
        self.save_on_device(language="zh-CN")
        with self.request(cookies="language=de", logged_in=False) as prefs:
            self.assertEqual(prefs.get_value("language"), "de")

    def test_plugins_follow_the_account(self):
        plugin = next(p for p in searx.plugins.STORAGE if p.active)
        self.save_on_device(disabled_plugins=plugin.id)
        with self.request():
            self.assertNotIn(plugin.id, sxng_request.user_plugins)


class TestUserTokenLockdown(CustomTestEnv):
    """While the OIDC plugin is active, engine tokens are admin-only.

    The preferences page hides the "engine tokens" field (template override,
    see searx/custom/templates/simple/preferences/tokens.html) and every
    user-supplied 'tokens' payload -- form, cookie, shared preferences
    link -- is dropped by the parse_dict/parse_form monkey patches.
    """

    def setUp(self) -> None:
        super().setUp()
        self.app = flask.Flask(__name__)
        self.app.secret_key = "test"
        plugin = object.__new__(op.SXNGPlugin)  # pylint: disable=no-value-for-parameter
        plugin.init(self.app)  # installs the parse/validate_token patches
        self.db = userdb.get_db()
        op._rights_cache.clear()

    def tearDown(self) -> None:
        # unpatch so other test modules see the original behavior
        from searx.preferences import Preferences

        Preferences.validate_token = op._orig_validate_token
        Preferences.save = op._orig_preferences_save
        Preferences.parse_dict = op._orig_parse_dict
        Preferences.parse_form = op._orig_parse_form
        op._rights_cache.clear()
        super().tearDown()

    def test_jinja_global_marks_tokens_admin_only(self):
        self.assertIs(self.app.jinja_env.globals["oidc_tokens_admin_only"], True)

    def test_parse_dict_ignores_user_tokens(self):
        # covers cookies and GET/POST form data (webapp.pre_request)
        prefs = fresh_prefs()
        prefs.parse_dict({"tokens": "my-token", "language": "zh-CN"})
        self.assertEqual(prefs.tokens.values, set())
        self.assertEqual(prefs.get_value("language"), "zh-CN")

    def test_parse_form_ignores_user_tokens(self):
        # covers the preferences POST form (webapp preferences route)
        prefs = fresh_prefs()
        prefs.parse_form({"tokens": "my-token"})
        self.assertEqual(prefs.tokens.values, set())

    def test_shared_preferences_link_ignores_user_tokens(self):
        # a link built while tokens were set must not re-apply them
        prefs = fresh_prefs()
        prefs.tokens.values = {"my-token"}
        encoded = prefs.get_as_url_params()

        restored = fresh_prefs()
        restored.parse_encoded_data(encoded)
        self.assertEqual(restored.tokens.values, set())

    def test_server_side_token_mechanism_kept(self):
        # the underlying mechanism stays: code (not user input) may still set
        # tokens -- the patched validate_token falls back to it
        prefs = fresh_prefs()
        prefs.tokens.values = {"my-token"}
        with self.app.test_request_context('/'):
            self.assertTrue(prefs.validate_token(EngineDouble("my-token")))

    def _render_tokens_template(self, admin_only: bool) -> str:
        # pylint: disable=import-outside-toplevel
        import jinja2

        from searx.custom import TEMPLATES_DIR

        env = jinja2.Environment(loader=jinja2.FileSystemLoader(str(TEMPLATES_DIR)), autoescape=True)
        env.globals["_"] = lambda text: text

        class _Tokens:  # pylint: disable=too-few-public-methods
            @staticmethod
            def get_value() -> str:
                return "my-token"

        class _Prefs:  # pylint: disable=too-few-public-methods
            tokens = _Tokens()

        return env.get_template("simple/preferences/tokens.html").render(
            preferences=_Prefs(), oidc_tokens_admin_only=admin_only
        )

    def test_template_renders_nothing_when_admin_only(self):
        html = self._render_tokens_template(True)
        self.assertEqual(html.strip(), "")
        self.assertNotIn("Engine tokens", html)
        self.assertNotIn('name="tokens"', html)

    def test_template_renders_upstream_markup_otherwise(self):
        html = self._render_tokens_template(False)
        self.assertIn("Engine tokens", html)
        self.assertIn("pref_tokens", html)
        self.assertIn('name="tokens"', html)
