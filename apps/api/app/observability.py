from __future__ import annotations

import json
import logging
import re
import time
from collections.abc import Callable
from contextvars import ContextVar
from typing import Any
from uuid import uuid4

from fastapi import Request, Response
from sqlalchemy.orm import Session
from starlette.middleware.base import BaseHTTPMiddleware

from app.models import AuditLog
from app.test_traffic import TEST_BROWSER_COOKIE, entity_is_test, test_request

logger = logging.getLogger("dog_portrait")
_HTTP_METHODS = {"GET", "POST", "PUT", "PATCH", "DELETE", "HEAD", "OPTIONS"}
_credential_request = ContextVar("credential_request", default=False)
_CREDENTIAL_KEYS = {"access_token", "token", "session_id", "signature"}
_credential_query = re.compile(r"\b(?:" + "|".join(_CREDENTIAL_KEYS) + ")=", re.IGNORECASE)


def _protect_credentials(record: logging.LogRecord) -> bool:
    # Alternate Uvicorn launches might omit --no-access-log. The middleware
    # already emits the safe request summary, including the response status.
    if record.name == "uvicorn.access":
        return False
    # Uvicorn logs unhandled exceptions outside the request context. Exception
    # chains can include a complete URL, or just the rejected credential.
    exc = record.exc_info
    if exc and (record.name == "uvicorn.error" or _credential_request.get()):
        record.msg = "request_error type=%s source=%s:%s"
        tb = exc[2]
        while tb and tb.tb_next:
            tb = tb.tb_next
        record.args = (
            exc[0].__name__ if exc[0] else "unknown",
            tb.tb_frame.f_code.co_name if tb else record.funcName,
            tb.tb_lineno if tb else record.lineno,
        )
    elif _credential_query.search(record.getMessage()) or (
        exc and _credential_query.search(logging.Formatter().formatException(exc))
    ):
        record.msg = "credential-bearing log omitted source=%s:%s"
        record.args = (record.funcName, record.lineno)
    else:
        return True
    record.exc_info = record.exc_text = record.stack_info = None
    record.__dict__.pop("color_message", None)
    return True


def configure_logging(level: str) -> None:
    logging.basicConfig(
        level=level,
        format="%(asctime)s %(levelname)s %(name)s %(message)s",
    )
    # Local checkouts and webhook tests can also receive real credentials.
    # Uvicorn's loggers bypass the application's root handlers.
    logging.getLogger("uvicorn.access").addFilter(_protect_credentials)
    logging.getLogger("uvicorn.error").addFilter(_protect_credentials)
    for handler in logging.getLogger().handlers:
        handler.addFilter(_protect_credentials)


def metric_event(
    db: Session | None,
    event_name: str,
    *,
    entity_type: str | None = None,
    entity_id: str | None = None,
    payload: dict[str, Any] | None = None,
) -> None:
    is_test = test_request.get() or (db is not None and entity_is_test(db, entity_type, entity_id))
    data = payload or {}
    logger.info("metric_event %s", json.dumps({"event": event_name, **data, "is_test": is_test}, sort_keys=True))
    if db is not None:
        db.add(
            AuditLog(
                event_name=event_name,
                is_test=is_test,
                entity_type=entity_type,
                entity_id=entity_id,
                payload=data,
            )
        )


class RequestContextMiddleware(BaseHTTPMiddleware):
    async def dispatch(self, request: Request, call_next: Callable) -> Response:
        request_id = str(uuid4())
        start = time.perf_counter()
        status = 500
        sensitive = _credential_request.set(not _CREDENTIAL_KEYS.isdisjoint(request.query_params))
        marker = test_request.set(request.cookies.get(TEST_BROWSER_COOKIE) == "1")
        try:
            response = await call_next(request)
            status = response.status_code
        finally:
            test_request.reset(marker)
            _credential_request.reset(sensitive)
            route = getattr(request.scope.get("route"), "path", "unmatched")
            method = request.method if request.method in _HTTP_METHODS else "OTHER"
            logger.info(
                "request id=%s method=%s route=%s status=%s elapsed_ms=%.2f",
                request_id, method, route, status, (time.perf_counter() - start) * 1000,
            )
        if request.cookies.get(TEST_BROWSER_COOKIE) == "1":
            # Also covers public share HTML served by the API rather than web nginx.
            response.headers["Cache-Control"] = "private, no-store, no-transform"
        response.headers["x-request-id"] = request_id
        return response
