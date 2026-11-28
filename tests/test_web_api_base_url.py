"""Regression tests for WebAPI base_url normalization and routing."""

import multiprocessing
import queue

import pytest
import ruamel.yaml
from fastapi.testclient import TestClient

from modules.auth import hash_password
from modules.web_api import WebAPI
from modules.web_api import _normalize_base_url
from modules.web_api import create_app

PASSWORD = "Tr0ub4dor&3x!"
API_KEY = "k" * 43


def _make_app(tmp_path, base_url):
    yaml = ruamel.yaml.YAML()
    with open(tmp_path / "qbm_settings.yml", "w", encoding="utf-8") as f:
        yaml.dump(
            {
                "authentication": {
                    "mode": "local",
                    "username": "owner",
                    "password_hash": hash_password(PASSWORD),
                    "api_key": API_KEY,
                }
            },
            f,
        )
    args = {"config_dir": str(tmp_path), "base_url": base_url, "host": "127.0.0.1"}
    return create_app(
        args,
        multiprocessing.Value("b", False),
        multiprocessing.Lock(),
        queue.Queue(),
        queue.Queue(),
        {},
    )


@pytest.mark.parametrize(
    "raw,expected",
    [
        ("", ""),
        (None, ""),
        ("/", ""),
        ("///", ""),
        ("qbm", "/qbm"),
        ("qbm/", "/qbm"),
        ("/qbm", "/qbm"),
        ("/qbm/", "/qbm"),
        ("sub/qbm/", "/sub/qbm"),
        ("/sub/qbm/", "/sub/qbm"),
    ],
)
def test_normalize_base_url(raw, expected):
    assert _normalize_base_url(raw) == expected


@pytest.mark.parametrize("raw_base_url", ["/qbm/", "qbm/"])
def test_prefixed_base_url_normalizes_and_serves_routes(tmp_path, raw_base_url):
    app = _make_app(tmp_path, raw_base_url)
    with TestClient(app) as client:
        # Public health check under normalized prefix
        health = client.get("/qbm/api/health")
        assert health.status_code == 200
        assert "status" in health.json()

        # Login page is publicly served at /qbm/login without double slashes
        login_page = client.get("/qbm/login", follow_redirects=False)
        assert login_page.status_code == 200
        assert "<form" in login_page.text

        # Unauthenticated HTML request redirects to /qbm/login
        unauth_html = client.get("/qbm/", headers={"Accept": "text/html"}, follow_redirects=False)
        assert unauth_html.status_code == 302
        assert unauth_html.headers["location"] == "/qbm/login"

        # Authenticated /qbm/api/get_base_url returns normalized baseUrl
        base_resp = client.get("/qbm/api/get_base_url", headers={"X-API-Key": API_KEY})
        assert base_resp.status_code == 200
        assert base_resp.json() == {"baseUrl": "/qbm"}

        # Login POST at /qbm/login authenticates and sets cookie path to /qbm
        login_resp = client.post("/qbm/login", json={"username": "owner", "password": PASSWORD})
        assert login_resp.status_code == 200
        set_cookie = login_resp.headers.get("set-cookie", "").lower()
        assert "path=/qbm" in set_cookie

        # Session cookie works on prefixed API route
        session_base_resp = client.get("/qbm/api/get_base_url")
        assert session_base_resp.status_code == 200
        assert session_base_resp.json() == {"baseUrl": "/qbm"}

        # Root HTML request without /qbm-scoped cookie redirects to /qbm/login without double slashes
        root_redirect = client.get("/", headers={"Accept": "text/html"}, follow_redirects=False)
        assert root_redirect.status_code == 302
        assert root_redirect.headers["location"] == "/qbm/login"


def test_slash_base_url_normalizes_to_root(tmp_path):
    app = _make_app(tmp_path, "/")
    with TestClient(app) as client:
        health = client.get("/api/health")
        assert health.status_code == 200
        assert "status" in health.json()

        login_page = client.get("/login", follow_redirects=False)
        assert login_page.status_code == 200
        assert "<form" in login_page.text

        base_resp = client.get("/api/get_base_url", headers={"X-API-Key": API_KEY})
        assert base_resp.status_code == 200
        assert base_resp.json() == {"baseUrl": ""}


def test_web_api_base_url_helper_normalizes_trailing_slash(tmp_path):
    web_api = WebAPI(
        default_dir=str(tmp_path),
        args={"config_dir": str(tmp_path), "base_url": "/sub/qbm/", "host": "127.0.0.1"},
        is_running=multiprocessing.Value("b", False),
        is_running_lock=multiprocessing.Lock(),
        web_api_queue=queue.Queue(),
        scheduler_update_queue=queue.Queue(),
        next_scheduled_run_info={},
    )
    assert web_api._base_url() == "/sub/qbm"
