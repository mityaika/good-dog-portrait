from __future__ import annotations

from fastapi import APIRouter

from app.schemas import StyleOut
from app.services.styles import visible_styles

router = APIRouter(prefix="/styles", tags=["styles"])


@router.get("", response_model=list[StyleOut])
def list_styles() -> list[StyleOut]:
    return [
        StyleOut(key=style.key, name=style.name, description=style.description)
        for style in visible_styles()
    ]
