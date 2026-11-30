import base64
import datetime as dt
import hashlib
import secrets
from urllib.parse import parse_qs, urlparse

from starlette.testclient import TestClient

from conftest import PUBLIC

CALLBACK = "https://claude.ai/api/mcp/auth_callback"
ACCEPT = {"Accept": "application/json, text/event-stream"}
INIT = {"jsonrpc": "2.0", "id": 1, "method": "initialize",
        "params": {"protocolVersion": "2025-06-18", "capabilities": {}, "clientInfo": {"name": "t", "version": "1"}}}


def _pkce():
    verifier = secrets.token_urlsafe(48)
    challenge = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).rstrip(b"=").decode()
    return verifier, challenge


def _authorize(c, cid, challenge, state="claude-state"):
    r = c.get("/authorize", params={"response_type": "code", "client_id": cid, "redirect_uri": CALLBACK,
                                    "code_challenge": challenge, "code_challenge_method": "S256", "state": state},
              follow_redirects=False)
    assert r.status_code == 302 and urlparse(r.headers["location"]).netloc == "accounts.google.com"
    return parse_qs(urlparse(r.headers["location"]).query)["state"][0]


def test_full_oauth_flow(app_env):
    main, _ = app_env
    app = main.build_app()
    provider = main.STATE["provider"]
    with TestClient(app, base_url=PUBLIC, client=("203.0.113.5", 1)) as c:
        assert c.get("/.well-known/oauth-protected-resource/mcp").json()["authorization_servers"] == [PUBLIC]
        assert c.post("/mcp", json=INIT, headers=ACCEPT).status_code == 401

        cid = c.post("/register", json={"redirect_uris": [CALLBACK], "client_name": "Claude",
                                        "token_endpoint_auth_method": "none",
                                        "grant_types": ["authorization_code", "refresh_token"],
                                        "response_types": ["code"]}).json()["client_id"]
        verifier, challenge = _pkce()
        gstate = _authorize(c, cid, challenge)

        async def owner(code):
            return "owner@example.com"
        provider.google_email = owner
        back = c.get("/oauth/google/callback", params={"state": gstate, "code": "g"}, follow_redirects=False)
        q = parse_qs(urlparse(back.headers["location"]).query)
        assert q["state"] == ["claude-state"]

        tok = c.post("/token", data={"grant_type": "authorization_code", "code": q["code"][0],
                                     "redirect_uri": CALLBACK, "client_id": cid, "code_verifier": verifier}).json()
        assert tok["token_type"].lower() == "bearer"
        # Codes are single-use.
        assert c.post("/token", data={"grant_type": "authorization_code", "code": q["code"][0],
                                      "redirect_uri": CALLBACK, "client_id": cid,
                                      "code_verifier": verifier}).status_code == 400

        auth = {**ACCEPT, "Authorization": "Bearer " + tok["access_token"]}
        assert c.post("/mcp", json=INIT, headers=auth).status_code == 200

        # Refresh rotates both tokens.
        new = c.post("/token", data={"grant_type": "refresh_token", "refresh_token": tok["refresh_token"],
                                     "client_id": cid}).json()
        assert "access_token" in new
        assert c.post("/mcp", json=INIT, headers=auth).status_code == 401
        assert c.post("/token", data={"grant_type": "refresh_token", "refresh_token": tok["refresh_token"],
                                      "client_id": cid}).status_code == 400

        # Another Google account is refused.
        gstate = _authorize(c, cid, challenge, "s2")

        async def stranger(code):
            return "stranger@example.com"
        provider.google_email = stranger
        back = c.get("/oauth/google/callback", params={"state": gstate, "code": "g"}, follow_redirects=False)
        assert parse_qs(urlparse(back.headers["location"]).query)["error"] == ["access_denied"]

        # The setup panel is invisible from outside HA ingress.
        assert c.get("/").status_code == 404


def test_tokens_stored_hashed_and_revocable(app_env):
    main, data_dir = app_env
    app = main.build_app()
    provider = main.STATE["provider"]
    tok = provider._issue("cid", ["health.read"], None, "owner@example.com")
    assert tok.access_token not in (data_dir / "oauth_state.json").read_text()
    with TestClient(app, base_url=PUBLIC, client=("172.30.32.2", 1)) as c:
        auth = {**ACCEPT, "Authorization": "Bearer " + tok.access_token}
        assert c.post("/mcp", json=INIT, headers=auth).status_code == 200
        assert "Signed-in Claude sessions (1)" in c.get("/").text
        c.post("/revoke-all", follow_redirects=False)
        assert c.post("/mcp", json=INIT, headers=auth).status_code == 401


def test_filters_use_snake_case(app_env):
    from google_health_mcp import server
    f = server.build_filter("daily-resting-heart-rate", dt.date(2026, 11, 29), dt.date(2026, 11, 30))
    assert f == 'daily_resting_heart_rate.date >= "2026-11-29" AND daily_resting_heart_rate.date < "2026-11-30"'
    assert server.build_filter("sleep", dt.date(2026, 11, 29), dt.date(2026, 11, 30)).startswith(
        "sleep.interval.civil_end_time")
