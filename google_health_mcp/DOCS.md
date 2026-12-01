# Health MCP for Google Health

Lets Claude, ChatGPT and other MCP clients read your Fitbit / Pixel Watch data through the
Google Health API: steps, distance, calories, Active Zone Minutes, heart rate, resting
heart rate, HRV, SpO2, sleep, exercise and weight. It runs on your Home Assistant box,
so it works from the web, desktop and phone apps with your computer off.

**Unofficial.** Not affiliated with, endorsed or supported by Google, Fitbit or Anthropic.

Everything below is a one-off, about 20–30 minutes. You need a Google account with
Fitbit / Pixel Watch data, a free Tailscale account, and Claude (a plan with custom
connectors) or ChatGPT (a plan with Developer mode).

---

## 1. Tailscale (free public HTTPS address)

The app runs its own small Tailscale connection and publishes **only this app** with
Tailscale Funnel. You get `https://google-health.<your-tailnet>.ts.net` without a
domain, router changes or exposing Home Assistant.

1. Sign up at tailscale.com (the free Personal plan is fine).
2. Admin console → **DNS**: make sure **MagicDNS** and **HTTPS Certificates** are on.
3. Admin console → **Access controls**: in the Funnel panel click **Add Funnel to policy**
   and save. (It only allows your devices to use Funnel; it doesn't publish anything.)
4. Admin console → **Settings → Keys**: generate an auth key (one-off, not ephemeral,
   pre-approved, 1-day expiry is plenty).
5. In this app's **Configuration** tab, paste it into *Tailscale auth key*, save, start
   the app.
6. Admin console → **Machines**: on the new `google-health` machine choose
   **Disable key expiry** (otherwise it drops off after 180 days).

The app's panel (sidebar: **Google Health**) shows "Funnel live at https://…" when this
works, and your exact address.

## 2. Google Cloud project and OAuth client

1. In Google Cloud Console create a project (or reuse one) and **enable the Google
   Health API**.
2. **Google Auth Platform → Audience**: user type External, then **Publish app** so the
   status is **In production**. You don't need Google's verification for your own use
   (unverified apps are capped at 100 users; you are one). In *Testing* status Google
   expires sign-ins after 7 days.
3. **Clients → Create client → Web application**. Add this **authorised redirect URI**
   (the panel shows yours):
   `https://google-health.<your-tailnet>.ts.net/oauth/google/callback`
4. Download the client JSON (Google only shows the secret once).
5. In the panel, **Step 1**: paste the JSON and save.

New Google clients can take from a few minutes to a few hours to start working. If you
get a `redirect_uri_mismatch` error straight after creating it, wait and try again.

## 3. Sign in to Google Health

In the panel click **Sign in with Google**, choose the account with your health data,
continue past the "Google hasn't verified this app" warning (Advanced → Go to …) and
**tick all the health permissions**. The tab confirms when it's done.

The account you sign in with becomes the only account allowed to connect Claude
(change with *Allowed Google accounts*).

## 4. Connect Claude or ChatGPT

Your connector address is `https://google-health.<your-tailnet>.ts.net/mcp` (shown in
the panel). Both apps sign in with Google, and only allowed accounts get in. You can
connect both at once; each appears as its own session in the panel.

**Claude**

1. **Settings → Connectors → Add custom connector**.
2. Name it (e.g. *Google Health*), paste the address, leave the OAuth fields blank and
   click **Add**.
3. Click **Connect** and sign in with the allowed Google account.

**ChatGPT** (needs a plan with Developer mode)

1. **Settings → Apps & Connectors → Advanced settings** and turn on **Developer mode**.
2. **Settings → Apps → Create app**. Name it, paste the address, choose
   **Authentication: OAuth**, tick the confirmation and create it.
3. Sign in with the allowed Google account when prompted.

Then, in a new chat with the connector or app enabled, try:
- "Give me my day summary for yesterday"
- "How has my resting heart rate and HRV trended this month?"
- "Show my steps per week since September"

---

## Tools

| Tool | What it does |
| --- | --- |
| `day_summary` | One date: steps, distance, calories, AZM, resting HR, HRV, main sleep |
| `daily_rollup` | Per-day or per-N-day totals over any range; for resting HR, HRV, SpO2 and breathing rate, daily values or N-day average/min/max |
| `get_sleep` | Sleep by the date it ended; stage totals by default (`detail` for minute-by-minute, `all_devices` for every device and naps) |
| `list_exercises` | Exercise sessions |
| `list_data_points` | Raw points for any data type (capped; heart rate is high volume) |
| `list_data_types` | The data types the server knows |
| `list_devices` | Devices that recorded recently and which one is used |

**Two devices?** Google keeps every device's records, and its "main sleep" flag can move
between devices from night to night. The app therefore keeps **one record per day** for
sleep, resting heart rate, HRV and other daily values: from your **Preferred device**
(app option) whenever it recorded that day, otherwise from the device that recorded the
most days in the range. Ask "list my devices" to see the exact names, then set
`preferred_device` (e.g. `Pixel Watch 4`). Responses name the device used and any
ignored. `all_devices: true` on `get_sleep` / `list_data_points` returns everything.
Activity totals (steps, distance, calories, AZM) come from Google's own daily roll-up,
which already combines devices.

## Options

| Option | Default | Meaning |
| --- | --- | --- |
| `connector_auth` | `oauth` | `oauth`: Claude signs in with Google. `secret_url`: legacy mode, the endpoint is protected only by a long random URL shown in the panel (also works with a Desktop OAuth client). |
| `allowed_emails` | empty | Google accounts allowed to connect Claude. Empty = the account signed in to Google Health. |
| `tailscale_hostname` | `google-health` | Machine name in your tailnet. |
| `public_url` | — | Only if you expose the app another way than the built-in Funnel. |
| `preferred_device` | — | Device to use for sleep, resting HR and HRV when you wear two (e.g. `Pixel Watch 4`). |

## Security

- **Read-only.** Only read-only Google Health scopes are requested; nothing in your
  Google account can be changed or deleted through this app.
- **Narrow exposure.** Funnel publishes only this app's port, not Home Assistant or your
  network. The setup panel only answers through Home Assistant's own (logged-in)
  interface.
- **OAuth on the endpoint.** Each connected app gets a 1-hour access token and a rotating 90-day
  refresh token, issued only after Google sign-in with an allowed account. Tokens are
  stored only as SHA-256 hashes. **Sign out all connected apps** in the panel revokes
  every connected app (Claude and ChatGPT) immediately.
- **Your data stays yours.** Health data goes from Google to this app to your Claude
  or ChatGPT conversation; the app stores nothing but OAuth tokens and settings in its `/data`
  folder.
- **Backups.** Home Assistant backups include this app's data, i.e. your Google refresh
  token. Exclude this app from backups that leave your home (e.g. cloud backups) if
  that matters to you.
- **Google's terms.** You are using the Google Health API as your own developer. Read
  Google's Health API developer terms and data policy before use.

## Updating Tailscale

Tailscale is pinned to a specific version in the Dockerfile. If the Tailscale admin
console flags a security update for the `google-health` machine, update the app (or
raise an issue if a new app version isn't out yet).

## Troubleshooting

- **"Funnel could not start"**: Funnel isn't allowed in your tailnet policy (step 1.3).
  The message includes Tailscale's own link. Restart the app afterwards.
- **"Claude sign-in needs a Web application OAuth client"**: you saved a Desktop client.
  Create a Web application client (step 2.3) and paste that instead.
- **Claude or ChatGPT says the connection failed**: check the panel shows Funnel live and
  your account under "Google accounts allowed to connect". Then remove and re-add the
  connector or app.
- **Tools return a Google sign-in error**: open the panel and click **Sign in with
  Google** again.
