import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1] / "google_health_mcp"


def test_server_reports_app_version(app_env):
    from google_health_mcp import server
    expected = re.search(r'^version:\s*"([^"]+)"', (ROOT / "config.yaml").read_text(), re.M).group(1)
    assert server.APP_VERSION == expected


def test_ingress_default_is_supervisor_proxy(app_env):
    main, _ = app_env
    assert main.INGRESS_IPS == frozenset({"172.30.32.2"})


def test_lock_file_is_fully_pinned_with_hashes():
    lines = (ROOT / "requirements.txt").read_text().splitlines()
    reqs = [l for l in lines if l and not l.startswith((" ", "#"))]
    assert reqs and all("==" in r for r in reqs)
    assert sum("--hash=sha256:" in l for l in lines) >= len(reqs)


def test_dockerfile_installs_with_hashes():
    df = (ROOT / "Dockerfile").read_text()
    assert "--require-hashes" in df and "COPY config.yaml" in df
