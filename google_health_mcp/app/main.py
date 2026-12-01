"""Home Assistant app (add-on) entrypoint for the Google Health MCP server.

Port 8099 serves:
  /mcp                       MCP endpoint, protected by OAuth (Google sign-in)   [connector_auth: oauth]
  /<secret>/mcp              MCP endpoint, protected by a secret URL              [connector_auth: secret_url]
  /.well-known/*, /authorize, /token, /register, /revoke    OAuth endpoints (oauth mode)
  /oauth/google/callback     Google's redirect target for both sign-ins
  /, /client, /finish, /revoke-all   the setup panel, reachable only through HA ingress
"""

from __future__ import annotations

import html
import json
import os
import secrets
import time
from urllib.parse import parse_qs, urlparse

os.environ.setdefault("GOOGLE_HEALTH_MCP_DIR", "/data")
os.environ.setdefault(
    "GOOGLE_HEALTH_MCP_REAUTH_HINT",
    "Open the Google Health panel in Home Assistant and sign in again",
)
os.environ.setdefault("OAUTHLIB_RELAX_TOKEN_SCOPE", "1")

import uvicorn  # noqa: E402
from google.auth.transport.requests import Request as GoogleRequest  # noqa: E402
from google.oauth2 import id_token as google_id_token  # noqa: E402
from google_auth_oauthlib.flow import Flow  # noqa: E402
from mcp.server.auth.provider import ProviderTokenVerifier  # noqa: E402
from mcp.server.auth.settings import AuthSettings, ClientRegistrationOptions, RevocationOptions  # noqa: E402
from mcp.server.transport_security import TransportSecuritySettings  # noqa: E402
from starlette.requests import Request  # noqa: E402
from starlette.responses import HTMLResponse, RedirectResponse, Response  # noqa: E402

import oauth  # noqa: E402
import tailscale_funnel  # noqa: E402
from google_health_mcp.server import (  # noqa: E402
    CLIENT_SECRET, CONFIG_DIR, SCOPES, TOKEN_FILE, _load_credentials, mcp, write_private,
)

# Home Assistant documents that ingress requests always arrive from the Supervisor's proxy
# at 172.30.32.2 and recommends apps allow only that address. Requests through Funnel come
# from 127.0.0.1, so they can never match. GHMCP_INGRESS_IPS (comma-separated) overrides it
# for non-standard Supervisor networks; there is deliberately no UI option, because
# widening it would expose the setup panel.
INGRESS_IPS = frozenset(
    ip.strip() for ip in os.environ.get("GHMCP_INGRESS_IPS", "172.30.32.2").split(",") if ip.strip())
LOOPBACK_REDIRECT = "http://localhost:8765/"  # Desktop-client fallback: user pastes it back
SECRET_FILE = CONFIG_DIR / "connector_secret.txt"
OWNER_FILE = CONFIG_DIR / "owner_email.txt"
IDENTITY_SCOPES = ["openid", "https://www.googleapis.com/auth/userinfo.email"]

_pending_health: dict[str, tuple[Flow, float]] = {}

STATE: dict = {"mode": None, "public_url": None, "provider": None, "problem": None, "mcp_path": None}


# --------------------------------------------------------------------------- config

def _options() -> dict:
    try:
        return json.loads((CONFIG_DIR / "options.json").read_text())
    except (OSError, ValueError):
        return {}


OPTIONS = _options()
if (OPTIONS.get("preferred_device") or "").strip():
    os.environ["GOOGLE_HEALTH_PREFERRED_DEVICE"] = OPTIONS["preferred_device"].strip()


def connector_secret() -> str:
    if not SECRET_FILE.exists():
        CONFIG_DIR.mkdir(parents=True, exist_ok=True)
        write_private(SECRET_FILE, secrets.token_urlsafe(32))
    return SECRET_FILE.read_text().strip()


