"""Проверки веб-слоя: корень домена и публикация под префиксом /catalog."""
import base64

import pytest
from starlette.testclient import TestClient

from app import config
from app.main import app

AUTH = {"Authorization": "Basic " + base64.b64encode(b"lab:secret").decode()}


@pytest.fixture()
def client():
    return TestClient(app)


@pytest.fixture()
def prefixed():
    return TestClient(app, root_path="/catalog")


def test_health_is_open(client):
    r = client.get("/api/health")
    assert r.status_code == 200
    body = r.json()
    assert body["status"] == "ok"
    assert body["samples"] >= 3
    assert body["runs"] == 1


def test_pages_and_counts(client):
    assert client.get("/").status_code == 200
    assert client.get("/samples").status_code == 200
    assert client.get("/projects").status_code == 200
    assert client.get("/search?q=BC1").status_code == 200

    sample = client.get("/samples/S-0001")
    assert sample.status_code == 200
    assert "BC-1-2_000001" in sample.text
    assert r"D:\lab\Main_db" in sample.text

    assert client.get("/api/runs/R-00001/path").json()["path"].endswith(".d")
    assert set(client.get("/api/search?q=BC1").json()["samples"]) == {"S-0001", "S-0002"}


def test_links_without_prefix(client):
    html = client.get("/").text
    assert 'href="/static/style.css"' in html
    assert 'href="/samples"' in html


def test_links_and_static_under_prefix(prefixed):
    html = prefixed.get("/catalog/").text
    assert 'href="/catalog/static/style.css"' in html
    assert 'href="/catalog/samples"' in html

    css = prefixed.get("/catalog/static/style.css")
    assert css.status_code == 200
    assert "text/css" in css.headers["content-type"]

    assert prefixed.get("/catalog/samples").status_code == 200
    assert prefixed.get("/catalog/api/health").status_code == 200


def test_auth_with_prefix(prefixed, monkeypatch):
    monkeypatch.setattr(config, "WEB_PASSWORD", "secret")
    monkeypatch.setattr(config, "API_KEY", "key-123")

    # без входа HTML уводит на форму логина (с учётом префикса)
    r = prefixed.get("/catalog/", follow_redirects=False)
    assert r.status_code == 303
    assert r.headers["location"].startswith("/catalog/login")
    assert prefixed.get("/catalog/", headers=AUTH).status_code == 200
    assert prefixed.get("/catalog/api/health").status_code == 200

    # ключ API работает на /api/, но не открывает HTML
    assert prefixed.get("/catalog/api/stats", headers={"X-API-Key": "key-123"}).status_code == 200
    assert prefixed.get("/catalog/samples", headers={"X-API-Key": "key-123"},
                        follow_redirects=False).status_code == 303
    assert prefixed.get("/catalog/api/stats", headers={"X-API-Key": "wrong"}).status_code == 401


def test_root_path_fallback(client, monkeypatch):
    """Префикс из ROOT_PATH, даже если ASGI-сервер его не передал."""
    monkeypatch.setattr(config, "ROOT_PATH", "/catalog")

    html = client.get("/samples").text
    assert 'href="/catalog/samples"' in html
    assert client.get("/catalog/samples").status_code == 200
    assert client.get("/api/health").status_code == 200
