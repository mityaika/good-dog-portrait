"""Analytics classification only; this marker never grants access or bypasses limits."""

from __future__ import annotations

from contextvars import ContextVar

from sqlalchemy.orm import Session

from app.models import Order, PreviewImage, PreviewSet, PrintOrder, Upload

TEST_BROWSER_COOKIE = "gdp_test_browser"
test_request: ContextVar[bool] = ContextVar("test_request", default=False)


def entity_is_test(db: Session, entity_type: str | None, entity_id: str | None) -> bool:
    """Carry classification into worker and webhook events after the browser leaves."""
    model = {
        "upload": Upload,
        "preview_set": PreviewSet,
        "preview_image": PreviewImage,
        "order": Order,
        "print_order": PrintOrder,
    }.get(entity_type or "")
    if model is None or not entity_id:
        return False
    entity = db.get(model, entity_id)
    if isinstance(entity, PrintOrder):
        entity = entity.order
    if isinstance(entity, Order):
        return bool(entity.upload.is_test or entity.preview_image.preview_set.is_test)
    if isinstance(entity, PreviewImage):
        entity = entity.preview_set
    if isinstance(entity, PreviewSet):
        return bool(entity.is_test or entity.upload.is_test)
    return bool(isinstance(entity, Upload) and entity.is_test)
