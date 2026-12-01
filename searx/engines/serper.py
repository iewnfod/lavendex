# SPDX-License-Identifier: AGPL-3.0-or-later
"""Engine to search using the Serper.dev API (Google SERP results).

.. _Serper API: https://serper.dev

Configuration
=============

The engine has the following mandatory setting:

- :py:obj:`api_key`

.. code:: yaml

  - name: serper
    engine: serper
    api_key: 'YOUR-API-KEY'  # required
    tokens: ['your-engine-token']
"""

import typing as t
from json import dumps

from searx.exceptions import SearxEngineAPIException
from searx.result_types import EngineResults, MainResult

if t.TYPE_CHECKING:
    from searx.extended_types import SXNG_Response
    from searx.search.processors import OnlineParams

about = {
    "website": "https://serper.dev/",
    "wikidata_id": None,
    "official_api_documentation": "https://serper.dev/playground",
    "use_official_api": True,
    "require_api_key": True,
    "results": "JSON",
}

api_key: str = ""
"""API key for the Serper.dev API (required)."""

categories = ["general", "web"]
paging = True
time_range_support = True
shortcut = "ser"

results_per_page: int = 10
"""Maximum number of results per page (default 10)."""

base_url = "https://google.serper.dev/search"

time_range_map = {"day": "qdr:d", "week": "qdr:w", "month": "qdr:m", "year": "qdr:y"}


def setup(_: dict[str, t.Any]) -> bool | None:
    """Initialize the engine."""
    if not api_key:
        raise SearxEngineAPIException("No API key provided")


def request(query: str, params: "OnlineParams") -> None:
    """Create the API request."""
    body: dict[str, t.Any] = {
        "q": query,
        "num": results_per_page,
        "page": params["pageno"],
    }

    if params["time_range"]:
        body["tbs"] = time_range_map.get(params["time_range"])

    # pass the request locale so the API returns matching results
    loc = params.get("searxng_locale", "all")
    if loc and loc != "all":
        parts = loc.split("-")
        body["hl"] = parts[0].lower() + (("-" + parts[-1].lower()) if len(parts) > 1 else "")
        if len(parts) > 1 and len(parts[-1]) == 2:
            body["gl"] = parts[-1].lower()

    params["url"] = base_url
    params["method"] = "POST"
    params["headers"]["X-API-KEY"] = api_key
    params["headers"]["Content-Type"] = "application/json"
    params["data"] = dumps(body)


def response(resp: "SXNG_Response") -> EngineResults:
    """Process the API response and return results."""
    data = resp.json()

    res = EngineResults()
    for item in data.get("organic", []):
        res.add(
            MainResult(
                template="default.html",
                title=item.get("title", ""),
                content=item.get("snippet", ""),
                url=item.get("link", ""),
            )
        )

    return res
