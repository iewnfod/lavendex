# About Lavendex

Lavendex is a fork of [SearXNG](https://github.com/searxng/searxng) with a
custom theme and some additional features.  The changes in this fork are not
committed upstream, and there is no relation between the official SearXNG
project and this fork. The complete source code is available at the
[source repository](https://github.com/iewnfod/lavendex).

## What this fork adds

- **Customized theme**: a restyled user interface (search page, results,
  preferences) on top of the SearXNG frontend.
- **Search result cache**: search results are cached server-side for
  30 minutes by default, to avoid requesting too much from upstream search
  engines, especially those with rate limits or quota restrictions.
- **OIDC user system**: an OpenID Connect SSO can be used as an external
  user system, so users do not need to copy their settings between
  devices, and the instance maintainer does not need to distribute access
  keys to share engines that are otherwise protected.
- **Website names**: human-readable site names (from
  [why-no-site-names](https://github.com/iewnfod/why-no-site-names)) are
  shown instead of raw URLs.

## Privacy Policy

### What is stored when you are not logged in?

Same as vanilla SearXNG: **no personal data, no account**.  Your preferences
live in your browser's cookies only.  There is no analytics, tracking or
third-party script on this instance.

### What is stored when you log in?

When you sign in via the SSO (Single Sign-On) provider in the top-right corner,
one user record is stored, containing:

- the identity fields the SSO provides (unique user identifier, e-mail,
  display name and avatar URL) -- nothing additional is collected;
- the timestamps of your first and most recent login;
- the preferences you saved to your account (synced only when you actively
  press "save");
- an admin-controlled flag: whether you may use the engines that require
  extra authorization.

**No search history is stored**, access logs are not attributed to users,
and IPs are not correlated with devices. You can ask an administrator to
delete your user record at any time (the admin page offers deletion).

### Search result cache

To reduce requests to the upstream search-engine APIs (with quota limits),
this instance caches search results server-side:

- entries are keyed by **the query itself** and
  are **never tied to a user identity**;
- queries are not stored in readable form;
- entries expire automatically after 30 minutes by default;
- results of logged-in users and anonymous users live in separate cache
  entries.

### Logs

Outside debug mode, application logs contain neither queries nor user
identities.
