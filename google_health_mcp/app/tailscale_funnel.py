"""Runs a private Tailscale node inside the app and publishes port 8099 with Funnel.

Result: a free public HTTPS address, https://<hostname>.<tailnet>.ts.net, with no
domain, no router changes and nothing else on the HA host exposed.
"""

from __future__ import annotations

import json
import subprocess
import threading
import time
from pathlib import Path

SOCKET = "/tmp/tailscaled.sock"
LOCAL_PORT = 8099

# Shared with the status page.
INFO: dict[str, str | None] = {"state": "starting", "dns_name": None, "message": None}
DNS_READY = threading.Event()  # set once the node's ts.net name is known (or startup gave up)


def _ts(*args: str, timeout: int = 60) -> subprocess.CompletedProcess:
    return subprocess.run(
        ["tailscale", f"--socket={SOCKET}", *args],
        capture_output=True, text=True, timeout=timeout,
    )


def _status() -> dict:
    result = _ts("status", "--json", timeout=15)
    return json.loads(result.stdout) if result.stdout.strip().startswith("{") else {}


def _log(msg: str) -> None:
    print(f"[tailscale] {msg}", flush=True)


def _run(state_dir: Path, auth_key: str | None, hostname: str) -> None:
    state_dir.mkdir(parents=True, exist_ok=True)
    try:
        subprocess.Popen(
            ["tailscaled", "--tun=userspace-networking", f"--statedir={state_dir}",
             f"--socket={SOCKET}", "--port=0", "--no-logs-no-support"],
            stdout=subprocess.DEVNULL, stderr=open("/tmp/tailscaled.log", "w"),
        )
    except FileNotFoundError:
        INFO.update(state="error", message="tailscaled binary missing from the image.")
        return

    for _ in range(30):  # wait for the daemon's socket
        if Path(SOCKET).exists():
            break
        time.sleep(0.5)

    status = _status()
    if status.get("BackendState") != "Running":
        if not auth_key:
            INFO.update(state="needs_key", message=(
                "Not connected to Tailscale. Add a Tailscale auth key in the app's "
                "Configuration tab, then restart the app."))
            _log(INFO["message"])
            return
        up = _ts("up", f"--authkey={auth_key}", f"--hostname={hostname}",
                 "--accept-dns=false", "--accept-routes=false", timeout=120)
        if up.returncode != 0:
            INFO.update(state="error", message=f"tailscale up failed: {(up.stderr or up.stdout).strip()[:400]}")
            _log(INFO["message"])
            return
        _log("joined tailnet")

    dns = ((_status().get("Self") or {}).get("DNSName") or "").rstrip(".") or None
    INFO["dns_name"] = dns
    DNS_READY.set()

    try:
        funnel = _ts("funnel", "--bg", str(LOCAL_PORT), timeout=60)
        returncode, output = funnel.returncode, (funnel.stdout + funnel.stderr).strip()
    except subprocess.TimeoutExpired as exc:
        # Tailscale waits for approval when Funnel isn't allowed by the tailnet
        # policy; keep whatever it printed (it includes the approval link).
        def _text(b):
            return b.decode(errors="replace") if isinstance(b, bytes) else (b or "")
        returncode = 1
        output = (_text(exc.stdout) + _text(exc.stderr)).strip() or "timed out waiting for Tailscale"
    status = _status()
    dns = (status.get("Self") or {}).get("DNSName", "").rstrip(".") or None
    INFO["dns_name"] = dns

    if returncode != 0:
        # Typically: Funnel or HTTPS certificates not yet enabled; output holds the link.
        INFO.update(state="funnel_blocked", message=f"Funnel could not start: {output[:600]}")
    else:
        INFO.update(state="running", message=f"Funnel live at https://{dns}")
    _log(INFO["message"] or "")


def start(state_dir: Path, auth_key: str | None, hostname: str) -> None:
    """Start in the background so the sign-in page is available immediately."""
    def runner() -> None:
        try:
            _run(state_dir, auth_key, hostname)
        except Exception as exc:  # never take the MCP server down with it
            INFO.update(state="error", message=f"Tailscale error: {exc}")
            _log(INFO["message"] or "")
        finally:
            DNS_READY.set()

    threading.Thread(target=runner, daemon=True).start()
