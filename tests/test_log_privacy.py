import logging
from uuid import UUID

import pytest
from fastapi import FastAPI, Request
from fastapi.testclient import TestClient

from app.config import settings
from app.observability import RequestContextMiddleware, configure_logging
from app.services.email import EmailService


@pytest.fixture(params=["production", "development"])
def server_logs(monkeypatch, caplog, request):
    monkeypatch.setattr(settings, "app_env", request.param)
    # Restore the runner's handlers and Uvicorn filters after this test.
    uvicorn = logging.getLogger("uvicorn.error")
    access = logging.getLogger("uvicorn.access")
    for target in [uvicorn, access, *logging.getLogger().handlers]:
        monkeypatch.setattr(target, "filters", target.filters.copy())
    monkeypatch.setattr(uvicorn, "propagate", True)
    monkeypatch.setattr(access, "propagate", True)
    configure_logging("INFO")
    caplog.set_level(logging.INFO)
    # Exclude the test client's own request logs.
    monkeypatch.setattr(logging.getLogger("httpx"), "disabled", True)
    return caplog


def test_request_logs_only_server_id_and_route_template(server_logs):
    app = FastAPI()
    app.add_middleware(RequestContextMiddleware)

    @app.get("/api/orders/{order_id}")
    def order(order_id: str, access_token: str):
        return {"accepted": access_token == "order-marker"}

    with TestClient(app, headers={"x-request-id": "header-marker"}) as client:
        response = client.get("/api/orders/path-marker?access_token=order-marker")
        assert response.json() == {"accepted": True}
        request_id = response.headers["x-request-id"]
        assert UUID(request_id).version == 4
        assert client.get("/unknown-marker?token=webhook-marker").status_code == 404

    expected = f"request id={request_id} method=GET route=/api/orders/{{order_id}} status=200 elapsed_ms="
    logging.getLogger("uvicorn.access").info("GET /api/orders/path-marker?access_token=order-marker")
    assert expected in server_logs.text
    assert "route=unmatched status=404" in server_logs.text
    assert "marker" not in server_logs.text


def test_failed_webhook_logs_no_query_or_exception_chain(server_logs):
    app = FastAPI()
    app.add_middleware(RequestContextMiddleware)

    @app.post("/api/webhooks/printful")
    def webhook(request: Request, token: str):
        try:
            raise ValueError(token)
        except ValueError as exc:
            logging.getLogger("app.webhook").exception("failed request %s", request.url)
            raise RuntimeError(token) from exc

    with TestClient(app) as client, pytest.raises(RuntimeError) as failure:
        client.post("/api/webhooks/printful?token=webhook-marker")
    # As in Uvicorn, log the escaped error after the middleware context has ended.
    logging.getLogger("uvicorn.error").error("Exception in ASGI application", exc_info=failure.value)
    assert "route=/api/webhooks/printful status=500" in server_logs.text
    assert "type=ValueError source=webhook:" in server_logs.text
    assert "type=RuntimeError source=webhook:" in server_logs.text
    assert "webhook-marker" not in server_logs.text


def test_server_logs_omit_signed_links_and_keep_unrelated_diagnostics(server_logs):
    logger = logging.getLogger("dog_portrait.email")
    logger.error("Delivery link %s", "https://example.test/?access_token=order-marker")
    logger.error("Download failed", exc_info=ValueError("https://example.test/?expires=123&signature=file-marker"))
    logger.error("Transport failed", exc_info=ValueError("SMTP unavailable"))
    assert "marker" not in server_logs.text
    assert "ValueError: SMTP unavailable" in server_logs.text


def test_console_delivery_never_prints_private_links(monkeypatch, caplog):
    monkeypatch.setattr(settings, "email_provider", "console")
    caplog.set_level(logging.INFO)
    EmailService().send_final_ready(
        email="person-marker@example.test",
        order_url="https://example.test/?access_token=order-marker",
        download_url="https://example.test/?signature=file-marker",
    )
    assert "Final portrait ready" in caplog.text
    assert "marker" not in caplog.text
