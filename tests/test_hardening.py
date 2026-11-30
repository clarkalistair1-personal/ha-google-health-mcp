import asyncio
import os
import stat
import threading

import pytest
from conftest import PUBLIC


# #2: owner email only from a verified ID token ------------------------------------------------
class FakeCreds:
    client_id = "web-id.apps.googleusercontent.com"
    id_token = "header.payload.signature"

    def to_json(self):
        return '{"token": "x"}'


def test_owner_email_requires_verified_token(app_env, monkeypatch):
    main, data_dir = app_env
    (data_dir / "owner_email.txt").unlink()
    seen = {}

    def fake_verify(token, request, audience=None, clock_skew_in_seconds=0):
        seen["audience"] = audience
        return {"email": "Owner@Example.com", "email_verified": True}

    monkeypatch.setattr(main.google_id_token, "verify_oauth2_token", fake_verify)
    main._save_health_credentials(FakeCreds())
    assert seen["audience"] == FakeCreds.client_id
    assert (data_dir / "owner_email.txt").read_text() == "owner@example.com"


def test_forged_or_unverified_token_is_rejected(app_env, monkeypatch):
    main, data_dir = app_env
    (data_dir / "owner_email.txt").unlink()

    def bad_signature(*a, **k):
        raise ValueError("Could not verify token signature.")

    monkeypatch.setattr(main.google_id_token, "verify_oauth2_token", bad_signature)
    with pytest.raises(ValueError):
        main._save_health_credentials(FakeCreds())
    assert not (data_dir / "owner_email.txt").exists()
    assert not (data_dir / "token.json").exists()

    monkeypatch.setattr(main.google_id_token, "verify_oauth2_token",
                        lambda *a, **k: {"email": "x@example.com", "email_verified": False})
    with pytest.raises(ValueError):
        main._save_health_credentials(FakeCreds())
    assert not (data_dir / "owner_email.txt").exists()


# #3: a refresh token can be consumed exactly once, even under concurrency -------------------------
def test_concurrent_refresh_rotates_once(app_env):
    main, _ = app_env
    main.build_app()
    provider = main.STATE["provider"]
    tok = provider._issue("cid", ["health.read"], None, "owner@example.com")
    client = type("C", (), {"client_id": "cid"})()
    rt = asyncio.run(provider.load_refresh_token(client, tok.refresh_token))
    results, barrier = [], threading.Barrier(16)

    def worker():
        barrier.wait()
        try:
            asyncio.run(provider.exchange_refresh_token(client, rt, []))
            results.append("ok")
        except Exception:
            results.append("rejected")

    threads = [threading.Thread(target=worker) for _ in range(16)]
    [t.start() for t in threads]
    [t.join() for t in threads]
    assert results.count("ok") == 1 and results.count("rejected") == 15
    assert len(provider.active_sessions()) == 1


# #4: secrets are written 0600, even over an existing world-readable file -------------------------
def test_write_private_tightens_permissions(app_env, tmp_path):
    from google_health_mcp.server import write_private
    target = tmp_path / "token.json"
    target.write_text("old")
    os.chmod(target, 0o644)
    write_private(target, "new")
    assert target.read_text() == "new"
    assert stat.S_IMODE(os.stat(target).st_mode) == 0o600


def test_oauth_store_file_is_private(app_env):
    main, data_dir = app_env
    main.build_app()
    main.STATE["provider"]._issue("cid", ["health.read"], None, "owner@example.com")
    assert stat.S_IMODE(os.stat(data_dir / "oauth_state.json").st_mode) == 0o600


# #5: result sizes are bounded ------------------------------------------------------------------------
@pytest.mark.parametrize("asked,expected", [(10**9, 500), (0, 1), (-5, 1), (25, 25), ("junk", 50)])
def test_list_exercises_clamps_max_points(app_env, monkeypatch, asked, expected):
    from google_health_mcp import server
    seen = {}

    async def fake_list(data_type, start, end, *, source, max_points, filter_override=None):
        seen["max_points"] = max_points
        return {}

    monkeypatch.setattr(server, "_list", fake_list)
    asyncio.run(server.list_exercises("2026-11-01", "2026-11-30", max_points=asked))
    assert seen["max_points"] == expected
