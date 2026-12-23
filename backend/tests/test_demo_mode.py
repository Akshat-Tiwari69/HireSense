"""What the public demo hides: every visitor is staff there, so staff see each other."""

import pytest

import admin_audit
import demo_mode

ROW = {
    "id": 1, "user_email": "owner@company.test", "ip_address": "203.0.113.9",
    "details": {"user_agent": "Browser/1", "name": "Engineering"}, "created_at": None,
}


def test_the_demo_hides_addresses_browsers_and_real_staff_emails(monkeypatch):
    monkeypatch.setenv("DEMO_MODE", "true")

    entry = admin_audit._entry_view(ROW)

    assert entry["ip_address"] == entry["user_agent"] == entry["user_email"] == demo_mode.HIDDEN_IN_DEMO
    assert entry["details"] == {"name": "Engineering"}
    assert demo_mode.shown_staff_email("demo.admin@hiresense.demo") == "demo.admin@hiresense.demo"
    assert demo_mode.shown_ip_address(None) is None


@pytest.mark.parametrize("setting", ["false", ""])
def test_a_real_deployment_shows_its_admins_everything(monkeypatch, setting):
    monkeypatch.setenv("DEMO_MODE", setting)

    entry = admin_audit._entry_view(ROW)

    assert (entry["ip_address"], entry["user_agent"], entry["user_email"]) == (
        "203.0.113.9", "Browser/1", "owner@company.test",
    )
