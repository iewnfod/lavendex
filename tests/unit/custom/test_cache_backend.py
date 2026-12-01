# SPDX-License-Identifier: AGPL-3.0-or-later
# pylint: disable=missing-module-docstring,disable=missing-class-docstring,invalid-name

import os

from searx.custom import cache_backend

from ._base import CustomTestEnv


class TestCacheBackend(CustomTestEnv):

    def test_auto_selects_sqlite_without_valkey(self):
        # no valkey configured in the test settings -> auto falls back to sqlite
        backend = cache_backend.get_backend()
        self.assertIsInstance(backend, cache_backend.SQLiteBackend)
        self.assertEqual(backend.cache_cfg.db_url, os.path.join(self.data_dir, "cache.db"))
        self.assertEqual(backend.cache_cfg.MAX_VALUE_LEN, 1024 * 1024)

    def test_sqlite_roundtrip(self):
        backend = cache_backend.get_backend()
        blob = b"\x00\x01\x02payload"
        self.assertTrue(backend.set("k1", blob, ttl=60))
        self.assertEqual(backend.get("k1"), blob)

    def test_sqlite_miss_returns_none(self):
        backend = cache_backend.get_backend()
        self.assertIsNone(backend.get("does-not-exist"))

    def test_sqlite_expired_entry_is_a_miss(self):
        backend = cache_backend.get_backend()
        backend.set("k-old", b"gone", ttl=-1)  # already expired
        self.assertIsNone(backend.get("k-old"))

    def test_sqlite_clear(self):
        backend = cache_backend.get_backend()
        backend.set("k1", b"a", ttl=60)
        backend.set("k2", b"b", ttl=60)
        backend.clear()
        self.assertIsNone(backend.get("k1"))
        self.assertIsNone(backend.get("k2"))

    def test_disabled_cache_yields_none(self):
        self.write_cfg("[cache]\nenabled = false")
        # pylint: disable=import-outside-toplevel
        from searx.plugins import PluginCfg
        from searx.custom import cache_plugin

        plugin = cache_plugin.SXNGPlugin(PluginCfg(active=True))
        self.assertIsNone(plugin._backend())  # pylint: disable=protected-access

    def test_valkey_requested_but_unavailable(self):
        self.write_cfg('[cache]\nbackend = "valkey"')
        cache_backend.reset_backend()
        # no valkey URL in the test settings -> valkey backend not usable -> cache disabled
        self.assertIsNone(cache_backend.get_backend())
