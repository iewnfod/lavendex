# FORK.md — Lavendex

**Lavendex** is a **private fork of SearXNG** that is never proposed
upstream.  It is not affiliated with or endorsed by the SearXNG project.
It carries three customizations on top of upstream master:

1. **Custom UI** — theme patches (lavender Google-ish look, site names in
   results, query highlighting, custom logo/favicon), migrated from the old
   `searxng-custom` asset repository.
2. **Kernel-level search cache** — repeated searches are answered from a
   server-side cache without contacting the engines (protects the quota of
   the free API-based engines).  Replaces the old nginx 30-minutes page cache.
3. **OIDC user system** — login via any OpenID Connect SSO; per-user
   "engine token" rights replace handing out the engine token to every
   browser; preferences sync to the user's account.

The **prime directive** of this fork: keep the diff against upstream so
small and so concentrated that `git merge upstream/master` is routine
business, not a rewrite.

---

## 1. Compatibility architecture

All fork code lives in places upstream will never touch:

| What | Where | Upstream conflict risk |
|---|---|---|
| All fork Python code | `searx/custom/` (new package) | **none** (upstream has no such directory) |
| Flask integration | **2 lines** in `searx/webapp.py` (`searx.custom.install(app)`), marked with `# --- iex-custom: ...` | only if upstream rewrites that exact spot; resolution = keep the lines |
| Template override | `searx/custom/templates/simple/base.html`, `preferences/tokens.html` + `custom_admin.html`, injected via a Jinja `ChoiceLoader` | upstream template files stay untouched |
| Static assets | `searx/static/custom.css`, `custom.js`, `themes/simple/img/custom-*.png`, `search-logo.png` (new file names) | none (upstream has no such files) |
| Site-names data | `searx/custom/vendor/why-no-site-names/` (git submodule, `dist-all` branch) → `searx/static/site-names.js` + `searx/static/site-names-<list>.js` (build artifacts, gitignored) | none (upstream has no such paths) |
| Custom engines | `searx/engines/serper.py`, `searx/engines/braveapi_patched.py` (new files) | only if upstream ever adds files with the same names |
| Runtime patches | monkey-patches of `Preferences.validate_token` and `Preferences.save` (installed at runtime by the plugin) | none (no source file is modified) |
| Feature switches | instance `settings.yml` (`plugins:` section, new FQNs `searx.custom.*`) | none (deployment config, not in this repo) |

Runtime hooks deliberately use monkey-patching instead of editing upstream
files — a patched method survives upstream refactors of everything *around*
it, which file edits do not.

### The single extension point in webapp.py

```python
# --- iex-custom: fork extension point (keep these lines on upstream merges) ---
import searx.custom  # pylint: disable=ungrouped-imports

searx.custom.install(app)
# --- end of fork extension point ---
```

`install(app)` (in `searx/custom/__init__.py`) prepends the fork template
directory to the Jinja loader chain and registers the fork's info pages.  The
features themselves are ordinary SearXNG plugins activated by the instance
settings (see §5).

## 2. Modules

```
searx/custom/
├── __init__.py        install(app): template override loader, info pages
├── cfg.py             /etc/searxng/custom.toml + env overrides (never raises)
├── cache_backend.py   KV storage: Valkey (valkeydb) or SQLite (ExpireCache)
├── cache_plugin.py    the search result cache plugin
├── userdb.py          user database (SQLiteAppl): sub, email, token_rights, prefs
├── oidc_plugin.py     OIDC login, token rights, admin page, prefs sync
├── site_names.py      site-names static files: build script + [site_names] switch
├── custom.toml.example
├── vendor/why-no-site-names/   git submodule (dist-all branch): site-names data
└── templates/simple/
    ├── base.html      upstream base.html + 4 fork patches (see file header)
    ├── preferences/tokens.html  upstream markup, hidden while the OIDC plugin is active
    └── custom_admin.html
```

Unit tests: `tests/unit/custom/` (run together with the rest of the suite,
see §4).

## 3. Features in detail

### 3.1 Search result cache (`searx.custom.cache_plugin`)

- Works on the **result container** level: HTML, JSON, CSV and RSS output all
  benefit, and POST searches are cached too (an HTTP-level cache can only do
  GET).
