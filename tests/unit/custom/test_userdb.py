# SPDX-License-Identifier: AGPL-3.0-or-later
# pylint: disable=missing-module-docstring,disable=missing-class-docstring,invalid-name

import time

from searx.custom import userdb

from ._base import CustomTestEnv


class TestUserDB(CustomTestEnv):

    def setUp(self) -> None:
        super().setUp()
        self.db = userdb.get_db()
        self.assertTrue(self.db.db_url.startswith(self.data_dir))

    def test_upsert_creates_user(self):
        user = self.db.upsert("sub-1", email="a@b.c", name="A")
        self.assertEqual(user["sub"], "sub-1")
        self.assertEqual(user["email"], "a@b.c")
        self.assertFalse(user["token_rights"])
        self.assertIsNone(user["prefs"])

    def test_upsert_updates_identity_and_touches_login(self):
        self.db.upsert("sub-1", email="a@b.c", name="A")
        first = self.db.get_user("sub-1")
        time.sleep(1.1)
        self.db.upsert("sub-1", email="new@b.c", name="New")
        second = self.db.get_user("sub-1")
        self.assertEqual(second["email"], "new@b.c")
        self.assertGreaterEqual(second["last_login"], first["first_seen"] + 1)

    def test_token_rights(self):
        self.db.upsert("sub-1")
        self.assertFalse(self.db.get_token_rights("sub-1"))
        self.assertTrue(self.db.set_token_rights("sub-1", True))
        self.assertTrue(self.db.get_token_rights("sub-1"))
        self.assertTrue(self.db.set_token_rights("sub-1", False))
        self.assertFalse(self.db.get_token_rights("sub-1"))
        # unknown users have no rights, setting them fails silently
        self.assertFalse(self.db.get_token_rights("unknown"))
        self.assertFalse(self.db.set_token_rights("unknown", True))

    def test_delete_user(self):
        self.db.upsert("sub-1", email="a@b.c")
        self.db.save_prefs("sub-1", "prefs")
        self.assertTrue(self.db.delete_user("sub-1"))
        self.assertIsNone(self.db.get_user("sub-1"))
        self.assertFalse(self.db.get_token_rights("sub-1"))
        self.assertIsNone(self.db.load_prefs("sub-1"))
        # deleting an unknown user returns False, does not raise
        self.assertFalse(self.db.delete_user("sub-1"))

    def test_prefs_roundtrip(self):
        self.assertIsNone(self.db.load_prefs("sub-1"))
        self.db.save_prefs("sub-1", "encoded-prefs-1")
        self.assertEqual(self.db.load_prefs("sub-1"), "encoded-prefs-1")
        # overwrite
        self.db.save_prefs("sub-1", "encoded-prefs-2")
        self.assertEqual(self.db.load_prefs("sub-1"), "encoded-prefs-2")

    def test_save_prefs_creates_missing_user(self):
        # the login callback might fail before the record exists; save_prefs
        # must not lose the preferences because of that
        self.db.save_prefs("late-user", "prefs")
        self.assertEqual(self.db.load_prefs("late-user"), "prefs")
        self.assertIsNotNone(self.db.get_user("late-user"))

    def test_list_users_order(self):
        self.db.upsert("sub-1", email="a@b.c")
        time.sleep(1.1)
        self.db.upsert("sub-2", email="b@b.c")
        users = self.db.list_users()
        self.assertEqual([u["sub"] for u in users], ["sub-2", "sub-1"])  # last login first
