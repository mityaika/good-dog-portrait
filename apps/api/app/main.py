from __future__ import annotations

from collections.abc import Callable

from fastapi import FastAPI, Request, Response
from fastapi.middleware.cors import CORSMiddleware

from app.api.routes import (
    admin,
    auth,
    checkout,
    config,
    files,
    gallery,
    health,
    orders,
    previews,
    share,
    styles,
    support,
    uploads,
    webhooks,
)
from app.config import settings
from app.database import engine
from app.models import Base
from app.observability import RequestContextMiddleware, configure_logging

configure_logging(settings.log_level)

app = FastAPI(
    title=f"{settings.app_name} API",
    version="0.1.0",
    # Keep the JSON schema local. The default interactive UIs load scripts from CDNs.
    docs_url=None,
    redoc_url=None,
    openapi_url=None if settings.app_env == "production" else "/openapi.json",
)

app.add_middleware(RequestContextMiddleware)
app.add_middleware(
    CORSMiddleware,
    allow_origins=[
        settings.web_base_url,
        "http://localhost:4210",
        "http://127.0.0.1:4210",
        "http://host.docker.internal:4210",
    ],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)


@app.middleware("http")
async def add_security_headers(request: Request, call_next: Callable) -> Response:
    response = await call_next(request)
    response.headers.setdefault("X-Content-Type-Options", "nosniff")
    response.headers.setdefault("X-Frame-Options", "DENY")
    response.headers.setdefault("Referrer-Policy", "strict-origin-when-cross-origin")
    response.headers.setdefault("Permissions-Policy", "camera=(), microphone=(), geolocation=(), payment=()")
    response.headers.setdefault("Cross-Origin-Opener-Policy", "same-origin")
    if settings.app_env == "production":
        response.headers.setdefault("Strict-Transport-Security", "max-age=31536000; includeSubDomains; preload")
    return response

app.include_router(health.router, prefix="/api")
app.include_router(config.router, prefix="/api")
app.include_router(styles.router, prefix="/api")
app.include_router(support.router, prefix="/api")
app.include_router(uploads.router, prefix="/api")
app.include_router(previews.router, prefix="/api")
app.include_router(auth.router, prefix="/api")
app.include_router(checkout.router, prefix="/api")
app.include_router(webhooks.router, prefix="/api")
app.include_router(orders.router, prefix="/api")
app.include_router(gallery.router, prefix="/api")
app.include_router(admin.router, prefix="/api")
app.include_router(files.router, prefix="/api")
app.include_router(share.api_router, prefix="/api")
app.include_router(share.public_router)


@app.on_event("startup")
def startup() -> None:
    if settings.app_env in {"development", "test"} and settings.postgres_url.startswith("sqlite"):
        Base.metadata.create_all(bind=engine)
    if settings.photo_cleanup_enabled and settings.photo_face_privacy_model_dir:
        from app.services.face_privacy import face_privacy

        face_privacy.preload()