def google_client() -> tuple[str | None, dict | None]:
    """('web' | 'installed' | None, client config section)."""
    try:
        data = json.loads(CLIENT_SECRET.read_text())
    except (OSError, ValueError):
        return None, None
    for kind in ("web", "installed"):
        if kind in data:
            return kind, data
    return None, None


def web_client() -> dict | None:
    kind, data = google_client()
    return data["web"] if kind == "web" else None


def owner_email() -> str | None:
    try:
        return OWNER_FILE.read_text().strip() or None
    except OSError:
        return None


def allowed_emails() -> set[str]:
    configured = {e.strip().lower() for e in OPTIONS.get("allowed_emails") or [] if e and e.strip()}
    if configured:
        return configured
    owner = owner_email()
    return {owner} if owner else set()


def _verified_email(raw_id_token: str, client_id: str) -> str:
    """Verify Google's ID token (signature, issuer, expiry, audience) and return its email."""
    claims = google_id_token.verify_oauth2_token(
        raw_id_token, GoogleRequest(), audience=client_id, clock_skew_in_seconds=10)
    if not claims.get("email_verified"):
        raise ValueError("Google reports this account's email address as unverified.")
    email = (claims.get("email") or "").lower()
    if not email:
        raise ValueError("Google did not return an email address for this account.")
    return email


def _save_health_credentials(creds) -> None:
    """Store the Google Health token and record the verified owner email.

    The owner email decides who may connect Claude/ChatGPT, so it is taken only from a
    signature-verified ID token issued to this app's own client ID."""
    raw_id = getattr(creds, "id_token", None)
    email = _verified_email(raw_id, creds.client_id) if raw_id else None
    write_private(TOKEN_FILE, creds.to_json())
    if email:
        write_private(OWNER_FILE, email)


# --------------------------------------------------------------------------- helpers

def _ingress_only(request: Request) -> Response | None:
    if not request.client or request.client.host not in INGRESS_IPS:
        return Response("Not found", status_code=404)
    return None


def _health_status() -> tuple[bool, str]:
    if not CLIENT_SECRET.exists():
        return False, "Step 1 needed: no Google OAuth client saved yet."
    if not TOKEN_FILE.exists():
        return False, "Step 2 needed: not signed in to Google Health yet."
    try:
        _load_credentials()
        who = owner_email()
        return True, f"Signed in to Google Health{f' as {who}' if who else ''}."
    except Exception as exc:
        return False, str(exc)


def _page(body: str) -> HTMLResponse:
    return HTMLResponse(f"""<!doctype html><html><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>Google Health MCP</title>
<style>
 :root {{ color-scheme: light dark; --ok:#1b873f; --bad:#c0392b; }}
 body {{ font-family: system-ui, sans-serif; max-width: 46rem; margin: 1.5rem auto; padding: 0 1rem; line-height: 1.5; }}
 h2 {{ margin-top: 2rem; font-size: 1.1rem; }}
 textarea, input[type=text] {{ width: 100%; box-sizing: border-box; font-family: ui-monospace, monospace; font-size: .85rem; }}
 code {{ word-break: break-all; }}
 .ok {{ color: var(--ok); font-weight: 600; }} .bad {{ color: var(--bad); font-weight: 600; }}
 button, .btn {{ padding: .5rem 1rem; margin-top: .5rem; cursor: pointer; }}
 table {{ border-collapse: collapse; }} td, th {{ padding: .2rem .8rem .2rem 0; text-align: left; }}
 details {{ margin-top: 1rem; }}
</style></head><body>{body}</body></html>""")


