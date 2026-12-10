from pathlib import Path

from fastapi.testclient import TestClient

import main
from auth import PUBLIC_PATHS


def test_public_demo_is_available_without_bearer_auth():
    response = TestClient(main.app).get("/demo")

    assert response.status_code == 200
    assert response.headers["content-type"].startswith("text/html")
    assert "Fictional sample data" in response.text
    assert "read-only demo" in response.text.lower()
    assert "no aws account is connected" in response.text.lower()
    assert "/static/demo.css" in response.text
    assert "/static/demo.js" in response.text
    assert "script-src 'self'" in response.headers["content-security-policy"]


def test_public_demo_assets_are_served_without_authentication():
    client = TestClient(main.app)

    css = client.get("/static/demo.css")
    js = client.get("/static/demo.js")

    assert css.status_code == 200
    assert css.headers["content-type"].startswith("text/css")
    assert js.status_code == 200
    assert js.headers["content-type"].startswith("application/javascript")
    assert "fetch(" not in js.text


def test_demo_and_console_shell_routes_are_public():
    assert "/demo" in PUBLIC_PATHS
    assert "/static/demo.css" in PUBLIC_PATHS
    assert "/static/demo.js" in PUBLIC_PATHS
    assert "/console" in PUBLIC_PATHS
    assert "/static/console.css" in PUBLIC_PATHS
    assert "/static/console.js" in PUBLIC_PATHS


def test_demo_is_a_self_contained_static_page():
    demo_path = Path(main.__file__).parent / "static" / "demo.html"
    source = demo_path.read_text(encoding="utf-8")

    assert '<script src="/static/demo.js" defer></script>' in source
    assert "fetch(" not in source
    assert "XMLHttpRequest" not in source
    assert " style=" not in source
    assert "Fictional sample data" in source
