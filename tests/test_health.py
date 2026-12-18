from __future__ import annotations

from fastapi.testclient import TestClient

from app.main import app


def test_health_endpoint_returns_ok() -> None:
    response = TestClient(app).get("/api/health")

    assert response.status_code == 200
    assert response.json() == {"status": "ok"}


def test_public_config_returns_support_and_hd_price(monkeypatch) -> None:
    monkeypatch.setattr("app.api.routes.config.settings.max_upload_bytes", 10_000_000)
    monkeypatch.setattr("app.api.routes.config.settings.support_email", "support@portrait.example.com")
    monkeypatch.setattr("app.api.routes.config.settings.hd_price_label", "$9.99")
    monkeypatch.setattr("app.api.routes.config.settings.print_provider", "disabled")

    response = TestClient(app).get("/api/config/public")

    assert response.status_code == 200
    assert response.json() == {
        "max_upload_bytes": 10_000_000,
        "photo_cleanup_enabled": False,
        "face_privacy_available": False,
        "support_email": "support@portrait.example.com",
        "hd_price_label": "$9.99",
        "app_name": "Good Dog Portrait",
        "brand_name": "Good Dog Portrait",
        "public_site_url": "http://localhost:4210",
        "public_api_url": "http://localhost:8010/api",
        "print_package_options": [],
    }


def test_public_config_returns_print_package_options_when_enabled(monkeypatch) -> None:
    monkeypatch.setattr("app.api.routes.config.settings.print_provider", "fake_printful")
    monkeypatch.setattr("app.api.routes.config.settings.checkout_mode", "dev_stripe")
    monkeypatch.setattr("app.api.routes.config.settings.app_env", "test")

    response = TestClient(app).get("/api/config/public")

    assert response.status_code == 200
    payload = response.json()
    assert [option["sku"] for option in payload["print_package_options"]] == [
        "poster_8x12",
        "poster_12x18",
        "poster_16x24",
    ]
    assert payload["print_package_options"][0]["charged_price_label"] == "$39.99"
    assert payload["print_package_options"][0]["hd_credit_label"] == "$0.00"


def test_public_config_hides_print_package_options_when_checkout_unconfigured(monkeypatch) -> None:
    monkeypatch.setattr("app.api.routes.config.settings.print_provider", "fake_printful")
    monkeypatch.setattr("app.api.routes.config.settings.checkout_mode", "stripe")
    monkeypatch.setattr("app.api.routes.config.settings.stripe_secret_key", None)

    response = TestClient(app).get("/api/config/public")

    assert response.status_code == 200
    assert response.json()["print_package_options"] == []


def test_local_schema_without_external_documentation_assets() -> None:
    client = TestClient(app)
    assert client.get("/docs").status_code == 404
    assert client.get("/redoc").status_code == 404
    schema = client.get("/openapi.json")
    assert schema.status_code == 200
    assert "/api/health" in schema.json()["paths"]
