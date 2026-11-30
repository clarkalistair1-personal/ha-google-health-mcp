# Health MCP for Google Health

A Home Assistant app that lets **Claude** or **ChatGPT** read your **Fitbit / Pixel Watch** data through
the **Google Health API**: sleep, resting heart rate, HRV, steps, distance, calories,
Active Zone Minutes, exercise, weight and more.

It runs on your Home Assistant box and publishes itself with **Tailscale Funnel**, so
Claude and ChatGPT can use it from the web, desktop and phone apps with your computer off, and
without a domain name or opening ports. Both connect with **OAuth**: you sign in with
Google, and only your account gets access.

> **Unofficial.** Not affiliated with, endorsed or supported by Google, Fitbit or
> Anthropic. "Google Health", "Fitbit", "Pixel Watch" and "Claude" are trademarks of
> their owners.

## What you can ask

- "Give me my day summary for yesterday"
- "How did I sleep last night, and how does it compare with my last week?"
- "How has my resting heart rate and HRV trended this month?"
- "Show my steps per week since September"

## Tested with

| Client | How to connect |
| --- | --- |
| Claude (web, desktop, mobile) | Settings → Connectors → Add custom connector |
| ChatGPT | Developer mode → Settings → Apps → Create app (OAuth) |

Other MCP clients that support remote servers with OAuth (dynamic client registration)
should also work.

## Install

[![Add repository to Home Assistant](https://my.home-assistant.io/badges/supervisor_add_addon_repository.svg)](https://my.home-assistant.io/redirect/supervisor_add_addon_repository/?repository_url=https%3A%2F%2Fgithub.com%2Fclarkalistair1-personal%2Fha-google-health-mcp)

Or in Home Assistant: **Settings → Apps → App store → ⋮ → Repositories** and add
`https://github.com/clarkalistair1-personal/ha-google-health-mcp`. Then install
**Health MCP for Google Health** and follow its **Documentation** tab
([DOCS.md](google_health_mcp/DOCS.md)).

You'll need:
- Home Assistant OS or Supervised (amd64 or aarch64)
- A Google account with Fitbit / Pixel Watch data, and a Google Cloud project (free)
- A free Tailscale account
- Claude (a plan with custom connectors) or ChatGPT (a plan with Developer mode)

Setup takes about 20–30 minutes, once.

## How it works

```
Claude / ChatGPT ──HTTPS──▶ Tailscale Funnel ──▶ this app (on your HA box) ──▶ Google Health API
                   OAuth (Google sign-in)          read-only scopes
```

- **Bring your own Google OAuth client.** Each user creates their own Google Cloud
  OAuth client, so nobody's data passes through anyone else's app, and no Google
  verification is needed for personal use.
- **Read-only.** Only read-only Google Health scopes are requested.
- **Narrow exposure.** Funnel publishes only this app, not Home Assistant.
- **Revocable.** Connected apps' tokens are stored hashed and can be revoked from the app's panel.

See [DOCS.md](google_health_mcp/DOCS.md) for the full security notes.

## Notes for developers

- The Google Health API expects **snake_case** fields in list filters
  (`daily_resting_heart_rate.date`), although the reference docs show camelCase.
- `dailyRollUp` limits ranges to 90 days (14 for some types); the server chunks
  automatically.
- Dependencies are pinned with hashes in `google_health_mcp/requirements.txt`, generated
  from `requirements.in` with `pip-compile --generate-hashes --strip-extras --allow-unsafe`.
- Tests: `pip install --require-hashes -r google_health_mcp/requirements.txt && pip install pytest pyyaml && pytest tests`

## Licence

MIT. See [LICENSE](LICENSE).
