from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException, Response, status
from sqlalchemy.orm import Session

from app.config import settings
from app.database import get_db
from app.observability import metric_event
from app.schemas import AuthStartRequest, AuthStartResponse, AuthVerifyRequest, AuthVerifyResponse
from app.security import issue_auth_cookies
from app.services.auth import AuthService
from app.services.preview_quota import PreviewQuotas, browser_identity

router = APIRouter(prefix="/auth", tags=["auth"])


@router.post("/start", response_model=AuthStartResponse)
def start_auth(request: AuthStartRequest, db: Session = Depends(get_db)) -> AuthStartResponse:
    try:
        code = AuthService().start(db, request.email)
    except ValueError as exc:
        raise HTTPException(status_code=status.HTTP_429_TOO_MANY_REQUESTS, detail=str(exc)) from exc
    metric_event(db, "auth_started", payload={"email_domain": request.email.split("@")[-1]})
    show_code = settings.app_env == "development" or (settings.mvp_mode and settings.email_provider == "console")
    return AuthStartResponse(status="sent", dev_code=code if show_code else None)


@router.post("/verify", response_model=AuthVerifyResponse)
def verify_auth(
    request: AuthVerifyRequest,
    response: Response,
    db: Session = Depends(get_db),
    browser_id: str = Depends(browser_identity),
) -> AuthVerifyResponse:
    try:
        user, _session_token, _csrf_token = AuthService().verify(db, request.email, request.code)
    except ValueError as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)) from exc
    PreviewQuotas().associate(db, browser_id, user.id)
    csrf_token = issue_auth_cookies(response, user.id)
    metric_event(db, "auth_verified", entity_type="user", entity_id=user.id)
    return AuthVerifyResponse(user_id=user.id, email=user.email, csrf_token=csrf_token)


@router.post("/logout")
def logout(response: Response) -> dict[str, str]:
    response.delete_cookie(settings.session_cookie_name)
    response.delete_cookie(settings.csrf_cookie_name)
    return {"status": "logged_out"}
