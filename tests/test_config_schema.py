"""Guard against config.yaml and the code drifting apart."""
from pathlib import Path

import yaml

CONFIG = yaml.safe_load((Path(__file__).resolve().parents[1] / "google_health_mcp" / "config.yaml").read_text())


def test_every_default_has_a_schema_entry():
    assert set(CONFIG["options"]) <= set(CONFIG["schema"])


def test_connector_auth_is_a_single_choice():
    # In Home Assistant's schema syntax list(a|b) is a single-select: the stored value is one
    # string, which is what main.py expects. A real list would be written as ["str"].
    assert CONFIG["schema"]["connector_auth"] == "list(oauth|secret_url)"
    assert CONFIG["options"]["connector_auth"] in ("oauth", "secret_url")


def test_allowed_emails_is_a_list_of_emails():
    assert CONFIG["schema"]["allowed_emails"] == ["email"]
    assert CONFIG["options"]["allowed_emails"] == []
