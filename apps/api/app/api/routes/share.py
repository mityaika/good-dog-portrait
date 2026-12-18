from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException, Response, status
from fastapi.responses import HTMLResponse
from sqlalchemy.orm import Session

from app.database import get_db
from app.schemas import PublicPreviewShareOut
from app.services.share import PreviewShareService

api_router = APIRouter(prefix="/share", tags=["share"])
public_router = APIRouter(tags=["share"])


@public_router.get("/s/{slug}", response_class=HTMLResponse)
def preview_share_page(slug: str, db: Session = Depends(get_db)) -> HTMLResponse:
    service = PreviewShareService()
    share = service.get_by_slug(db, slug)
    if share is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Share link not found")
    response = HTMLResponse(service.html_page(share))
    response.headers["X-Robots-Tag"] = "noindex"
    return response


@api_router.get("/{slug}", response_model=PublicPreviewShareOut)
def preview_share(slug: str, db: Session = Depends(get_db)) -> PublicPreviewShareOut:
    service = PreviewShareService()
    share = service.get_by_slug(db, slug)
    if share is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Share link not found")
    return PublicPreviewShareOut(
        share_id=share.id,
        preview_image_id=share.preview_image_id,
        share_url=service.share_url(share),
        image_url=service.image_url(share),
        title=service.title(share),
        description=service.description(share),
    )


@api_router.get("/{slug}/image")
def preview_share_image(slug: str, db: Session = Depends(get_db)) -> Response:
    service = PreviewShareService()
    share = service.get_by_slug(db, slug)
    if share is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Share link not found")
    try:
        data = service.image_bytes(share)
    except FileNotFoundError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Shared image not found") from exc
    return Response(content=data, media_type="image/jpeg")
