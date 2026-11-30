import json
import os
import sys
from pathlib import Path

import pytest

APP = Path(__file__).resolve().parents[1] / "google_health_mcp" / "app"
sys.path.insert(0, str(APP))

PUBLIC = "https://google-health.tailtest.ts.net"


@pytest.fixture
def app_env(tmp_path, monkeypatch):
    """Fresh app modules with a temporary /data and a fake, already-live Funnel."""
    monkeypatch.setenv("GOOGLE_HEALTH_MCP_DIR", str(tmp_path))
    (tmp_path / "options.json").write_text(json.dumps({"connector_auth": "oauth", "allowed_emails": []}))
    (tmp_path / "client_secret.json").write_text(json.dumps({"web": {
        "client_id": "web-id.apps.googleusercontent.com", "client_secret": "s",
        "auth_uri": "https://accounts.google.com/o/oauth2/auth",
        "token_uri": "https://oauth2.googleapis.com/token",
        "redirect_uris": [PUBLIC + "/oauth/google/callback"]}}))
    (tmp_path / "owner_email.txt").write_text("owner@example.com")
    for name in [m for m in sys.modules if m in ("main", "oauth", "tailscale_funnel") or m.startswith("google_health_mcp")]:
        del sys.modules[name]
    import tailscale_funnel
    tailscale_funnel.INFO.update(dns_name=PUBLIC.removeprefix("https://"), state="running", message="Funnel live")
    tailscale_funnel.DNS_READY.set()
    import main
    return main, tmp_path
