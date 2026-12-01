# Privacy Policy

This instance runs Lavendex, a customized SearXNG fork (login, result cache
and UI customizations); the complete source code is available at the
[source repository](https://github.com/iewnfod/lavendex).

## What is stored when you are not logged in?

Same as vanilla SearXNG: **no personal data, no account**.  Your preferences
live in your browser's cookies only.  There is no analytics, tracking or
third-party script on this instance.

## What is stored when you log in (SSO)?

When you sign in via the SSO provider in the top-right corner, one user
record is stored, containing:

- the identity fields the SSO provides (unique key `sub`, e-mail, display
  name, avatar URL) -- nothing additional is collected;
- the timestamps of your first and most recent login;
- the preferences you saved to your account (synced only when you actively
  press "save");
- an admin-controlled flag: whether you may use the API-token engines.

**No search history is stored**, access logs are not attributed to users,
and IPs are not correlated with devices.  You can ask an administrator to
delete your user record at any time (the admin page offers deletion).

## Search result cache

To reduce requests to the upstream search-engine APIs (they have quotas),
this instance caches search results server-side:

- entries are keyed by **the query itself** (terms, language, engine set,
  ...) and are **never tied to a user identity**;
- cache keys are one-way hashes -- no plaintext queries in the database;
- entries expire automatically after 30 minutes by default;
- results of logged-in users (with API engines) and anonymous users live
  in separate cache entries.

## Logs

Outside debug mode, application logs contain neither queries nor user
identities.
