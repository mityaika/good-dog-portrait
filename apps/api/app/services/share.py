from __future__ import annotations

import secrets
from html import escape

from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.config import settings
from app.models import PreviewImage, PreviewShare
from app.observability import metric_event
from app.services.storage import StorageService
from app.services.styles import STYLE_TEMPLATES
from app.services.watermark import WatermarkService


class PreviewShareService:
    def __init__(
        self,
        storage: StorageService | None = None,
        watermark_service: WatermarkService | None = None,
    ) -> None:
        self.storage = storage or StorageService()
        self.watermark_service = watermark_service or WatermarkService()

    def create_for_preview(self, db: Session, preview_image_id: str) -> PreviewShare:
        image = db.get(PreviewImage, preview_image_id)
        if image is None:
            raise ValueError("Preview image not found.")
        if image.render_status != "ready":
            raise ValueError("Preview image is not ready yet.")
        existing = db.scalars(select(PreviewShare).where(PreviewShare.preview_image_id == image.id)).first()
        if existing is not None:
            return existing

        for _attempt in range(5):
            share = PreviewShare(preview_image_id=image.id, slug=self._new_slug())
            db.add(share)
            try:
                db.commit()
                db.refresh(share)
                metric_event(db, "preview_shared", entity_type="preview_share", entity_id=share.id)
                db.commit()
                return share
            except IntegrityError:
                db.rollback()
                existing = db.scalars(select(PreviewShare).where(PreviewShare.preview_image_id == image.id)).first()
                if existing is not None:
                    return existing
        raise RuntimeError("Could not create preview share link.")

    def get_by_slug(self, db: Session, slug: str) -> PreviewShare | None:
        return db.scalars(select(PreviewShare).where(PreviewShare.slug == slug)).first()

    def share_url(self, share: PreviewShare) -> str:
        return f"{settings.public_site_url}/s/{share.slug}"

    def image_url(self, share: PreviewShare) -> str:
        return f"{settings.public_site_url}/api/share/{share.slug}/image"

    def image_bytes(self, share: PreviewShare) -> bytes:
        key = self.share_image_key(share.preview_image.image_path)
        if not self.watermark_service.is_current(self.storage, key, variant="share"):
            self.watermark_service.render_to_storage(
                self.storage,
                source_key=share.preview_image.image_path,
                watermarked_key=key,
                variant="share",
            )
        return self.storage.read_bytes(key)

    def title(self, share: PreviewShare) -> str:
        style = STYLE_TEMPLATES.get(share.preview_image.style_key)
        style_name = style.name if style else "Dog Portrait"
        return f"See this {style_name} dog portrait preview"

    def description(self, share: PreviewShare) -> str:
        return f"Want one for your dog? Try your own {settings.brand_name} portrait from one favorite photo."

    def html_page(self, share: PreviewShare) -> str:
        title = escape(self.title(share), quote=True)
        description = escape(self.description(share), quote=True)
        share_url = escape(self.share_url(share), quote=True)
        image_url = escape(self.image_url(share), quote=True)
        studio_url = escape(settings.public_site_url, quote=True)
        return f"""\
<!doctype html>
<html lang="en">
  <head>
    <meta charset="utf-8">
    <meta name="viewport" content="width=device-width, initial-scale=1">
    <meta name="robots" content="noindex">
    <title>{title}</title>
    <meta name="description" content="{description}">
    <meta property="og:type" content="website">
    <meta property="og:title" content="{title}">
    <meta property="og:description" content="{description}">
    <meta property="og:image" content="{image_url}">
    <meta property="og:url" content="{share_url}">
    <meta name="twitter:card" content="summary_large_image">
    <meta name="twitter:title" content="{title}">
    <meta name="twitter:description" content="{description}">
    <meta name="twitter:image" content="{image_url}">
    <style>
      :root {{ color-scheme: dark; }}
      body {{
        margin: 0;
        min-height: 100vh;
        display: grid;
        place-items: center;
        background: #0b0909;
        color: #f8f1e6;
        font-family: Inter, Segoe UI, Arial, sans-serif;
      }}
      main {{
        width: min(92vw, 520px);
        padding: 28px 0;
      }}
      img {{
        width: 100%;
        border-radius: 14px;
        border: 1px solid #3a302a;
        box-shadow: 0 22px 80px rgba(0, 0, 0, .45);
      }}
      h1 {{
        font-size: clamp(2rem, 10vw, 4rem);
        line-height: 1;
        margin: 22px 0 12px;
      }}
      p {{
        color: #d7cabc;
        line-height: 1.55;
      }}
      a {{
        display: inline-block;
        margin-top: 12px;
        padding: 14px 18px;
        border-radius: 10px;
        background: #d6a94d;
        color: #0b0909;
        font-weight: 800;
        text-decoration: none;
      }}
    </style>
  </head>
  <body>
    <main>
      <img src="{image_url}" alt="Watermarked dog portrait preview">
      <h1>{title}</h1>
      <p>{description}</p>
      <a href="{studio_url}">Create your dog portrait</a>
    </main>
  </body>
</html>
"""

    @staticmethod
    def share_image_key(source_key: str) -> str:
        return WatermarkService.share_key(source_key)

    @staticmethod
    def _new_slug() -> str:
        return secrets.token_urlsafe(12).replace("-", "").replace("_", "")[:16]
