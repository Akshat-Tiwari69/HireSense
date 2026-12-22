"""The sitemap lists the public pages and the open roles."""

from datetime import datetime, timezone
from xml.etree import ElementTree

import pytest
from flask import Flask

import sitemap_routes

LOC = "{http://www.sitemaps.org/schemas/sitemap/0.9}loc"


@pytest.fixture
def client(monkeypatch):
    monkeypatch.setenv("FRONTEND_URL", "https://hire.example/")
    monkeypatch.setenv("DEMO_MODE", "false")
    monkeypatch.setattr(
        sitemap_routes, "_open_roles", lambda: [(12, datetime(2026, 12, 1, tzinfo=timezone.utc))]
    )
    app = Flask(__name__)
    app.register_blueprint(sitemap_routes.sitemap_bp, url_prefix="/api")
    return app.test_client()


def _addresses(response):
    assert response.status_code == 200
    assert response.mimetype == "application/xml"
    return [element.text for element in ElementTree.fromstring(response.data).iter(LOC)]


def test_lists_public_pages_and_open_roles(client):
    response = client.get("/api/sitemap.xml")

    assert _addresses(response) == [
        "https://hire.example/", "https://hire.example/jobs", "https://hire.example/privacy",
        "https://hire.example/terms", "https://hire.example/apply/12",
    ]
    assert b"<lastmod>2026-12-01</lastmod>" in response.data


def test_a_demo_offers_no_made_up_roles(client, monkeypatch):
    monkeypatch.setenv("DEMO_MODE", "true")

    assert not [url for url in _addresses(client.get("/api/sitemap.xml")) if "/apply/" in url]


def test_a_database_failure_is_an_error_not_an_empty_sitemap(client, monkeypatch):
    def unavailable():
        raise RuntimeError("database offline")

    monkeypatch.setattr(sitemap_routes, "_open_roles", unavailable)

    assert client.get("/api/sitemap.xml").status_code == 500
