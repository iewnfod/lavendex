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