def _new_health_flow(kind: str, data: dict) -> tuple[str, str]:
    """Return (auth_url, state) for the Google Health sign-in."""
    if kind == "web" and STATE["public_url"]:
        redirect = STATE["public_url"] + oauth.CALLBACK_PATH
        state = "health:" + secrets.token_urlsafe(24)
    else:
        redirect = LOOPBACK_REDIRECT
        state = secrets.token_urlsafe(24)
    flow = Flow.from_client_config(data, SCOPES + IDENTITY_SCOPES, redirect_uri=redirect)
    url, state = flow.authorization_url(access_type="offline", prompt="consent", state=state)
    now = time.time()
    for k in [k for k, (_, t) in _pending_health.items() if now - t > 900]:
        _pending_health.pop(k, None)
    _pending_health[state] = (flow, now)
    return url, state


# --------------------------------------------------------------------------- panel

@mcp.custom_route("/", methods=["GET"])
async def home(request: Request) -> Response:
    if (blocked := _ingress_only(request)):
        return blocked
    ok, message = _health_status()
    kind, data = google_client()
    parts = ["<h1>Google Health MCP</h1>", f'<p class="{"ok" if ok else "bad"}">{html.escape(message)}</p>']

    if kind:
        auth_url, _ = _new_health_flow(kind, data)
        if kind == "web" and STATE["public_url"]:
            parts.append(f"""
<h2>{"Sign in again" if ok else "Step 2: sign in with Google"}</h2>
<p><a class="btn" href="{html.escape(auth_url)}" target="_blank" rel="noopener">Sign in with Google</a>
(new tab). Tick all the health permissions; the tab confirms when it's done. Then reload this page.</p>""")
        else:
            parts.append(f"""
<h2>{"Sign in again" if ok else "Step 2: sign in with Google"}</h2>
<ol>
 <li><a class="btn" href="{html.escape(auth_url)}" target="_blank" rel="noopener">Open Google sign-in</a> (new tab).</li>
 <li>Approve access. Google then tries to open a <code>localhost:8765</code> page, which fails to load.
 <strong>That is expected.</strong></li>
 <li>Copy the full address from that tab's address bar and paste it here:</li>
</ol>
<form method="post" action="finish">
 <input type="text" name="url" placeholder="http://localhost:8765/?state=...&code=..." required>
 <button type="submit">Finish sign-in</button>
</form>""")

    first = not kind
    tag, summ = ("div", "h2") if first else ("details", "summary")
    parts.append(f"""
<{tag}><{summ}>{"Step 1: Google OAuth client" if first else "Replace Google OAuth client"}</{summ}>
<p>Paste the JSON of your Google Cloud OAuth client. Use a <strong>Web application</strong> client
with this authorised redirect URI:</p>
<p><code>{html.escape((STATE["public_url"] or "https://YOUR-FUNNEL-ADDRESS") + oauth.CALLBACK_PATH)}</code></p>
<p>(A Desktop app client also works, but only with <code>connector_auth: secret_url</code>.)</p>
<form method="post" action="client">
 <textarea name="json" rows="6" required placeholder='{{"web": {{"client_id": "...", ...}}}}'></textarea>
 <button type="submit">Save client</button>
</form></{tag}>""")

    # Connecting Claude
    ts = tailscale_funnel.INFO
    parts.append(f"""
<h2>Connecting Claude or ChatGPT</h2>
<p class="{"ok" if ts["state"] == "running" else "bad"}">Tailscale Funnel: {html.escape(ts["message"] or ts["state"] or "")}</p>""")
    problem = STATE["problem"]
    if STATE["mode"] == "oauth" and CLIENT_SECRET.exists() and not web_client():
        problem = ("Claude sign-in needs a Google 'Web application' OAuth client (Step 1). "
                   "Your saved client is a Desktop app client.")
    if problem:
        parts.append(f'<p class="bad">{html.escape(problem)}</p>')
    if STATE["public_url"] and STATE["mcp_path"]:
        url = STATE["public_url"] + STATE["mcp_path"]
        if STATE["mode"] == "oauth":
            allowed = ", ".join(sorted(allowed_emails())) or "nobody yet (sign in to Google Health first)"
            parts.append(f"""
<p><strong>Claude:</strong> Settings, Connectors, Add custom connector; paste this URL and leave the
OAuth fields blank. <strong>ChatGPT:</strong> turn on Developer mode, then Settings, Apps,
Create app; paste this URL and choose OAuth. Either way you then sign in with Google.</p>
<p><input type="text" readonly value="{html.escape(url)}" onclick="this.select()"></p>
<p>Google accounts allowed to connect: <strong>{html.escape(allowed)}</strong></p>""")
            sessions = STATE["provider"].active_sessions()
            rows = "".join(
                f"<tr><td>{html.escape(str(s['client']))}</td><td>{html.escape(str(s['account']))}</td>"
                f"<td>{time.strftime('%d %b %Y', time.localtime(s['expires']))}</td></tr>" for s in sessions)
            parts.append(f"""
<h2>Connected apps ({len(sessions)})</h2>
{f"<table><tr><th>Client</th><th>Account</th><th>Expires</th></tr>{rows}</table>" if sessions else "<p>None.</p>"}
<form method="post" action="revoke-all"><button type="submit">Sign out all connected apps</button></form>""")
        else:
            parts.append(f"""
<p>Add this URL as a custom connector in Claude (leave the OAuth fields blank) or as an app in ChatGPT:</p>
<p><input type="text" readonly value="{html.escape(url)}" onclick="this.select()"></p>
<p>Treat it like a password: the secret in it is the only protection. Delete
<code>connector_secret.txt</code> from the app's data and restart to rotate it.</p>""")
    return _page("".join(parts))


