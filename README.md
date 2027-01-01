# Lavendex

Lavendex is a fork of [SearXNG](https://github.com/searxng/searxng) with a custom theme and some additional features.
The changes in this fork will not be committed to upstream, and there is no relation between the official SearXNG project and this fork.

## Fork Changes

### Customized Theme
| Light | Dark |
| ----- | ---- |
| ![lavendex light](./docs/assets/lavendex/front_light.png) | ![lavendex dark](./docs/assets/lavendex/front_dark.png) |

### Search Result Cache

This fork caches search results, with a default TTL of 30 minutes, to prevent requesting too much from upstream search engines (especially those with rate limits or quota restrictions).

### OIDC User System

This fork allows you to use an OpenID Connect SSO as an external user system.
In this way, users do not need to copy their settings across devices, and the instance maintainer does not need to distribute an `engine token` to allow others to use engines protected by it.

### Website Name

This fork uses [why-no-site-names](https://github.com/iewnfod/why-no-site-names) to get human readable site names instead of raw URLs.
The optional lists of that data (currently the "gray-software" list) are off by default; switch them on in `custom.toml` with `[site_names] optional = true` (see [FORK.md](./FORK.md)).

## Deploy

You may build the Docker container by yourself and set your instance settings. Here is an example config:

* `settings.yml`
    ```yaml
    use_default_settings: true

    general:
        instance_name: "Lavendex"

    server:
        secret_key: "secret-change-in-production"
        bind_address: "127.0.0.1"
        port: 8888

    plugins:
        # NOTE: this section REPLACES the default plugins -- list the
        # stock plugins you want as well (e.g. autocomplete, ...)
        searx.custom.cache_plugin.SXNGPlugin:
            active: true
        searx.custom.oidc_plugin.SXNGPlugin:
            active: true
    ```
* `custom.toml`
    ```toml
    [oidc]
    issuer = "https://sso.example.com"
    client_id = "sso-client-id"
    client_secret = "sso-client-secret"
    ```

See [FORK.md](./FORK.md) for more detailed instructions.

## License

- This fork keeps the same license as upstream, using **AGPL-3.0-or-later**.
- Logo assets are not covered by the AGPL; the lavender icon comes from Vecteezy (Free License).
    More about this in [NOTICE.md](./NOTICE.md).
