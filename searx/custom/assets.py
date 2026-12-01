# SPDX-License-Identifier: AGPL-3.0-or-later
"""Serve runtime-mounted asset files for the fork (e.g. ``site-names.js``).

SearXNG serves its static files through WhiteNoise, which builds its file
index once at process start.  Files that are mounted into the container later
(or are refreshed by an external sync, like the site-names data built by the
`why-no-site-names`_ project) therefore need their own route.

.. _why-no-site-names: https://github.com/iewnfod/why-no-site-names

The directory is configured in ``custom.toml``:

.. code:: toml

    [assets]
    dir = "/etc/searxng/custom-assets"   # empty -> route answers 404
    max_age_secs = 3600

Files in that directory are then reachable under ``/custom/assets/<name>``.
Only simple file names (no directory traversal) are allowed.

----

"""

from __future__ import annotations

import logging
import mimetypes
from pathlib import Path

import flask

from searx.custom import cfg

__all__ = ["install"]

log: logging.Logger = logging.getLogger("searx.custom.assets")


def install(app: flask.Flask) -> None:
    """Register the ``/custom/assets/<name>`` route on the Flask app."""

    app.add_url_rule("/custom/assets/<path:filename>", "custom_assets", _serve)


def _assets_dir() -> Path | None:
    directory = cfg.CFG.get("assets", {}).get("dir") or ""
    if not directory:
        return None
    return Path(directory)


def _serve(filename: str) -> flask.typing.ResponseReturnValue:
    directory = _assets_dir()
    if directory is None or not directory.is_dir():
        flask.abort(404)

    # resolve and make sure the file is really inside the assets dir
    path = (directory / filename).resolve()
    if directory.resolve() not in path.parents:
        flask.abort(404)
    if not path.is_file():
        flask.abort(404)

    max_age = int(cfg.CFG.get("assets", {}).get("max_age_secs") or 3600)
    response = flask.send_file(path, mimetype=mimetypes.guess_type(path.name)[0] or "application/octet-stream")
    response.headers["Cache-Control"] = f"public, max-age={max_age}"
    return response