@mcp.custom_route("/client", methods=["POST"])
async def save_client(request: Request) -> Response:
    if (blocked := _ingress_only(request)):
        return blocked
    form = await request.form()
    try:
        data = json.loads(str(form.get("json", "")))
        if "web" not in data and "installed" not in data:
            raise ValueError("That isn't a Google OAuth client JSON (no 'web' or 'installed' section).")
    except Exception as exc:
        return _page(f'<p class="bad">{html.escape(str(exc))}</p><p><a href="./">Back</a></p>')
    write_private(CLIENT_SECRET, json.dumps(data))
    return RedirectResponse("./", status_code=303)


@mcp.custom_route("/finish", methods=["POST"])
async def finish(request: Request) -> Response:
    """Desktop-client fallback: the user pastes the failed localhost address."""
    if (blocked := _ingress_only(request)):
        return blocked
    form = await request.form()
    query = parse_qs(urlparse(str(form.get("url", "")).strip()).query)
    code, state = query.get("code", [None])[0], query.get("state", [None])[0]
    flow, _ = _pending_health.pop(state or "", (None, 0))
    if not code or not flow:
        return _page('<p class="bad">That address had no sign-in code, or the link was stale. '
                     'Reload this page and use the newest link.</p><p><a href="./">Back</a></p>')
    try:
        flow.fetch_token(code=code)
    except Exception as exc:
        return _page(f'<p class="bad">Google rejected the code: {html.escape(str(exc))}</p><p><a href="./">Back</a></p>')
    try:
        _save_health_credentials(flow.credentials)
    except Exception as exc:
        return _page(f'<p class="bad">Could not verify the Google account: {html.escape(str(exc))}</p>'
                     '<p><a href="./">Back</a></p>')
    return RedirectResponse("./", status_code=303)


@mcp.custom_route("/revoke-all", methods=["POST"])
async def revoke_all(request: Request) -> Response:
    if (blocked := _ingress_only(request)):
        return blocked
    if STATE["provider"]:
        STATE["provider"].revoke_all()
    return RedirectResponse("./", status_code=303)


# --------------------------------------------------------------------------- Google callback (public)

def _done_page(ok: bool, text: str) -> HTMLResponse:
    return _page(f'<h1>Google Health MCP</h1><p class="{"ok" if ok else "bad"}">{html.escape(text)}</p>')


