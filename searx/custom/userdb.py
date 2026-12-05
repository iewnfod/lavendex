# SPDX-License-Identifier: AGPL-3.0-or-later
"""User database of the fork's OIDC user system.

A single SQLite table records every user that ever logged in via the SSO
(OpenID Connect) provider, keyed by the provider's ``sub`` (subject) claim --
the stable *unique key* the SSO assigns to the user:

- identity fields (email, display name) -- informational
- ``token_rights``: whether this user may use the token-protected engines
  (braveapi, serper, ...) without knowing the engine tokens; flipped on the
  admin page (:py:obj:`searx.custom.oidc_plugin`)
- ``prefs``: the user's serialized SearXNG preferences (updated on every
  "save preferences" of a logged-in user and applied on every request of
  that user -- this is what keeps the devices in sync)

Who is an *administrator* is not stored in the DB: it is decided dynamically
from the ``[authz] admins`` list in ``custom.toml`` so that changing the list
takes effect immediately.

The DB is based on upstream's :py:obj:`searx.sqlitedb.SQLiteAppl` (WAL journal
mode, one connection per thread) -- the same pattern the limiter and the
favicon cache use.

Location: ``custom.toml`` ``[userdb] path``, default
``<data_dir>/users.db`` (mount a volume there in production).

----

"""

from __future__ import annotations

__all__ = ["UserDB", "get_db"]

import logging
import sqlite3
import time
from typing import Any
from pathlib import Path

from searx.sqlitedb import SQLiteAppl
from searx.custom import cfg

log: logging.Logger = logging.getLogger("searx.custom.userdb")

USER_COLUMNS = (
    "sub",
    "email",
    "name",
    "first_seen",
    "last_login",
    "token_rights",
    "prefs",
)


class UserDB(SQLiteAppl):
    """User table of the fork's login system (see module docstring)."""

    DB_SCHEMA: int = 1

    DDL_CREATE_TABLES: dict[str, str] = {
        "users": """
        CREATE TABLE IF NOT EXISTS users (
            sub          TEXT PRIMARY KEY,
            email        TEXT NOT NULL DEFAULT '',
            name         TEXT NOT NULL DEFAULT '',
            first_seen   INTEGER NOT NULL DEFAULT (strftime('%s', 'now')),
            last_login   INTEGER NOT NULL DEFAULT (strftime('%s', 'now')),
            token_rights INTEGER NOT NULL DEFAULT 0,
            prefs        TEXT
        )
        """,
    }

    # -- helpers -------------------------------------------------------------

    @staticmethod
    def _row_to_user(row: sqlite3.Row | tuple | None) -> dict[str, Any] | None:
        if row is None:
            return None
        return dict(zip(USER_COLUMNS, tuple(row), strict=True))

    # -- read ----------------------------------------------------------------

    def get_user(self, sub: str) -> dict[str, Any] | None:
        """Return the user record of ``sub`` or ``None`` if unknown."""

        row = self.DB.execute(
            "SELECT sub, email, name, first_seen, last_login, token_rights, prefs FROM users WHERE sub = ?", (sub,)
        ).fetchone()
        return self._row_to_user(row)

    def list_users(self) -> list[dict[str, Any]]:
        """All known users, most recently logged in first (for the admin page)."""

        rows = self.DB.execute(
            "SELECT sub, email, name, first_seen, last_login, token_rights, prefs FROM users ORDER BY last_login DESC"
        ).fetchall()
        return [self._row_to_user(row) for row in rows]  # type: ignore[misc]

    def get_token_rights(self, sub: str) -> bool:
        """Whether ``sub`` may use the token-protected engines."""

        row = self.DB.execute("SELECT token_rights FROM users WHERE sub = ?", (sub,)).fetchone()
        return bool(row and row[0])

    def load_prefs(self, sub: str) -> str | None:
        """The serialized preferences of ``sub`` (or ``None``)."""

        row = self.DB.execute("SELECT prefs FROM users WHERE sub = ?", (sub,)).fetchone()
        if row is None or row[0] is None or not row[0]:
            return None
        return str(row[0])

    # -- write ---------------------------------------------------------------

    def upsert(self, sub: str, email: str = "", name: str = "") -> dict[str, Any]:
        """Insert the user if unknown, update identity fields and last_login.

        Returns the (fresh) user record -- this is what the login callback
        calls for every successful login.
        """

        now = int(time.time())
        with self.DB as conn:
            conn.execute(
                """
                INSERT INTO users (sub, email, name, last_login)
                VALUES (?, ?, ?, ?)
                ON CONFLICT (sub) DO UPDATE SET
                    email = excluded.email,
                    name = excluded.name,
                    last_login = excluded.last_login
                """,
                (sub, email, name, now),
            )
        user = self.get_user(sub)
        assert user is not None  # just inserted
        return user

    def set_token_rights(self, sub: str, allowed: bool) -> bool:
        """Set whether ``sub`` may use the token-protected engines."""

        with self.DB as conn:
            cur = conn.execute("UPDATE users SET token_rights = ? WHERE sub = ?", (1 if allowed else 0, sub))
        return bool(cur.rowcount)

    def delete_user(self, sub: str) -> bool:
        """Remove the whole user record of ``sub`` (admin page / GDPR-style
        erasure request).  Returns whether a row was deleted."""

        with self.DB as conn:
            cur = conn.execute("DELETE FROM users WHERE sub = ?", (sub,))
        return bool(cur.rowcount)

    def save_prefs(self, sub: str, prefs: str) -> None:
        """Store the serialized preferences of ``sub``."""

        with self.DB as conn:
            conn.execute(
                "INSERT INTO users (sub, prefs) VALUES (?, ?) ON CONFLICT (sub) DO UPDATE SET prefs = excluded.prefs",
                (sub, prefs),
            )


# ---------------------------------------------------------------------------
# process-wide instance
# ---------------------------------------------------------------------------

_DB: UserDB | None = None


def get_db() -> UserDB:
    """Return the process-wide :py:obj:`UserDB` instance (lazy singleton)."""

    global _DB  # pylint: disable=global-statement
    if _DB is None:
        db_path = str(cfg.CFG.get("userdb", {}).get("path") or (cfg.data_dir() / "users.db"))
        Path(db_path).parent.mkdir(parents=True, exist_ok=True)
        _DB = UserDB(db_path)
        log.info("searx.custom userdb: %s", db_path)
    return _DB


def reset_db() -> None:
    """Drop the singleton (used by tests)."""

    global _DB  # pylint: disable=global-statement
    _DB = None
