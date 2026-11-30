"""OAuth 2.1 for the MCP endpoint, with Google sign-in as the identity check.

The MCP SDK provides the protocol (metadata, dynamic client registration, PKCE,
token and revocation endpoints). This module provides the storage and the
"who are you?" step: /authorize sends the person to Google, and a token is only
issued if the Google account is on the allowed list (by default, the account that
owns the health data).

All MCP tokens are random strings, stored only as SHA-256 hashes in /data.
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import os
import secrets
import threading
import time
from pathlib import Path
from typing import Any
from urllib.parse import urlencode

import httpx
from google.auth.transport.requests import Request as GoogleRequest
from google.oauth2 import id_token as google_id_token
from mcp.server.auth.provider import (
    AccessToken,
    AuthorizationCode,
    AuthorizationParams,
    AuthorizeError,
    RefreshToken,
    TokenError,
    construct_redirect_uri,
)
from mcp.shared.auth import OAuthClientInformationFull, OAuthToken

SCOPE = "health.read"
ACCESS_TTL = 3600  # 1 hour
REFRESH_TTL = 90 * 24 * 3600  # 90 days, rotated on every use
CODE_TTL = 300
PENDING_TTL = 600

GOOGLE_AUTH = "https://accounts.google.com/o/oauth2/v2/auth"
GOOGLE_TOKEN = "https://oauth2.googleapis.com/token"
CALLBACK_PATH = "/oauth/google/callback"


def _h(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


class Store:
    """Tiny JSON-file store; fine for a single-user app.

    Every read-modify-write of `data` must hold `lock` (re-entrant, so `save()` can be
    called inside it). The provider methods hold it for their whole check-and-mutate
    step, so concurrent refreshes or callbacks cannot both consume the same code/token,
    even if the server is ever run with threads."""

    def __init__(self, path: Path):
        self.path = path
        self.lock = threading.RLock()
        self.data: dict[str, dict] = {"clients": {}, "codes": {}, "access": {}, "refresh": {}}
        if path.exists():
            try:
                self.data.update(json.loads(path.read_text()))
            except ValueError:
                pass

    def save(self) -> None:
        with self.lock:
            now = time.time()
            for table in ("codes", "access", "refresh"):
                self.data[table] = {
                    k: v for k, v in self.data[table].items()
                    if not v.get("expires_at") or v["expires_at"] > now
                }
            tmp = self.path.with_suffix(".tmp")
            fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
            with os.fdopen(fd, "w") as fh:
                json.dump(self.data, fh)
            os.chmod(tmp, 0o600)
            os.replace(tmp, self.path)


class GoogleLoginProvider:
    def __init__(self, data_dir: Path, public_url: str, get_google_client, get_allowed_emails):
        self.store = Store(data_dir / "oauth_state.json")
        self.public_url = public_url.rstrip("/")
        self.get_google_client = get_google_client  # -> dict ("web" client config) or None
        self.get_allowed_emails = get_allowed_emails  # -> set[str]
        self.pending: dict[str, dict[str, Any]] = {}

    @property
    def redirect_uri(self) -> str:
        return self.public_url + CALLBACK_PATH

    # ---- clients (dynamic registration) ---------------------------------------
    async def get_client(self, client_id: str) -> OAuthClientInformationFull | None:
        with self.store.lock:
            raw = self.store.data["clients"].get(client_id)
        return OAuthClientInformationFull.model_validate(raw) if raw else None

    async def register_client(self, client_info: OAuthClientInformationFull) -> None:
        with self.store.lock:
            self.store.data["clients"][client_info.client_id] = client_info.model_dump(mode="json")
            self.store.save()

    # ---- authorise: hand off to Google ----------------------------------------
    async def authorize(self, client: OAuthClientInformationFull, params: AuthorizationParams) -> str:
        web = self.get_google_client()
        if not web:
            raise AuthorizeError("server_error", "The app needs a Google 'Web application' OAuth client.")
        if not self.get_allowed_emails():
            raise AuthorizeError("access_denied", "No Google account is allowed yet: sign in to Google Health in the app first.")
        self._expire_pending()
        state = "mcp:" + secrets.token_urlsafe(24)
        self.pending[state] = {
            "client_id": client.client_id,
            "params": params.model_dump(mode="json"),
            "created": time.time(),
        }
        return GOOGLE_AUTH + "?" + urlencode({
            "client_id": web["client_id"],
            "redirect_uri": self.redirect_uri,
            "response_type": "code",
            "scope": "openid email",
            "state": state,
            "prompt": "select_account",
            "access_type": "online",
        })

    def _expire_pending(self) -> None:
        cutoff = time.time() - PENDING_TTL
        for k in [k for k, v in self.pending.items() if v["created"] < cutoff]:
            self.pending.pop(k, None)

    async def google_email(self, code: str) -> str:
        """Exchange Google's code for an ID token and return the verified email."""
        web = self.get_google_client()
        async with httpx.AsyncClient(timeout=20) as http:
            resp = await http.post(GOOGLE_TOKEN, data={
                "code": code,
                "client_id": web["client_id"],
                "client_secret": web["client_secret"],
                "redirect_uri": self.redirect_uri,
                "grant_type": "authorization_code",
            })
        if resp.status_code != 200:
            raise ValueError(f"Google token exchange failed: {resp.text[:300]}")
        claims = await asyncio.to_thread(
            google_id_token.verify_oauth2_token, resp.json()["id_token"], GoogleRequest(), web["client_id"]
        )
        if not claims.get("email_verified"):
            raise ValueError("Google account email is not verified.")
        return claims["email"].lower()

    async def complete_login(self, state: str, code: str) -> str:
        """Finish the Google step; returns the URL to send the browser back to Claude."""
        pending = self.pending.pop(state, None)
        if not pending or time.time() - pending["created"] > PENDING_TTL:
            raise ValueError("This sign-in link has expired. Start again from Claude.")
        params = AuthorizationParams.model_validate(pending["params"])
        email = await self.google_email(code)
        if email not in self.get_allowed_emails():
            return construct_redirect_uri(
                str(params.redirect_uri), error="access_denied",
                error_description=f"{email} is not allowed to use this server.", state=params.state,
            )
        auth_code = secrets.token_urlsafe(32)
        record = {
            "code": auth_code,
            "client_id": pending["client_id"],
            "scopes": params.scopes or [SCOPE],
            "expires_at": time.time() + CODE_TTL,
            "code_challenge": params.code_challenge,
            "redirect_uri": str(params.redirect_uri),
            "redirect_uri_provided_explicitly": params.redirect_uri_provided_explicitly,
            "resource": params.resource,
            "subject": email,
        }
        with self.store.lock:
            self.store.data["codes"][_h(auth_code)] = record
            self.store.save()
        return construct_redirect_uri(str(params.redirect_uri), code=auth_code, state=params.state)

    # ---- codes and tokens ------------------------------------------------------
    async def load_authorization_code(self, client: OAuthClientInformationFull, authorization_code: str):
        with self.store.lock:
            raw = self.store.data["codes"].get(_h(authorization_code))
        if not raw or raw["client_id"] != client.client_id:
            return None
        return AuthorizationCode.model_validate(raw)

    def _issue(self, client_id: str, scopes: list[str], resource: str | None, subject: str | None) -> OAuthToken:
        access, refresh = secrets.token_urlsafe(32), secrets.token_urlsafe(48)
        now = int(time.time())
        common = {"client_id": client_id, "scopes": scopes, "resource": resource, "subject": subject}
        with self.store.lock:
            self.store.data["access"][_h(access)] = {**common, "expires_at": now + ACCESS_TTL, "refresh": _h(refresh)}
            self.store.data["refresh"][_h(refresh)] = {**common, "expires_at": now + REFRESH_TTL, "access": _h(access)}
            self.store.save()
        return OAuthToken(access_token=access, token_type="Bearer", expires_in=ACCESS_TTL,
                          scope=" ".join(scopes), refresh_token=refresh)

    async def exchange_authorization_code(self, client: OAuthClientInformationFull, authorization_code) -> OAuthToken:
        with self.store.lock:  # consume-once: only one exchange can pop the code
            used = self.store.data["codes"].pop(_h(authorization_code.code), None)
            if used:
                self.store.save()
        if not used:
            raise TokenError("invalid_grant", "Authorisation code already used.")
        return self._issue(client.client_id, authorization_code.scopes,
                           authorization_code.resource, authorization_code.subject)

    async def load_refresh_token(self, client: OAuthClientInformationFull, refresh_token: str):
        with self.store.lock:
            raw = self.store.data["refresh"].get(_h(refresh_token))
        if not raw or raw["client_id"] != client.client_id or raw["expires_at"] < time.time():
            return None
        return RefreshToken(token=refresh_token, **{k: raw[k] for k in ("client_id", "scopes", "expires_at", "resource", "subject")})

    async def exchange_refresh_token(self, client: OAuthClientInformationFull, refresh_token, scopes: list[str]) -> OAuthToken:
        with self.store.lock:  # rotate atomically: the old pair is consumed exactly once
            old = self.store.data["refresh"].pop(_h(refresh_token.token), None)
            if old:
                self.store.data["access"].pop(old.get("access", ""), None)
                self.store.save()
        if not old:
            raise TokenError("invalid_grant", "Refresh token already used.")
        if refresh_token.subject not in self.get_allowed_emails():
            raise TokenError("invalid_grant", "This Google account is no longer allowed.")
        return self._issue(client.client_id, scopes or refresh_token.scopes, refresh_token.resource, refresh_token.subject)

    async def load_access_token(self, token: str):
        with self.store.lock:
            raw = self.store.data["access"].get(_h(token))
        if not raw or raw["expires_at"] < time.time() or raw.get("subject") not in self.get_allowed_emails():
            return None
        return AccessToken(token=token, **{k: raw[k] for k in ("client_id", "scopes", "expires_at", "resource", "subject")})

    async def revoke_token(self, token) -> None:
        h = _h(token.token)
        with self.store.lock:
            a = self.store.data["access"].pop(h, None)
            r = self.store.data["refresh"].pop(h, None)
            if a:
                self.store.data["refresh"].pop(a.get("refresh", ""), None)
            if r:
                self.store.data["access"].pop(r.get("access", ""), None)
            self.store.save()

    # ---- panel helpers ---------------------------------------------------------
    def revoke_all(self) -> int:
        with self.store.lock:
            n = len(self.store.data["refresh"])
            self.store.data["access"].clear()
            self.store.data["refresh"].clear()
            self.store.data["codes"].clear()
            self.store.save()
        return n

    def active_sessions(self) -> list[dict]:
        now = time.time()
        with self.store.lock:
            clients = dict(self.store.data["clients"])
            refresh = list(self.store.data["refresh"].values())
        return [
            {"client": (clients.get(v["client_id"]) or {}).get("client_name") or v["client_id"][:8],
             "account": v.get("subject"), "expires": v["expires_at"]}
            for v in refresh if v["expires_at"] > now
        ]
