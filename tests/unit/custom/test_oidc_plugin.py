# SPDX-License-Identifier: AGPL-3.0-or-later
# pylint: disable=missing-module-docstring,disable=missing-class-docstring,invalid-name

import flask

from searx import favicons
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
