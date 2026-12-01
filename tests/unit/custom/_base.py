# SPDX-License-Identifier: AGPL-3.0-or-later
# pylint: disable=missing-module-docstring
"""Shared test environment for the fork's unit tests (searx.custom)."""

import os
import tempfile
from pathlib import Path
from unittest import mock

from searx.custom import cache_backend, cfg, userdb

from tests import SearxTestCase


class CustomTestEnv(SearxTestCase):
    """Isolated config + data dir for each test.

    Every test gets its own temporary data directory (SEARXNG_CUSTOM_DATA_DIR)
    and a fresh ``cfg.CFG``; the singletons of the cache backend and the user
    DB are reset.  No ``custom.toml`` exists, so the defaults apply unless a
    test writes one (into ``self.cfg_dir``) and reloads.
    """

    def setUp(self) -> None:
        super().setUp()
        self.data_dir = tempfile.mkdtemp(prefix="sxng-custom-test-")
        self.cfg_dir = tempfile.mkdtemp(prefix="sxng-custom-cfg-")
        self._env = {
            "SEARXNG_CUSTOM_DATA_DIR": self.data_dir,
            "SEARXNG_CUSTOM_CFG": str(Path(self.cfg_dir) / "custom.toml"),
        }
        self._env_backup = {k: os.environ.get(k) for k in self._env}
        os.environ.update(self._env)
        for key in ("OIDC_ISSUER", "OIDC_CLIENT_ID", "OIDC_CLIENT_SECRET", "OIDC_REDIRECT_URI"):
            os.environ.pop(key, None)
        cfg.load()
        cache_backend.reset_backend()
        userdb.reset_db()

    def tearDown(self) -> None:
        cache_backend.reset_backend()
        userdb.reset_db()
        for key, value in self._env_backup.items():
            if value is None:
                os.environ.pop(key, None)
            else:
                os.environ[key] = value
        super().tearDown()

    def write_cfg(self, content: str) -> None:
        """Write a custom.toml into the test config dir and reload the config."""
        (Path(self.cfg_dir) / "custom.toml").write_text(content, encoding="utf-8")
        cfg.load()

    def env(self, **kwargs) -> mock._patch_dict:  # type: ignore[type-arg]
        return mock.patch.dict(os.environ, kwargs)
