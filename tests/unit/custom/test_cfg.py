# SPDX-License-Identifier: AGPL-3.0-or-later
# pylint: disable=missing-module-docstring,disable=missing-class-docstring,invalid-name

import tempfile
from pathlib import Path
from unittest import mock

from searx.custom import cfg

from ._base import CustomTestEnv


class TestCfg(CustomTestEnv):

    def test_defaults_without_file(self):
        self.assertFalse(Path(self.cfg_dir, "custom.toml").exists())
        c = cfg.load()
        self.assertTrue(c["cache"]["enabled"])
        self.assertEqual(c["cache"]["backend"], "auto")
        self.assertEqual(c["cache"]["ttl_secs"], 1800)
        self.assertEqual(c["cache"]["empty_ttl_secs"], 60)
        self.assertEqual(c["session"]["ttl_hours"], 168)
        self.assertEqual(c["oidc"]["issuer"], "")
        self.assertEqual(c["authz"]["admins"], [])

    def test_toml_overrides_defaults(self):
        self.write_cfg("""
            [cache]
            ttl_secs = 900
            enabled = false

            [oidc]
            issuer = "https://sso.example.com/"
            """)
        c = cfg.CFG
        self.assertFalse(c["cache"]["enabled"])
        self.assertEqual(c["cache"]["ttl_secs"], 900)
        # defaults of untouched keys survive
        self.assertEqual(c["cache"]["empty_ttl_secs"], 60)
        # issuer gets its trailing slash stripped
        self.assertEqual(c["oidc"]["issuer"], "https://sso.example.com")

    def test_env_overrides_toml(self):
        self.write_cfg('[oidc]\nissuer = "https://from-file.example.com"')
        with self.env(OIDC_ISSUER="https://from-env.example.com/", OIDC_CLIENT_ID="env-id"):
            cfg.load()
        self.assertEqual(cfg.CFG["oidc"]["issuer"], "https://from-env.example.com")
        self.assertEqual(cfg.CFG["oidc"]["client_id"], "env-id")

    def test_broken_toml_uses_defaults(self):
        # a broken config must never take the search engine down
        self.write_cfg("this is [ not ( valid toml")
        c = cfg.load()
        self.assertTrue(c["cache"]["enabled"])

    def test_data_dir_from_env(self):
        self.assertEqual(cfg.data_dir(), Path(self.data_dir))

    def test_data_dir_from_cfg(self):
        other = tempfile.mkdtemp(prefix="sxng-custom-other-")
        self.write_cfg(f'[general]\ndata_dir = "{other}"')
        self.assertEqual(cfg.data_dir(), Path(other))

    def test_data_dir_default_is_the_data_volume(self):
        # in the container /var/cache/searxng exists (the core-data volume)
        with self.env(SEARXNG_CUSTOM_DATA_DIR=""):
            with mock.patch.object(type(cfg.CONTAINER_DATA_PATH), "is_dir", return_value=True):
                self.assertEqual(cfg.data_dir(), Path("/var/cache/searxng/custom-data"))

    def test_data_dir_default_outside_container(self):
        # no /var/cache/searxng: the temp dir, never the config folder (/etc/searxng)
        with self.env(SEARXNG_CUSTOM_DATA_DIR=""):
            with mock.patch.object(type(cfg.CONTAINER_DATA_PATH), "is_dir", return_value=False):
                default = cfg.data_dir()
            self.assertEqual(default, Path(tempfile.gettempdir()) / "searxng-custom-data")
            self.assertFalse(default.is_relative_to(Path(self.cfg_dir)))

    def test_site_names_lists_merge_into_the_defaults(self):
        self.write_cfg("""
            [site_names]
            optional = true

            [site_names.optional_lists]
            gray-software = true
            """)
        self.assertEqual(
            cfg.CFG["site_names"],
            {"optional": True, "optional_all": False, "optional_lists": {"gray-software": True}},
        )
