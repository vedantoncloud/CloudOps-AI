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
    assert "No AWS account is connected" in response.text


def test_demo_is_the_only_console_page_added_to_public_allowlist():
    assert "/demo" in PUBLIC_PATHS
    assert "/console" not in PUBLIC_PATHS


def test_demo_is_a_self_contained_static_page():
    demo_path = Path(main.__file__).parent / "static" / "demo.html"
    source = demo_path.read_text(encoding="utf-8")

    assert "<script>" in source
    assert "fetch(" not in source
    assert "XMLHttpRequest" not in source
    assert "Fictional sample data" in source
