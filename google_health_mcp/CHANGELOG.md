# Changelog

## 0.3.2 — hardening

- The owner email (which decides who may connect) now comes only from a signature-verified
  Google ID token issued to this app's own client ID, with a verified email address.
- OAuth store: every read-modify-write holds the store lock, so codes and refresh tokens
  are consumed exactly once even under concurrent requests.
- Tokens, client secrets and the OAuth store are always written with mode 0600
  (atomically), including when refreshing, and tighten any existing looser permissions.
- `list_exercises` bounds `max_points` (1–500), like `list_data_points`.
- Panel: "Connected apps" list and "Sign out all connected apps" (covers ChatGPT too).
- Tests: added coverage for all of the above and a config schema consistency check.

## 0.3.1 — first public release

- Claude connects with OAuth: Claude registers itself and you sign in with Google; only
  allowed Google accounts get a token. Tokens are stored hashed; sessions can be revoked
  from the panel.
- Google Health sign-in is a normal click-through when using a Web application client.
- Built-in Tailscale Funnel gives a free public HTTPS address (no domain needed).
- One device per day: where a watch and a band overlap, the device that recorded the main
  sleep is used for sleep, resting heart rate and HRV.
- Compact sleep output (stage totals by default, full detail on request).
- Tools: day_summary, daily_rollup, list_data_points, get_sleep, list_exercises,
  list_data_types. Read-only Google scopes only.

### Notes from development

- The Google Health API expects snake_case filter fields (`daily_resting_heart_rate.date`),
  although the reference docs show camelCase.
- Publish your OAuth consent screen ("In production"); in "Testing" Google expires
  sign-ins after 7 days.