- Cache key = SearXNG version + payload version + query + pageno + time range
  + safe-search + language + engine list + engine_data (paging tokens) + set
  of active plugins.  The engine list is what separates logged-in
  token-users from anonymous users — token-engine results can never leak
  into anonymous cache entries (safer than the old nginx `$cookie_tokens`
  cache key).
- Hits restore the container and skip **all** engine requests
  (`pre_search` returns `False`).  `unresponsive_engines` and timings are
  not cached.
- The version parts of the key invalidate the whole cache on upgrades —
  stale pickled result objects cannot poison a new release.
- Not cached: external bangs (they redirect), searches with a user
  `timeout_limit`, payloads above `max_value_bytes`.
- Backend: `auto` picks Valkey when `valkey.url` is configured and reachable
  (shared across workers), otherwise SQLite (`ExpireCache`, WAL — one file
  per fork, truncating it can't touch other SearXNG DBs).
- Response header `X-SXNG-Cache: HIT|MISS|BYPASS` for debugging.

### 3.2 OIDC user system (`searx.custom.oidc_plugin`)

- `/oauth/login`, `/oauth/callback`, `/oauth/logout` — PKCE (S256), state,
  back-channel code exchange, identity from the provider's userinfo endpoint
  over TLS.  Works with any OIDC provider (endpoints via discovery).
- **RP-initiated logout**: `/oauth/logout` clears the session, then sends the
  browser to the provider's `end_session_endpoint` with `client_id` and
  `post_logout_redirect_uri` — which providers validate against the client's
  *registered* redirect URIs (Casdoor checks the application's redirect URI
  list with an exact path match), so the default is the login callback URI,
  the one URI guaranteed to be registered.  The provider's return trip is
  recognized in `/oauth/callback` (marker `state`, no code) and routed home.
  `[oidc] post_logout_redirect_uri` overrides the landing URI — then register
  that URI with the provider, too.
- The SSO's `sub` claim is the **unique key** of the user record
  (`searx/custom userdb`, SQLite).  No passwords, no user table to manage.
- **Engine tokens**: a logged-in user with `token_rights` (per-user flag in
  the DB) passes `Preferences.validate_token` — they use braveapi/serper
  without ever seeing the engine tokens (those stay in settings.yml on the
  server).  Rights are checked live (60 s in-process cache), so flipping a
  switch on the admin page takes effect quickly.
- **Tokens are admin-only**: while the plugin is active, the "engine tokens"
  field of the preferences page is hidden (the `preferences/tokens.html`
  template override renders nothing) and a `tokens` key in any
  user-supplied preferences payload (form, cookie, shared preferences link)
  is dropped by the `Preferences.parse_dict` / `parse_form` monkey patches —
  a user cannot fill in engine tokens of their own, tokens in old cookies
  stop working immediately.  Without the plugin the upstream behavior
  returns (field visible, user tokens accepted).
- `/custom/admin` (admins only, declared in `[authz] admins`): user list,
  per-user token-rights switches, "clear the search cache" button.  CSRF
  token in the session.
- **Preferences sync**: saving preferences while logged in stores the
  serialized prefs in the user DB (on top of the normal browser cookie);
  every request of a logged-in user applies the account's prefs again, so
  the last save from any device is what all the devices use.  Search URL
  arguments and shared preferences links still win over the account.
- Graceful degradation: without `[oidc]` config the plugin logs a warning,
  search works, no login button is rendered, `/oauth/login` answers 503.

### 3.3 Custom UI

- `base.html` (in the override directory) = upstream's current `base.html`
  + four patches, all listed in the file header.  `custom.css` /
  `custom.js` are plain additional assets; the DOM they rely on is produced
  by the patched `base.html`.
- The site-names files are **build artifacts**: the data comes from the
  [why-no-site-names] project, tracked as a git submodule
  (`searx/custom/vendor/why-no-site-names`, `dist-all` branch -- CI-built
  data including every optional list).  The Docker build (and
  `make site-names.sync` locally) runs `searx/custom/site_names.py`, which
  renders `searx/static/site-names.js` (everything except the optional
  lists, i.e. the `dist` data) and one `searx/static/site-names-<list>.js`
  per optional list; WhiteNoise serves them like any other static file, the
  files are gitignored.  `custom.js` degrades silently (bare domains) when
  they are absent.
- **Optional lists** (`[site_names]` in `custom.toml`): `optional` is the
  master switch, `optional_all = true` loads every built list (the `dist-all`
  data), otherwise only the lists named in `[site_names.optional_lists]`
  (key = file name of the upstream `optional/<name>.txt`) are loaded on top
  of `site-names.js`.  Off by default; the only list today is
  `gray-software` (cracked-software / piracy sites -- check the legal
  situation in your jurisdiction before enabling it).  The setting is read
  once at start, like the other fork settings: restart after changing it.
- **Updating the data**: `git submodule update --remote
  searx/custom/vendor/why-no-site-names`, commit the new submodule pointer,
  bump the `?v=` on the `<script>` tags in the override `base.html`, rebuild.
  The build refuses data of the `dist` branch (no optional lists in it): the
  submodule has to stay on `dist-all`.  The data is CC BY 4.0 (attribution
  kept in NOTICE.md).

[why-no-site-names]: https://github.com/iewnfod/why-no-site-names

## 4. Upgrading from upstream

```bash
git remote add upstream https://github.com/searxng/searxng   # once
git fetch upstream
git merge upstream/master
```

Expected conflicts — there are only two places that can conflict at all:

1. `searx/webapp.py` around the `# --- iex-custom` block → resolution is
   always "keep our three lines", re-inserted wherever `app` is created.
2. `searx/engines/serper.py` / `braveapi_patched.py` — only if upstream
   introduces files with identical names.  If upstream ships its own serper
   engine, consider dropping ours and switching the instance settings.

After the merge:

```bash
# 1. run the tests (102 fork tests + the whole upstream suite)
uv venv .venv && uv pip install -r requirements.txt -r requirements-dev.txt
.venv/bin/python -m nose2 -s tests/unit
```

2. Walk through the **upgrade checklist** (the few places that replicate
   upstream internals instead of patching files):

   - [ ] **base.html re-patch**: `diff searx/templates/simple/base.html
         searx/custom/templates/simple/base.html` — if upstream changed its
         base.html, port the changes into the override copy (the four fork
         patches are listed at the top of the file).
   - [ ] **tokens.html re-copy**: `diff
         searx/templates/simple/preferences/tokens.html
         searx/custom/templates/simple/preferences/tokens.html` — the fork
         copy wraps upstream's fieldset in `{% if not oidc_tokens_admin_only
         %}`; port upstream markup changes into the wrapped branch.
   - [ ] **user_plugins copy**: `searx/custom/oidc_plugin.py`
         (`_apply_account_prefs`) re-implements the small `user_plugins` block
         from `webapp.pre_request`; diff that block and keep the copy in sync.
   - [ ] **engine interfaces**: compare `searx/engines/serper.py` with a
         comparable upstream engine (e.g. `braveapi.py`) and
         `braveapi_patched.py` with `searx/engines/braveapi.py` when upstream
         reworks engine request/response signatures.  The unit tests will
         usually catch breakage here.
   - [ ] **ResultContainer layout**: if upstream renames fields used in
         `searx.custom.cache_plugin.snapshot_container` / `restore_container`
         (or `AnswerSet`), the fork tests fail — fix the snapshot, bump
         `PAYLOAD_VERSION` to invalidate old cache entries.
   - [ ] **custom.css selectors**: if upstream changed the DOM that
         `custom.css` targets, adjust the selectors (same as the old
         UPGRADE.md workflow).

3. Build & deploy (see §5).  Because the cache key contains the SearXNG
   version, a new deployment starts with a cold cache automatically.

## 5. Deployment

**This fork must run from its own image** (it modifies the application
itself) — the previous setup of mounting files into the stock image no
longer applies:

```bash
docker build -f container/Dockerfile -t <your-registry>/lavendex:latest .
# or: point Dokploy at this repository and build from container/Dockerfile
```

Instance configuration (all of it stays **outside** this public repo —
secrets live on the server):

- `/etc/searxng/settings.yml` — as before (engines, weights, API keys,
  engine tokens, `use_default_settings`, ...).  Set
  `general.instance_name: "Lavendex"` — it drives the browser title and the
  OpenSearch name.  Add the fork plugins to the `plugins:` section
  (remember: this section *replaces* the defaults, so list the stock plugins
  you want as well):

  ```yaml
  plugins:
    # ... stock plugins ...
    searx.custom.cache_plugin.SXNGPlugin:
      active: true
    searx.custom.oidc_plugin.SXNGPlugin:
      active: true
  ```

  The `engine:` fields `serper` and `braveapi_patched` resolve to the fork's
  engine modules; keep `tokens: [...]` on them — anonymous users stay locked
  out, logged-in users with rights get in via the OIDC plugin.

- `/etc/searxng/custom.toml` — fork configuration, template:
  `searx/custom/custom.toml.example`.  For secrets prefer the environment
  variables (`OIDC_ISSUER`, `OIDC_CLIENT_ID`, `OIDC_CLIENT_SECRET`,
  `OIDC_REDIRECT_URI`, `SEARXNG_CUSTOM_DATA_DIR`).
- Optional site-names lists -- `[site_names]` in `custom.toml`, off by
  default (see §3.3):
  ```toml
  [site_names]
  optional = true        # master switch
  optional_all = true    # every list; or per list: [site_names.optional_lists] gray-software = true
  ```

- **Volumes to mount** (persistence):

  | Mount | Content |
  |---|---|
  | `/var/cache/searxng/` (the `core-data` volume in `container/docker-compose.yml`) | `custom-data/users.db` (accounts + rights + prefs), `custom-data/cache.db` (SQLite cache backend); relocate with `[general] data_dir` or `SEARXNG_CUSTOM_DATA_DIR` |

  The default data dir is `/var/cache/searxng/custom-data` when that folder
  exists (container), `<temp dir>/searxng-custom-data` otherwise -- never the
  configuration folder.  **Instances deployed before this change** keep their
  data in `core-config/custom-data/`; move it once:

  ```sh
  docker compose stop core
  docker compose cp ./core-config/custom-data core:/var/cache/searxng/custom-data
  docker compose start core
  ```

- **Valkey**: with `valkey:` configured in settings.yml the cache (and the
  limiter) use it automatically (`[cache] backend = "auto"`); without Valkey
  the cache silently uses SQLite.

- **Remove the nginx cache layer**: the old `proxy_cache` block for
  `/search` is superseded by the kernel cache — drop it (keep a plain
  reverse proxy if you use nginx for TLS).  Verify with
  `curl -sD- 'http://.../search?q=foo&format=json' | grep -i x-sxng-cache`
  (first request `MISS`, second `HIT`).

- Engine notes for this instance: `serper` (Google SERP via serper.dev) and
  `braveapi_patched` (= stock braveapi + locale passthrough for
  `search_lang`/`country`) — `brave` (HTML scraping) stays as anonymous
  fallback engine.

### License compliance (AGPL-3.0)

- **Deploy only what is pushed.**  AGPL §13: anyone interacting with the
  instance over the network may request the corresponding source.  The
  fork repository is public, so the obligation is satisfied as long as
  the deployed image is built from a commit that exists in the public
  repository — make "push before deploy / deploy from git" part of the
  release routine.
- The footer's "Source code" link (from `GIT_URL` of the checkout) points
  at the fork repository and is kept on purpose — do not remove it.
- The only upstream file modified is `searx/webapp.py`; the extension
  point block carries the modification notice (AGPL §5a).  All new files
  are AGPL-3.0-or-later like the rest of the repository.
- The fork's data practices (user records, prefs sync, cache) are
  documented for users in the instance's privacy statement: it is shipped
  as a regular info page (`searx/infopage/{en,zh_Hans_CN}/privacypolicy.md`,
  registered into the /info navigation by `searx.custom.install`), shown
  in the footer as "隐私政策" and reachable at
  `/info/<locale>/privacypolicy`.  No `general.privacypolicy_url` setting
  is needed.

## 6. Development

```bash
uv venv .venv
uv pip install -r requirements.txt -r requirements-dev.txt
.venv/bin/python -m nose2 -s tests/unit          # whole suite (incl. fork tests)
.venv/bin/python -m nose2 -s tests/unit/custom   # fork tests only
SEARXNG_SETTINGS_PATH=... .venv/bin/python -m searx.webapp   # local instance
```

Outside a container there is no `/var/cache/searxng`: the local instance keeps
its fork data (`users.db`, `cache.db`) in `<temp dir>/searxng-custom-data`
(or wherever `SEARXNG_CUSTOM_DATA_DIR` / `[general] data_dir` points).

Smoke test the cache: search twice and watch the `X-SXNG-Cache` header.
