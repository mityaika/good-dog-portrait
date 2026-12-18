from __future__ import annotations

from fastapi import APIRouter, Depends
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.database import get_db
from app.models import AuditLog, User
from app.security import current_admin_required

router = APIRouter(prefix="/admin", tags=["admin"])


@router.get("/metrics")
def metrics(
    db: Session = Depends(get_db),
    _user: User = Depends(current_admin_required),
) -> dict[str, int]:
    rows = db.execute(
        select(AuditLog.event_name, func.count(AuditLog.id))
        .where(AuditLog.is_test.is_(False))
        .group_by(AuditLog.event_name)
    ).all()
    return {name: count for name, count in rows}