@mcp.custom_route(oauth.CALLBACK_PATH, methods=["GET"])
async def google_callback(request: Request) -> Response:
    state = request.query_params.get("state", "")
    code = request.query_params.get("code")
    error = request.query_params.get("error")

    if state.startswith("mcp:") and STATE["provider"]:
        if error or not code:
            return _done_page(False, f"Google sign-in was cancelled ({error or 'no code'}). Try again from Claude.")
        try:
            return RedirectResponse(await STATE["provider"].complete_login(state, code), status_code=302)
        except Exception as exc:
            return _done_page(False, str(exc))

    if state.startswith("health:"):
        flow, _ = _pending_health.pop(state, (None, 0))
        if not flow:
            return _done_page(False, "This sign-in link has expired. Reload the Google Health panel and try again.")
        if error or not code:
            return _done_page(False, f"Google sign-in was cancelled ({error or 'no code'}).")
        try:
            flow.fetch_token(code=code)
        except Exception as exc:
            return _done_page(False, f"Google rejected the sign-in: {exc}")
        try:
            _save_health_credentials(flow.credentials)
        except Exception as exc:
            return _done_page(False, f"Could not verify the Google account: {exc}")
        return _done_page(True, "Signed in to Google Health. You can close this tab and reload the panel.")

    return Response("Not found", status_code=404)


# --------------------------------------------------------------------------- app

def build_app():
    mode = OPTIONS.get("connector_auth") or "oauth"
    tailscale_funnel.DNS_READY.wait(timeout=90)
    public = (OPTIONS.get("public_url") or "").rstrip("/") or (
        f"https://{tailscale_funnel.INFO['dns_name']}" if tailscale_funnel.INFO["dns_name"] else None)
    STATE.update(mode=mode, public_url=public)

    if mode == "oauth" and not public:
        STATE["problem"] = ("OAuth needs the app's public address, which isn't known yet (Tailscale not "
                            "connected). Using a secret URL until then; restart the app once Funnel is live.")
        mode = STATE["mode"] = "secret_url"

    if mode == "oauth":
        provider = oauth.GoogleLoginProvider(CONFIG_DIR, public, web_client, allowed_emails)
        STATE["provider"] = provider
        mcp.settings.auth = AuthSettings(
            issuer_url=public,
            resource_server_url=f"{public}/mcp",
            # Tokens from this server are only ever valid here, so no audience check is needed;
            # some clients omit the optional `resource` parameter.
            validate_token_resource=False,
            client_registration_options=ClientRegistrationOptions(
                enabled=True, valid_scopes=[oauth.SCOPE], default_scopes=[oauth.SCOPE]),
            revocation_options=RevocationOptions(enabled=True),
            required_scopes=[oauth.SCOPE],
        )
        mcp._auth_server_provider = provider
        mcp._token_verifier = ProviderTokenVerifier(provider)
        STATE["mcp_path"] = "/mcp"
    else:
        STATE["mcp_path"] = f"/{connector_secret()}/mcp"

    return mcp.streamable_http_app(
        streamable_http_path=STATE["mcp_path"],
        host="0.0.0.0",
        # Requests arrive through Funnel under the ts.net hostname; host-header checks
        # would reject them. Access control is OAuth (or the secret path).
        transport_security=TransportSecuritySettings(enable_dns_rebinding_protection=False),
    )


if __name__ == "__main__":
    tailscale_funnel.start(
        CONFIG_DIR / "tailscale",
        (OPTIONS.get("tailscale_auth_key") or "").strip() or None,
        (OPTIONS.get("tailscale_hostname") or "google-health").strip(),
    )
    app = build_app()
    print(f"Google Health MCP listening on :8099 ({STATE['mode']} mode, MCP path "
          f"{'/mcp' if STATE['mode'] == 'oauth' else '/<secret>/mcp'}). Open the Google Health panel for setup.",
          flush=True)
    uvicorn.run(app, host="0.0.0.0", port=8099, access_log=False, log_level="warning")
