# Changelog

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
