from __future__ import annotations

from fastapi import APIRouter, HTTPException, Query, status
from fastapi.responses import FileResponse

from app.services.storage import StorageService

router = APIRouter(prefix="/files", tags=["files"])


@router.get("/{key:path}")
def get_file(
    key: str,
    expires: int = Query(...),
    signature: str = Query(...),
) -> FileResponse:
    storage = StorageService()
    if not storage.verify_signature(key, expires, signature):
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Invalid or expired URL")
    try:
        path = storage.path_for(key)
    except ValueError as exc:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Invalid or expired URL") from exc
    if not path.exists():
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="File not found")
    return FileResponse(path)
