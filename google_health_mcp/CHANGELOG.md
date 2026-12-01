# Changelog

## 0.3.5 — maintenance

- CI: GitHub Actions updated by Dependabot (actions/checkout 7, actions/setup-python 7). No functional changes to the app.

## 0.3.4 — consistent device per day

- Fixed: `daily_rollup` failed for resting heart rate, HRV and the other daily types.
  They are now built from the daily values (per day, or N-day average/min/max).
- Fixed: with two devices, sleep could come from different devices on different nights,
  and occasionally twice for one night, because Google's "main sleep" flag moves between
  devices. Sleep, resting HR and HRV now keep one record per day, from the new
  **Preferred device** option whenever it recorded that day, otherwise the device that
  recorded most days. Responses name the device used and any ignored.
- `list_data_points` applies the same rule to sleep and daily types (`all_devices: true`
  returns everything).
- New `list_devices` tool shows which devices recorded recently.

## 0.3.3 — maintenance

- Reproducible builds: every Python dependency (including transitive ones) is pinned to
  an exact, tested version with SHA-256 hashes (`requirements.txt`, generated from
  `requirements.in`); the image installs with `--require-hashes`.
- The MCP server now reports the app's real version, read from `config.yaml`.
- Ingress check documented; `GHMCP_INGRESS_IPS` environment override for non-standard
  Supervisor networks.
- Panel: "Connecting Claude or ChatGPT" with instructions for both.
- Dependabot keeps pinned dependencies, the Tailscale image and GitHub Actions up to date
  through tested pull requests.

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
